"""Local scene restyling, thumbnail rendering and durable render history."""

from __future__ import annotations

import io
import json
import re
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from .. import paths
from ..db import connection, store
from ..db.models import new_id, utcnow
from ..pipeline import local_cover
from ..pipeline import restyle as render
from .studio import active_profile

router = APIRouter(prefix="/api/restyle", tags=["restyle"])
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scene-render")
_lock = threading.RLock()
_cancel: dict[str, threading.Event] = {}
_session = uuid.uuid4().hex


def stop_workers():
    """Request cooperative stop for this process's renders during application shutdown."""
    with _lock:
        for active in _cancel.values():
            active.set()


class Options(BaseModel):
    source_id: str = Field(min_length=1, max_length=80)
    kind: Literal["video", "thumbnail"] = "video"
    preset: str = "paper"
    engine: Literal["local", "comfy", "motion"] = "local"
    prompt: str = Field(default="", max_length=3600)
    seed: int | None = Field(default=None, ge=0, le=2**53 - 1)
    cloud_confirmed: bool = False
    resolution: Literal["480p", "720p"] = "480p"
    model: str = Field(default="", max_length=240)
    start: float = Field(default=0, ge=0, allow_inf_nan=False)
    end: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    headline: str = Field(default="", max_length=140)


def source_for(key):
    source = store.get_source(key)
    if not source:
        raise HTTPException(404, "Source no longer exists.")
    if not source.has_video or not Path(source.path).is_file():
        raise HTTPException(422, "Choose an available local source with a video track.")
    return source


def folder():
    return paths.root() / "studio-renders" / active_profile()


def persist(directory, item):
    with _lock:
        tmp = directory / (uuid.uuid4().hex + ".tmp")
        tmp.write_text(json.dumps(item), encoding="utf-8")
        tmp.replace(directory / "render.json")


def load(directory):
    with _lock:
        try:
            item = json.loads((directory / "render.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise HTTPException(404, "Render not found.") from None
        if item["state"] in {"queued", "running"} and item.get("session") != _session:
            message = "AutoClip closed before this render finished."
            if item.get("model") == "higgsfield-kling-flash":
                message += " Resume this render to check its saved provider receipt."
            else:
                message += " Start it again."
            item.update(state="interrupted", error=message)
            persist(directory, item)
        return item


def render_dir(key):
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise HTTPException(404, "Render not found.")
    return folder() / key


def artifact(directory, kind):
    return directory / ("thumbnail.jpg" if kind == "thumbnail" else "scene.mp4")


def work(directory, item, options, source, cancel):
    outfile = artifact(directory, options.kind)
    staging = directory / ("partial" + outfile.suffix)
    previous = -1

    def progress(value):
        nonlocal previous
        percent = max(0, min(99, int(100 * value)))
        if previous != percent:
            previous = percent
            item["progress"] = percent
            persist(directory, item)

    try:
        if cancel.is_set():
            raise InterruptedError("Render cancelled.")
        item["state"] = "running"
        progress(0)
        model = options.model if options.engine == "comfy" else None
        if options.engine == "motion":
            from ..pipeline import cinema_motion

            direction = cinema_motion.composition(options.prompt, options.preset)
            if options.model == "higgsfield-kling-flash":
                from ..pipeline import cinema_cloud

                cinema_cloud.render_scene(
                    Path(source.path),
                    staging,
                    start=options.start,
                    end=item["end"],
                    prompt=direction,
                    progress=progress,
                    cancelled=cancel.is_set,
                    receipt_dir=directory,
                )
            else:
                cinema_motion.render_scene(
                    Path(source.path),
                    staging,
                    start=options.start,
                    end=item["end"],
                    prompt=direction,
                    model=options.model,
                    seed=item["seed"],
                    resolution=options.resolution,
                    progress=progress,
                    cancelled=cancel.is_set,
                )
        elif options.kind == "thumbnail":
            render.render_image(
                Path(source.path), staging, options.start, options.preset, model, options.headline
            )
        else:
            render.render_video(
                Path(source.path),
                staging,
                options.start,
                item["end"],
                source.duration_s,
                options.preset,
                model,
                progress,
                cancel.is_set,
            )
        if cancel.is_set():
            raise InterruptedError("Render cancelled.")
        staging.replace(outfile)
        item.update(state="done", progress=100)
    except InterruptedError:
        item.update(state="cancelled", error="Render cancelled.")
    except Exception as exc:
        item.update(state="failed", error=str(exc) or type(exc).__name__)
    finally:
        staging.unlink(missing_ok=True)
        with _lock:
            persist(directory, item)
            _cancel.pop(item["id"], None)


@router.get("/presets")
def presets():
    return [
        {
            "id": key,
            "name": value[0],
            "description": value[1].partition(" • ")[2],
            "reference": value[1].partition(" • ")[0],
        }
        for key, value in render.PRESETS.items()
    ]


@router.get("/motion-presets")
def motion_presets():
    from ..pipeline.cinema_motion import STYLES

    return [
        {"id": key, "name": name, "description": about, "default_prompt": prompt}
        for key, (name, about, prompt) in STYLES.items()
    ]


@router.get("/models")
def models():
    try:
        address, names = local_cover.discover()
        return {"available": True, "address": address, "models": names}
    except Exception:
        return {"available": False, "address": None, "models": []}


class ModelCheck(BaseModel):
    model: str = Field(min_length=1, max_length=240)


@router.post("/models/test")
def check_model(payload: ModelCheck):
    # Check execution rather than treating a listed filename as a working model.
    frame = Image.new("RGB", (256, 256), "#d7b998")
    ImageDraw.Draw(frame).ellipse((44, 58, 198, 212), fill="#417074")
    try:
        output = local_cover.generate(
            frame, payload.model, "simple two-tone clay sculpture", seed=31, denoise=0.5, steps=4
        )
        if output.size != frame.size:
            raise ValueError("ComfyUI returned an invalid test image.")
        return {"verified": True, "model": payload.model}
    except Exception as exc:
        raise HTTPException(
            422, str(exc) or "ComfyUI could not run the selected checkpoint."
        ) from exc


@router.get("/source/{key}/candidates")
def candidates(key: str):
    from ..pipeline.media_art import ranked_frames

    source = source_for(key)
    try:
        return ranked_frames(Path(source.path))
    except Exception as exc:
        raise HTTPException(422, f"Could not suggest thumbnail frames: {exc}") from exc


@router.get("/source/{key}/scenes")
def scenes(key: str):
    source = source_for(key)
    try:
        return render.scenes(Path(source.path), source.duration_s)
    except Exception as exc:
        raise HTTPException(422, f"Could not detect scenes: {exc}") from exc


@router.get("/source/{key}/cuts")
def cuts(key: str):
    source_for(key)
    with connection() as db:
        rows = db.execute(
            """
            SELECT c.id, c.title, c.start_s AS start, c.end_s AS end FROM clips c
            JOIN jobs j ON j.id = c.job_id
            WHERE j.source_id=? AND c.status != 'discarded' ORDER BY c.start_s
        """,
            (key,),
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/source/{key}/frame")
def frame(key: str, second: float = Query(0, ge=0, allow_inf_nan=False), preset: str = "original"):
    source = source_for(key)
    if preset not in render.PRESETS or second >= source.duration_s:
        raise HTTPException(422, "Choose a frame inside the video and an available style.")
    try:
        bgr = render.style_frame(render.frame_at(Path(source.path), second), preset)
        image = render.image_of(bgr)
        image.thumbnail((896, 640))
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=85)
        return Response(
            buf.getvalue(),
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=3600"},
        )
    except Exception as exc:
        raise HTTPException(422, f"Frame unavailable: {exc}") from exc


@router.post("/renders", status_code=202)
def create(options: Options):
    source = source_for(options.source_id)
    end = source.duration_s if options.end is None else min(options.end, source.duration_s)
    if options.start >= end:
        raise HTTPException(422, "Select a range inside the source.")
    if options.engine == "motion":
        from ..pipeline.cinema_motion import MODELS, STYLES
        from .cinema import require_engine

        if options.kind != "video" or options.preset not in STYLES:
            raise HTTPException(422, "Choose a video generation style.")
        if options.model not in {*MODELS, "higgsfield-kling-flash"}:
            raise HTTPException(422, "Choose an available video generation model.")
        if options.model == "higgsfield-kling-flash" and not options.cloud_confirmed:
            raise HTTPException(
                422, "Confirm the estimated cloud charge and source upload before generating."
            )
        if options.resolution == "720p" and options.model != "wan-vace-14b":
            raise HTTPException(422, "The local 720p profile requires Wan VACE 14B.")
        require_engine("motion", options.model)
    elif options.preset not in render.PRESETS:
        raise HTTPException(422, "Select an available style.")
    if options.engine == "comfy":
        if options.preset == "original":
            raise HTTPException(422, "Choose a style for neural rendering.")
        if not options.model or options.model not in models()["models"]:
            raise HTTPException(
                422, "Start local ComfyUI and select an installed SD 1.5 or SDXL checkpoint."
            )
    key = new_id()
    directory = folder() / key
    directory.mkdir(parents=True)
    record = {
        **options.model_dump(),
        "end": end,
        "id": key,
        "title": source.title,
        "state": "queued",
        "progress": 0,
        "created": utcnow(),
        "session": _session,
    }
    if options.engine == "motion":
        record["seed"] = (
            (secrets.randbits(53) if options.seed is None else options.seed)
            if options.model != "higgsfield-kling-flash"
            else None
        )
    cancel = threading.Event()
    with _lock:
        persist(directory, record)
        _cancel[key] = cancel
        _pool.submit(work, directory, dict(record), options, source, cancel)
    return record


@router.get("/renders")
def history(kind: Literal["video", "thumbnail"] = "video"):
    items = [load(path.parent) for path in folder().glob("*/render.json")]
    return sorted((r for r in items if r["kind"] == kind), key=lambda r: r["created"], reverse=True)


@router.post("/renders/{key}/cancel")
def cancel(key: str):
    load(render_dir(key))
    with _lock:
        event = _cancel.get(key)
        if event:
            event.set()
    return {"requested": bool(event)}


class ResumeCloud(BaseModel):
    cloud_confirmed: bool = False


@router.post("/renders/{key}/resume", status_code=202)
def resume(key: str, consent: ResumeCloud):
    """Continue exactly this paid job and its saved receipts after explicit confirmation."""
    if not consent.cloud_confirmed:
        raise HTTPException(422, "Confirm the possible cloud charge before resuming.")
    directory = render_dir(key)
    record = load(directory)
    if record.get("engine") != "motion" or record.get("model") != "higgsfield-kling-flash":
        raise HTTPException(409, "Choose a hosted video generation job to resume.")
    options = Options.model_validate({**record, "cloud_confirmed": True})
    source = source_for(options.source_id)
    from .cinema import require_engine

    require_engine("motion", options.model)
    # A second click, or another open tab, must never start another provider request
    # while the first resume is running. The receipt directory survives restarts.
    with _lock:
        record = load(directory)
        if record["state"] not in {"failed", "interrupted", "cancelled"} or key in _cancel:
            raise HTTPException(409, "This render is already running or complete.")
        record.update(state="queued", error="", session=_session, progress=0, cloud_confirmed=True)
        persist(directory, record)
        event = threading.Event()
        _cancel[key] = event
        _pool.submit(work, directory, dict(record), options, source, event)
    return record


@router.get("/renders/{key}/file")
def file(key: str, download: bool = False):
    directory = render_dir(key)
    item = load(directory)
    path = artifact(directory, item["kind"])
    if item["state"] != "done" or not path.is_file():
        raise HTTPException(404, "This render has no completed output.")
    name = re.sub(r"[^\w .-]", "", item["title"]).strip()[:90] or "AutoClip"
    return FileResponse(
        path,
        media_type="image/jpeg" if item["kind"] == "thumbnail" else "video/mp4",
        filename=f"{name}-{item['preset']}{path.suffix}" if download else None,
    )


@router.post("/renders/{key}/vault")
def save_to_vault(key: str):
    """Register a finished render atomically, with no second media copy or inference."""
    directory = render_dir(key)
    item = load(directory)
    output = artifact(directory, item["kind"])
    if item["state"] != "done" or item["kind"] != "video" or not output.is_file():
        raise HTTPException(422, "Finish rendering a video before saving it to the clip library.")
    from ..pipeline.cinema_motion import STYLES

    styles = STYLES if item.get("engine") == "motion" else render.PRESETS
    title = f"{item['title']} – {styles[item['preset']][0]}"
    return register_video_in_vault(key, output, title)


def register_video_in_vault(key: str, output: Path, title: str):
    from ..pipeline.ffmpeg import probe
    from ..pipeline.media_art import atomic_write
    from ..pipeline.runner import JobWorkspace
    from ..pipeline.transcript import Transcript

    info = probe(output)
    stamp = utcnow()
    transcript = JobWorkspace(key).transcript
    transcript.parent.mkdir(parents=True, exist_ok=True)
    if not transcript.exists():
        atomic_write(transcript, json.dumps(Transcript(source="visual").to_dict()).encode())
    # Each render owns an idempotent linked set of rows, one ID across tables.
    # A failed statement rolls back all four rows. Queue and vault see the same export.
    with connection() as db:
        db.execute(
            """INSERT INTO sources(id,type,filename,path,title,duration_s,width,height,
                      fps,has_audio,has_video,created_at) VALUES(?,'upload',?,?,?,?,?,?,?,?,1,?)
                      ON CONFLICT(id) DO NOTHING""",
            (
                key,
                output.name,
                str(output),
                title,
                info.duration_s,
                info.width,
                info.height,
                info.fps,
                info.has_audio,
                stamp,
            ),
        )
        db.execute(
            (
                "INSERT INTO jobs(id,source_id,status,current_stage,progress,provider,"
                "settings_json,\n                      created_at,updated_at,"
                "finished_at) VALUES(?,?,'done','export',1,'local',?,?,?,?)\n          "
                "            ON CONFLICT(id) DO "
                "NOTHING"
            ),
            (
                key,
                key,
                json.dumps(
                    {"clips": {"highlight_mode": "visual"}, "export": {"caption_style": "none"}}
                ),
                stamp,
                stamp,
                stamp,
            ),
        )
        db.execute(
            """INSERT INTO clips(id,job_id,rank,start_s,end_s,title,status,created_at)
                      VALUES(?,?,1,0,?,?,'exported',?) ON CONFLICT(id) DO NOTHING""",
            (key, key, info.duration_s, title, stamp),
        )
        db.execute(
            """INSERT INTO clip_edits(clip_id,edited_words_json,caption_style,ratio,updated_at)
                      VALUES(?,'[]','none','source',?) ON CONFLICT(clip_id) DO NOTHING""",
            (key, stamp),
        )
        db.execute(
            """INSERT INTO transcripts(job_id,json_path,source,created_at)
                      VALUES(?,?,'visual',?) ON CONFLICT(job_id) DO NOTHING""",
            (key, str(transcript), stamp),
        )
        db.execute(
            (
                "INSERT INTO exports(id,clip_id,path,ratio,style,size_bytes,"
                "created_at)\n                      VALUES(?,?,?,'source','none',?,?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "ratio='source'"
            ),
            (key, key, str(output), output.stat().st_size, stamp),
        )
    return {"clip_id": key, "export_id": key}
