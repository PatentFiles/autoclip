from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .. import paths
from ..config import load as load_settings
from ..db import connection, store
from ..db.models import Export, new_id
from ..pipeline import loudness
from .schemas import ExportOut

router = APIRouter(prefix="/api", tags=["batch exports"])


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def prepend(intro, body, out, watermark="", *, target_lufs=None, intro_cache=None):
    info = probe(body)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    w, h = video["width"], video["height"]
    sources = [intro, body]
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    filters = []
    for i, p in enumerate(sources):
        meta = probe(p)
        duration = float(meta["format"]["duration"])
        if i == 0 and not 0 < duration <= 60:
            raise ValueError("Intro must be between 0 and 60 seconds")
        if not any(s["codec_type"] == "video" for s in meta["streams"]):
            raise ValueError("Intro and clip must contain video")
        args += ["-i", str(p)]
        filters.append(
            f"[{i}:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
        )
        if any(s["codec_type"] == "audio" for s in meta["streams"]):
            chain = loudness.STEREO_FILTER
            if target_lufs is not None:
                # The same intro is often attached to dozens of clips in one request.
                # Cache only the intro's measurement for this batch and target.
                if i == 0 and intro_cache is not None and p in intro_cache:
                    chain = intro_cache[p]
                else:
                    chain = loudness.measured_filters(p, target_lufs, stereo_first_track=True)[0]
                    if i == 0 and intro_cache is not None:
                        intro_cache[p] = chain
                chain += ",aresample=48000"
            filters.append(
                f"[{i}:a:0]{chain},apad,atrim=duration={duration},asetpts=PTS-STARTPTS[a{i}]"
            )
        else:
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={duration}[a{i}]")
    first_video = "[v0]"
    if watermark:
        from ..pipeline.media_art import watermark_png

        # The master already contains its watermark. Overlay only on the new intro.
        overlay = intro.parent / (new_id() + "-watermark.png")
        watermark_png(overlay, watermark, w, h)
        args += ["-i", str(overlay)]
        filters.append("[v0][2:v]overlay=0:0:eof_action=repeat,format=yuv420p[introbrand]")
        first_video = "[introbrand]"
    filters.append(f"{first_video}[a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
    result = subprocess.run(
        args
        + [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "19",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if result.returncode:
        raise ValueError("FFmpeg could not combine the intro and clip: " + result.stderr[-600:])


def safe_name(title):
    return (re.sub(r"[^\w .-]", "_", title).strip(" .") or "clip")[:100]


def make_zip(directory, ids, intro):
    settings = load_settings().export
    target = settings.loudness_lufs if settings.two_pass_loudness else None
    from .podcast_brand import active_profile, branded_export, clip_settings

    profile_id = active_profile()
    saved = clip_settings(profile_id, own_intro=bool(intro))
    intro_cache = {}
    archive = directory / "clips.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as z:
        for position, eid in enumerate(ids, 1):
            record = store.get_export(eid)
            if not record:
                raise ValueError("An export no longer exists")
            clip = store.get_clip(record.clip_id)
            source = Path(record.path)
            if not clip or not source.is_file():
                raise ValueError("An exported file is missing")
            plan = dict(saved)
            if record.base_export_id:
                plan.pop("intro", None)
            source = branded_export(record, pid=profile_id, plan=plan)
            name = f"{position:02d}-{safe_name(clip.title)}.mp4"
            if not intro and target is None:
                z.write(source, name)
                continue
            output = directory / name
            if intro:
                prepend(
                    intro,
                    source,
                    output,
                    record.watermark,
                    target_lufs=target,
                    intro_cache=intro_cache,
                )
            else:
                base = store.get_export(record.base_export_id) if record.base_export_id else None
                base_path = Path(base.path) if base and Path(base.path).is_file() else None
                loudness.normalize_copy(
                    source, output, target, base_master=base_path if not plan else None
                )
            z.write(output, name)
            output.unlink()
    return archive


@router.post("/batch-export")
async def batch_export(export_ids: str = Form(...), intro: UploadFile | None = File(None)):
    try:
        ids = json.loads(export_ids)
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 100
            or any(not isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(400, "Select between 1 and 100 distinct rendered clips") from None
    directory = Path(tempfile.mkdtemp(prefix="batch-", dir=paths.root()))
    try:
        intro_path = None
        if intro and intro.filename:
            intro_path = directory / "intro.media"
            total = 0
            with intro_path.open("wb") as target:
                while chunk := await intro.read(1024 * 1024):
                    total += len(chunk)
                    if total > 250 * 1024 * 1024:
                        raise ValueError("Intro exceeds 250 MB")
                    target.write(chunk)
        archive = await asyncio.to_thread(make_zip, directory, ids, intro_path)
        return FileResponse(
            archive,
            media_type="application/zip",
            filename="autoclip-batch.zip",
            background=BackgroundTask(shutil.rmtree, directory, ignore_errors=True),
        )
    except Exception as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise HTTPException(400, str(exc)) from exc


@router.post("/intro-versions", response_model=list[ExportOut])
async def save_intro_versions(export_ids: str = Form(...), intro: UploadFile = File(...)):
    """Create persistent, independently downloadable intro variants; keep the clean master."""
    try:
        ids = json.loads(export_ids)
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 100
            or any(not isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(400, "Select between 1 and 100 distinct rendered clips") from None
    name = safe_name(Path(intro.filename or "Intro").name)
    directory = Path(tempfile.mkdtemp(prefix="intro-", dir=paths.root()))
    created = []
    try:
        intro_path = directory / "intro.media"
        total = 0
        with intro_path.open("wb") as target:
            while chunk := await intro.read(1024 * 1024):
                total += len(chunk)
                if total > 250 * 1024 * 1024:
                    raise ValueError("Intro exceeds 250 MB")
                target.write(chunk)

        def render_all():
            records = []
            settings = load_settings().export
            target = settings.loudness_lufs if settings.two_pass_loudness else None
            intro_cache = {}
            for eid in ids:
                base = store.get_export(eid)
                if not base or base.base_export_id:
                    raise ValueError("Select a clean master for each intro version")
                clip = store.get_clip(base.clip_id)
                if not clip or not Path(base.path).is_file():
                    raise ValueError("Base export is missing")
                vid = new_id()
                output = paths.exports_dir() / clip.job_id / (vid + "-intro.mp4")
                output.parent.mkdir(parents=True, exist_ok=True)
                created.append(output)
                prepend(
                    intro_path,
                    Path(base.path),
                    output,
                    base.watermark,
                    target_lufs=target,
                    intro_cache=intro_cache,
                )
                records.append(
                    Export(
                        id=vid,
                        clip_id=clip.id,
                        path=str(output),
                        ratio=base.ratio,
                        style=base.style,
                        size_bytes=output.stat().st_size,
                        base_export_id=base.id,
                        intro_name=name,
                        watermark=base.watermark,
                    )
                )
            # Register all finished versions in one DB transaction.
            with connection() as conn:
                conn.executemany(
                    (
                        "INSERT INTO exports (id,clip_id,path,ratio,style,size_bytes,"
                        "created_at,base_export_id,intro_name,watermark) VALUES (?,?,?,?,?,?,?,"
                        "?,?,"
                        "?)"
                    ),
                    [
                        (
                            r.id,
                            r.clip_id,
                            r.path,
                            r.ratio,
                            r.style,
                            r.size_bytes,
                            r.created_at,
                            r.base_export_id,
                            r.intro_name,
                            r.watermark,
                        )
                        for r in records
                    ],
                )
            return records

        records = await asyncio.to_thread(render_all)
        return [ExportOut.of(r) for r in records]
    except Exception as exc:
        for file in created:
            file.unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from exc
    finally:
        shutil.rmtree(directory, ignore_errors=True)
