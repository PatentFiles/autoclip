"""RunPod queue adapter. Each job gets a disposable AutoClip home and a child time limit."""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx

MAX_BYTES = 2 * 1024**3
MAX_SECONDS = 6 * 60 * 60


def storage_url(url, method):
    # Only signed object URLs from this installation can be read or written by a worker.
    base = urlsplit(os.environ["SUPABASE_URL"])
    target = urlsplit(url)
    endpoint = "upload/sign" if method == "PUT" else "sign"
    prefix = f"/storage/v1/object/{endpoint}/autoclip-media/"
    if (
        base.scheme != "https"
        or target.scheme != "https"
        or target.netloc != base.netloc
        or not target.path.startswith(prefix)
        or not target.query
        or target.fragment
    ):
        raise ValueError("Invalid storage URL.")
    return url


def download(url, dest, max_bytes=MAX_BYTES):
    limit = min(MAX_BYTES, max_bytes)
    with httpx.stream("GET", storage_url(url, "GET"), timeout=90) as r:
        r.raise_for_status()
        if int(r.headers.get("content-length", 0)) > limit:
            raise ValueError("Source exceeds the worker size limit.")
        total = 0
        with dest.open("xb") as f:
            for chunk in r.iter_bytes(1024**2):
                total += len(chunk)
                if total > limit:
                    raise ValueError("Source exceeds the worker size limit.")
                f.write(chunk)


def youtube(video_id, folder, limit):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("Invalid YouTube video ID.")
    url = "https://www.youtube.com/watch?v=" + video_id
    args = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings"]
    info = json.loads(subprocess.check_output([*args, "-J", url], timeout=90))
    duration = info.get("duration")
    if info.get("is_live") or not isinstance(duration, (int, float)) or not 0 < duration <= limit:
        raise ValueError(
            "The recording is live, unavailable, or longer than the selected source limit."
        )
    # --match-filter applies again at download time, which closes the gap after metadata lookup.
    subprocess.run(
        [
            *args,
            "--match-filter",
            f"!is_live & duration <= {limit}",
            "--max-filesize",
            str(MAX_BYTES),
            "--socket-timeout",
            "30",
            "-f",
            "bv[height<=1080]+ba/b[height<=1080]",
            "--merge-output-format",
            "mkv",
            "-o",
            str(folder / "source.%(ext)s"),
            url,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    files = [
        p for p in folder.glob("source.*") if p.is_file() and p.suffix not in {".part", ".ytdl"}
    ]
    if len(files) != 1 or files[0].stat().st_size > MAX_BYTES:
        raise ValueError("Could not download a recording within the size limit.")
    return files[0]


def upload_result(target, result, output_path):
    mime = "video/webm" if result.suffix.lower() == ".webm" else "video/mp4"
    with result.open("rb") as fp:
        response = httpx.put(
            target,
            content=fp,
            headers={"Content-Type": mime, "Content-Length": str(result.stat().st_size)},
            timeout=180,
        )
        response.raise_for_status()
    return {"path": output_path}


def measured_output_duration(file):
    """Probe the actual encoded file; never invent a generation duration."""
    raw = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(file)],
        timeout=35,
    )
    value = float(raw)
    if not math.isfinite(value) or not 0 < value <= 21:
        raise ValueError("Generated media has an invalid duration.")
    return round(value, 3)


def clip_destinations(job, owner, job_id, primary):
    """Validate the exact private signed PUT destinations reserved by the API.

    A worker cannot choose its own media path or silently write a highlight
    under a different user's account.
    """
    count = job.get("max_clips", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 20:
        raise ValueError("Choose one to twenty highlight outputs.")
    extras = job.get("clip_outputs", [])
    if not isinstance(extras, list) or len(extras) != count - 1:
        raise ValueError("Missing signed destinations for the requested highlights.")
    results = [primary]
    for rank, item in enumerate(extras, start=2):
        expected = f"{owner}/outputs/{job_id}-{rank}.mp4"
        if not isinstance(item, dict) or item.get("path") != expected:
            raise ValueError("Unexpected highlight output path.")
        url = storage_url(item.get("upload_url", ""), "PUT")
        expected_path = "/storage/v1/object/upload/sign/autoclip-media/" + expected
        if urlsplit(url).path != expected_path:
            raise ValueError("Highlight upload URL does not match its assigned path.")
        results.append((expected, url))
    return results


def process(job, folder):
    from autoclip.pipeline import podcast

    uid = str(UUID(job["job_id"]))
    operation = job["operation"]
    if operation not in {
        "clip",
        "podcast",
        "podcast-session",
        "generate-video",
        "animate-scene",
        "music-video",
    }:
        raise ValueError("Unsupported operation.")
    limit = min(MAX_SECONDS, int(job["max_source_seconds"]))
    target = storage_url(job["output_url"], "PUT")
    output_path = job["output_path"]
    parts = output_path.split("/")
    extension = (
        "webm" if operation == "music-video" and job.get("output_format") == "webm" else "mp4"
    )
    if len(parts) != 3 or parts[1] != "outputs" or parts[2] != f"{uid}.{extension}":
        raise ValueError("Unexpected output path.")
    owner = str(UUID(parts[0]))
    if (
        parts[0] != owner
        or urlsplit(target).path != "/storage/v1/object/upload/sign/autoclip-media/" + output_path
    ):
        raise ValueError("Unexpected output destination.")
    result = folder / "finished.mp4"
    destinations = (
        clip_destinations(job, owner, uid, (output_path, target)) if operation == "clip" else []
    )
    if operation == "music-video":
        if __package__:
            from ..music_video import worker_render
        else:
            from music_video import worker_render

        return worker_render(job, folder, download, storage_url, upload_result)
    if operation == "podcast-session":
        if __package__:
            from .studio import render_session
        else:
            from studio import render_session

        return render_session(
            job, folder, target, output_path, download, storage_url, upload_result
        )
    if operation in {"generate-video", "animate-scene"}:
        duration = int(job["output_seconds"])
        if (
            not 1 <= duration <= 20
            or job["aspect"] not in {"16:9", "9:16", "1:1"}
            or not job.get("prompt", "").strip()
        ):
            raise ValueError("Invalid generation settings.")
        if operation == "generate-video":
            if __package__:
                from .wan import generate_text
            else:
                from wan import generate_text

            generate_text(folder, result, job["prompt"], duration, job["aspect"])
            measured = measured_output_duration(result)
            return {
                **upload_result(target, result, output_path),
                "duration": measured,
                "kind": "video",
            }
    if bool(job.get("source_url")) == bool(job.get("youtube_video_id")):
        raise ValueError("Select exactly one source.")
    if job.get("youtube_video_id"):
        if operation != "clip":
            raise ValueError("Upload a podcast recording.")
        raw = youtube(job["youtube_video_id"], folder, limit)
    else:
        raw = folder / "upload"
        path = urlsplit(storage_url(job["source_url"], "GET")).path
        prefix = "/storage/v1/object/sign/autoclip-media/" + owner + "/"
        if not path.startswith(prefix):
            raise ValueError("Source does not belong to this job's account.")
        remainder = path[len(prefix) :]
        if (
            not (remainder.startswith("uploads/") or remainder.startswith("outputs/"))
            or not re.fullmatch(r"(?:uploads|outputs)/[A-Za-z0-9._-]+", remainder)
            or remainder.endswith(("/.", "/.."))
        ):
            raise ValueError("Source does not belong to this job's account.")
        download(job["source_url"], raw)

    # Probe only supported file containers before passing streams to native processing.
    allowed = "mov,matroska,webm,avi,mp3,wav,flac,ogg,aiff,aac,mpegts,mpeg"
    flags = ["-protocol_whitelist", "file,pipe", "-format_whitelist", allowed]
    meta = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                *flags,
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(raw),
            ],
            timeout=60,
        )
    )
    seconds = float(meta["format"].get("duration", 0))
    if not math.isfinite(seconds) or seconds <= 0 or seconds > limit + 0.05:
        raise ValueError("The recording exceeds the selected duration or has no usable duration.")
    streams = meta.get("streams", [])
    if len(streams) > 32 or any(
        int(s.get("width", 0)) * int(s.get("height", 0)) > 4096 * 2304 for s in streams
    ):
        raise ValueError("The recording exceeds the worker stream or resolution limit.")
    source = folder / "input.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            *flags,
            "-i",
            str(raw),
            "-map",
            "0:V:0?",
            "-map",
            "0:a:0?",
            "-c",
            "copy",
            "-map_metadata",
            "-1",
            str(source),
        ],
        check=True,
    )
    ranges = [
        {**r, "label": r.get("label") or "Sponsor read"} for r in job.get("sponsor_ranges", [])
    ]
    if len(ranges) > 100 or any(not 0 <= r["start"] < r["end"] <= seconds for r in ranges):
        raise ValueError("A sponsor range is outside the recording.")
    if operation == "animate-scene":
        if __package__:
            from .wan import generate_scene
        else:
            from wan import generate_scene

        generate_scene(folder, result, job["prompt"], duration, job["aspect"], source)
    elif operation == "podcast":
        info = podcast.media(source)
        if not info["audio_count"]:
            raise ValueError("Podcast cleanup requires an audio track.")
        track = dict(
            info, id="master", name="Podcast", path=str(source), offset=0.0, stream=0, role="shared"
        )
        settings = {
            "title": "Podcast",
            "main": "master",
            "remove_silence": True,
            "min_silence": 0.85,
            "threshold_db": -40,
            "padding": 0.14,
            "rotate_shared": False,
            "sponsor_ranges": ranges,
        }
        product = podcast.render([track], settings, folder, lambda *_: None)
        episode = folder / ("episode.mp4" if product["kind"] == "video" else "episode.m4a")
        if episode.suffix == ".m4a":
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    str(episode),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(result),
                ],
                check=True,
            )
        else:
            episode.replace(result)
    elif operation == "clip":
        # The actual selection/export engine may find fewer eligible moments
        # than requested. Each delivered highlight must be a real encoded file
        # with a distinct owner-scoped signed upload destination.
        highlighted = render_clip(source, result, job, ranges)
        if not 1 <= len(highlighted) <= len(destinations):
            raise ValueError("The clipping engine returned an invalid highlight count.")
        exported = []
        for index, clip in enumerate(highlighted):
            item = Path(clip["file"])
            if not item.is_file() or item.stat().st_size <= 0:
                raise ValueError("A highlighted media file was not rendered.")
            if job.get("production"):
                if __package__:
                    from .production import finish
                else:
                    from production import finish

                branded = folder / f"branded-clip-{index + 1}"
                branded.mkdir(exist_ok=True)
                item = finish(item, branded, job["production"], download)
            path, url = destinations[index]
            upload_result(url, item, path)
            exported.append(
                {
                    "path": path,
                    "title": str(clip["title"])[:240],
                    "start_seconds": float(clip["start_seconds"]),
                    "end_seconds": float(clip["end_seconds"]),
                }
            )
        return {
            "path": output_path,
            "source_seconds": seconds,
            "clip_count": len(exported),
            "clips": exported,
        }
    else:
        raise ValueError("Unexpected media operation.")
    if operation == "podcast" and job.get("production"):
        if __package__:
            from .production import finish
        else:
            from production import finish

        result = finish(result, folder, job["production"], download)
    measured = measured_output_duration(result) if operation == "animate-scene" else None
    receipt = upload_result(target, result, output_path)
    if operation == "podcast":
        receipt["source_seconds"] = seconds
    elif operation == "animate-scene":
        receipt.update({"duration": measured, "kind": "video"})
    return receipt


def render_clip(source, destination, job, ranges):
    import asyncio

    from autoclip import config, db
    from autoclip.db import store
    from autoclip.db.models import Job, new_id
    from autoclip.pipeline import ingest, runner, sponsorship

    cfg = config.Settings()
    # An operator can select a configured speech model. The baseline visual job is self-contained.
    provider = os.environ.get("AUTOCLIP_WORKER_SPEECH_PROVIDER", "")
    if job.get("clip_mode") == "music":
        # Song vocals are not spoken-dialogue highlights. Use visual ranking
        # rather than hallucinating speech captions over a mastered track.
        cfg.clips.highlight_mode = "music"
        cfg.clips.min_duration_s = 15
        cfg.clips.max_duration_s = 35
        cfg.export.caption_style = "none"
    elif provider:
        if provider not in cfg.providers:
            raise ValueError("Unknown worker speech model provider.")
        cfg.active_provider = provider
        cfg.clips.highlight_mode = "speech"
    elif os.environ.get("AUTOCLIP_WORKER_DIALOGUE_MODE") == "transcript":
        cfg.clips.highlight_mode = "transcript"
        cfg.whisper.model = os.environ.get("AUTOCLIP_WORKER_WHISPER_MODEL", "small")
    else:
        cfg.clips.highlight_mode = "visual"
        cfg.export.caption_style = "none"
    if (
        os.getenv("AUTOCLIP_ENV") == "production"
        and os.getenv("AUTOCLIP_COMPUTE_HARDWARE") == "cpu"
        and job["aspect"] == "9:16"
    ):
        from autoclip import models

        # For talking-head framing, provision the same model already used
        # by the desktop tracker. A model failure falls back to centre crop.
        if not models.is_available("face_landmarker"):
            with suppress(models.ModelDownloadError):
                models.ensure("face_landmarker", timeout=30)
    cfg.export.ratio = job["aspect"]
    cfg.clips.max_clips = int(job.get("max_clips", 1))
    cfg.export.prefer_hardware_encoder = os.getenv("AUTOCLIP_COMPUTE_HARDWARE", "cpu") != "cpu"
    db.init()
    src = ingest.ingest_file(source)
    store.create_source(src)
    if ranges:
        sponsorship.write_ranges(src.id, ranges)
    task = store.create_job(
        Job(
            id=new_id(),
            source_id=src.id,
            provider=cfg.active_provider,
            settings=cfg.model_dump(mode="json"),
        )
    )
    asyncio.run(runner.PipelineRunner(task, src, settings=cfg).run())
    selected = store.list_clips(task.id)
    if not 1 <= len(selected) <= cfg.clips.max_clips:
        raise ValueError("The source did not yield eligible highlights.")
    exported = []
    for clip in selected:
        versions = store.list_exports(clip.id)
        if len(versions) != 1 or not Path(versions[0].path).is_file():
            raise ValueError("An eligible highlight was not fully exported.")
        exported.append(
            {
                "file": Path(versions[0].path),
                "title": clip.title or f"Highlight {clip.rank}",
                "start_seconds": clip.start_s,
                "end_seconds": clip.end_s,
            }
        )
    return exported


def handler(event):
    job = event.get("input", {})
    try:
        seconds = min(
            int(job["max_runtime_seconds"]), int(os.environ.get("WORKER_HARD_TIMEOUT", "3600"))
        )
        if seconds < 1:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        return {"error": "Invalid worker deadline."}
    with tempfile.TemporaryDirectory(prefix="autoclip-job-") as d:
        folder = Path(d)
        request = folder / "request.json"
        request.write_text(json.dumps(job), encoding="utf8")
        # Child media decoders need storage tickets, not server credentials.
        # Explicit allowlist prevents Supabase/DB/Stripe/provider secrets from
        # entering native parsers, subprocess diagnostics or user workspaces.
        allowed = {
            "PATH",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "TEMP",
            "TMP",
            "TMPDIR",
            "SYSTEMROOT",
            "SystemRoot",
            "WINDIR",
            "COMSPEC",
            "PATHEXT",
            "LANG",
            "LC_ALL",
            "LD_LIBRARY_PATH",
            "DYLD_LIBRARY_PATH",
            "CUDA_VISIBLE_DEVICES",
            "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
            "WAN_MODELS_DIR",
            "WAN_COMFY_HOME",
            "WAN_TEXT_MODEL",
            "WAN_SCENE_MODEL",
            "PYTHONPATH",
            "PYTHONUTF8",
            "PYTHONUNBUFFERED",
            "HF_HOME",
            "HUGGINGFACE_HUB_CACHE",
            "XDG_CACHE_HOME",
            "FFMPEG_PATH",
            "FFPROBE_PATH",
            "SUPABASE_URL",
            "ENABLE_ULTRA_HIGH_RES_MUSIC",
            "PODCAST_WHISPER_MODEL",
            "PODCAST_WHISPER_DEVICE",
            "PODCAST_WHISPER_COMPUTE",
            "AUTOCLIP_WORKER_SPEECH_PROVIDER",
            "AUTOCLIP_WORKER_DIALOGUE_MODE",
            "AUTOCLIP_WORKER_WHISPER_MODEL",
        }
        env = {k: v for k, v in os.environ.items() if k in allowed}
        hardware = job.get("hardware", "cpu")
        if hardware not in {"auto", "cpu", "gpu"}:
            return {"error": "Invalid hardware selection."}
        env.update(AUTOCLIP_HOME=str(folder / "studio"), AUTOCLIP_COMPUTE_HARDWARE=hardware)
        proc = subprocess.Popen(
            (
                [sys.executable, "-m", "cloud.worker.handler", "--render", str(folder)]
                if __package__
                else [sys.executable, __file__, "--render", str(folder)]
            ),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(os.name == "posix"),
        )
        try:
            status = proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
            proc.wait()
            return {"error": "The job exceeded its run time."}
        if status:
            return {
                "error": (folder / "failure.txt").read_text()
                if (folder / "failure.txt").exists()
                else "Media processing failed."
            }
        return json.loads((folder / "result.json").read_text())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--render"]:
        wd = Path(sys.argv[2])
        try:
            out = process(json.loads((wd / "request.json").read_text()), wd)
        except Exception as exc:
            # HTTP exceptions and ffmpeg arguments may contain private signed URLs.
            text = (
                str(exc)
                if isinstance(exc, ValueError) and "http" not in str(exc).lower()
                else "Media processing failed. Check the input, provider and storage settings."
            )
            (wd / "failure.txt").write_text(text[:240])
            sys.exit(1)
        (wd / "result.json").write_text(json.dumps(out))
    else:
        import runpod

        runpod.serverless.start({"handler": handler})
