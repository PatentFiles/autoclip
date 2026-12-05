"""Profile-scoped podcast recordings, durable edits and local exports."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import paths
from ..db import store
from ..db.models import new_id, utcnow
from ..pipeline import ingest, podcast, sponsorship
from . import podcast_brand
from .studio import ensure_profile

router = APIRouter(prefix="/api/studio/profiles/{profile_id}/podcasts", tags=["podcasts"])
_guard = threading.RLock()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="podcast")
_instance = uuid4().hex
log = logging.getLogger(__name__)


class NewEpisode(BaseModel):
    title: str = Field(min_length=1, max_length=150)


class TrackEdit(BaseModel):
    id: str
    role: str = "off"  # off, shared or a specific camera ID for a speaker mic
    stream: int = Field(default=0, ge=0)
    offset: float | None = Field(default=None, ge=-86400, le=86400, allow_inf_nan=False)


class Edit(NewEpisode):
    production: podcast_brand.Mix | None = None
    main: str
    tracks: list[TrackEdit] = Field(min_length=1, max_length=64)
    rotate_shared: bool = False
    angle_seconds: float = Field(default=16, ge=2, le=180, allow_inf_nan=False)
    remove_silence: bool = True
    threshold_db: float = Field(default=-40, ge=-80, le=-10, allow_inf_nan=False)
    min_silence: float = Field(default=0.85, ge=0.1, le=30, allow_inf_nan=False)
    padding: float = Field(default=0.14, ge=0, le=3, allow_inf_nan=False)


def _base(pid):
    ensure_profile(pid)
    if not re.fullmatch(r"[\w-]+", pid):
        raise HTTPException(404, "Unknown profile.")
    return paths.root() / "podcasts" / pid


def _folder(pid, jid):
    base = _base(pid)
    if not re.fullmatch(r"[a-f0-9]{16}", jid) or not (base / jid / "state.json").is_file():
        raise HTTPException(404, "Podcast session not found.")
    return base / jid


def _save(folder, state):
    temp = folder / ("state-" + new_id() + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, folder / "state.json")


def _state(folder):
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    if state["status"] in {"queued", "running"} and state.get("worker") != _instance:
        state.update(
            status="failed",
            error="The app closed during rendering. Your recordings are saved. Run the edit again.",
        )
        _save(folder, state)
    return state


def _editable(state):
    if state["status"] in {"queued", "running", "done"}:
        raise HTTPException(
            409,
            "This episode is rendering or already finished. Create another episode for a new edit.",
        )


@router.get("")
def episodes(profile_id: str):
    with _guard:
        return sorted(
            [_state(f.parent) for f in _base(profile_id).glob("*/state.json")],
            key=lambda row: row["created"],
            reverse=True,
        )


@router.post("", status_code=201)
def create(profile_id: str, body: NewEpisode):
    title = body.title.strip()
    if not title:
        raise HTTPException(422, "Enter an episode name.")
    folder = _base(profile_id) / new_id()
    folder.mkdir(parents=True)
    state = {
        "id": folder.name,
        "title": title,
        "created": utcnow(),
        "status": "draft",
        "phase": "",
        "progress": 0,
        "error": "",
        "tracks": [],
        "settings": None,
        "result": None,
    }
    _save(folder, state)
    return state


@router.get("/{episode_id}")
def episode(profile_id: str, episode_id: str):
    with _guard:
        return _state(_folder(profile_id, episode_id))


@router.post("/{episode_id}/tracks", status_code=201)
def upload(profile_id: str, episode_id: str, file: UploadFile = File(...)):
    folder = _folder(profile_id, episode_id)
    with _guard:
        _editable(_state(folder))
    name = Path((file.filename or "recording").replace("\\", "/")).name
    ext = Path(name).suffix.lower()
    allowed = {
        ".mp4",
        ".m4v",
        ".mkv",
        ".mov",
        ".webm",
        ".avi",
        ".mts",
        ".m2ts",
        ".wav",
        ".mp3",
        ".m4a",
        ".aac",
        ".flac",
        ".aif",
        ".aiff",
        ".ogg",
        ".opus",
    }
    if ext not in allowed:
        raise HTTPException(415, "Choose a supported audio or video file.")
    tid = new_id()
    path = folder / f"{tid}{ext}"
    saved = False
    try:
        with path.open("xb") as target:
            shutil.copyfileobj(file.file, target, length=4 * 1024 * 1024)
        info = podcast.media(path)
        track = {"id": tid, "name": name, "file": path.name, **info}
        with _guard:
            state = _state(folder)
            _editable(state)
            if len(state["tracks"]) >= 64:
                raise HTTPException(422, "An episode supports up to 64 recording inputs.")
            state["tracks"].append(track)
            state["settings"] = None
            _save(folder, state)
            saved = True
            return state
    except (ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise HTTPException(
            422, "The recording could not be opened or has no usable audio or video."
        ) from exc
    finally:
        if not saved:
            path.unlink(missing_ok=True)
        file.file.close()


@router.delete("/{episode_id}/tracks/{track_id}")
def remove_track(profile_id: str, episode_id: str, track_id: str):
    folder = _folder(profile_id, episode_id)
    with _guard:
        state = _state(folder)
        _editable(state)
        track = next((t for t in state["tracks"] if t["id"] == track_id), None)
        if not track:
            raise HTTPException(404, "Recording not found.")
        state["tracks"].remove(track)
        state.get("sponsor_protection", {}).pop(track_id, None)
        state["settings"] = None
        _save(folder, state)
        (folder / track["file"]).unlink(missing_ok=True)
        try:
            sponsor_api._review_audio(folder, track_id).unlink(missing_ok=True)
        except OSError:
            log.debug("The sponsor review file is still in use.")
        return state


def _job(folder, tracks, settings):
    def progress(phase, fraction):
        with _guard:
            state = _state(folder)
            state.update(status="running", phase=phase, progress=fraction)
            _save(folder, state)

    try:
        progress("Reading recordings", 0.01)
        result = podcast.render(tracks, settings, folder, progress)
        if settings.get("production"):
            progress("Mixing music and channel idents", 0.96)
            podcast_brand.finish_episode(folder.parent.name, folder, result, settings["production"])
        progress("Adding episode to your sources", 0.98)
        master = folder / ("episode.mp4" if result["kind"] == "video" else "episode.m4a")
        source = ingest.ingest_file(master, move=True, title=settings["title"])
        # The clipping source is the dialogue edit on its own timeline, before the show intro.
        sponsorship.write_ranges(source.id, result.get("sponsor_ranges", []))
        store.create_source(source)
        with _guard:
            state = _state(folder)
            state.update(
                status="done", progress=1, phase="Ready", result={**result, "source_id": source.id}
            )
            _save(folder, state)
    except Exception as exc:
        log.exception("Podcast assembly failed")
        with _guard:
            state = _state(folder)
            state.update(status="failed", error=str(exc)[:1500])
            _save(folder, state)


@router.post("/{episode_id}/render", status_code=202)
def assemble(profile_id: str, episode_id: str, body: Edit):
    folder = _folder(profile_id, episode_id)
    with _guard:
        state = _state(folder)
        _editable(state)
        inputs = {t["id"]: t for t in state["tracks"]}
        cameras = {tid for tid, t in inputs.items() if t["width"]}
        if body.main not in (cameras or set(inputs)):
            raise HTTPException(422, "Select the recording that sets the episode length.")
        if set(inputs) != {t.id for t in body.tracks} or len(inputs) != len(body.tracks):
            raise HTTPException(422, "Recording list changed. Reopen the episode.")
        selected = [t for t in body.tracks if t.role != "off"]
        if not selected or (any(t.role == "shared" for t in selected) and len(selected) != 1):
            raise HTTPException(
                422, "Choose one shared mix or assign individual microphones to cameras."
            )
        valid_roles = {"off", "shared", *cameras} if cameras else {"off", "shared", "voice"}
        tracks = []
        for t in body.tracks:
            item = inputs[t.id]
            if (
                t.role not in valid_roles
                or (t.role != "off" and not item["audio_count"])
                or t.stream >= max(1, item["audio_count"])
            ):
                raise HTTPException(422, "Invalid microphone or camera assignment.")
            tracks.append({**item, **t.model_dump(), "path": str(folder / item["file"])})
        settings = body.model_dump()
        settings["sponsor_ranges"] = sponsor_api.for_render(state, body.main, folder)
        settings["production"] = podcast_brand.snapshot(profile_id, body.production)
        settings["title"] = body.title.strip()
        if not settings["title"]:
            raise HTTPException(422, "Enter an episode name.")
        state.update(
            title=settings["title"],
            status="queued",
            phase="Waiting to render",
            progress=0,
            error="",
            settings=settings,
            worker=_instance,
        )
        _save(folder, state)
        _pool.submit(_job, folder, tracks, settings)
        return state


@router.get("/{episode_id}/files/{kind}")
def result_file(profile_id: str, episode_id: str, kind: str, download: bool = False):
    folder = _folder(profile_id, episode_id)
    with _guard:
        state = _state(folder)
    if state["status"] != "done":
        raise HTTPException(409, "Render the episode first.")
    if kind == "video":
        source = store.get_source(state["result"]["source_id"])
        if state["result"].get("master"):
            path = folder / state["result"]["master"]
        else:
            path = Path(source.path) if source else None
        mime = "audio/mp4" if state["result"].get("kind") == "audio" else "video/mp4"
    elif kind == "timeline":
        timeline = "master.otio" if state["result"].get("master") else "episode.otio"
        path, mime = folder / timeline, "application/json"
    else:
        raise HTTPException(404, "File not found.")
    if not path or not path.is_file():
        raise HTTPException(404, "The local export is missing.")
    title = re.sub(r"[^\w .-]", "_", state["title"]).strip(" .") or "Episode"
    return FileResponse(path, media_type=mime, filename=title + path.suffix if download else None)


from . import sponsor_api  # noqa: E402  (uses the podcast session helpers above)

router.include_router(sponsor_api.router)
