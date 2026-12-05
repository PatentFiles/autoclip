"""Local production library. A release keeps the idents selected when it was scheduled."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import paths
from ..db.models import new_id
from ..pipeline import podcast, podcast_production
from .studio import active_profile, ensure_profile

router = APIRouter(
    prefix="/api/studio/profiles/{profile_id}/production", tags=["podcast production"]
)
_lock = threading.RLock()
_render_locks = [threading.Lock() for _ in range(32)]
AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".ogg", ".opus"}
VIDEO = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
AssetKind = Literal["music", "intro", "outro"]


class Mix(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intro: str = Field(default="", pattern="^([a-f0-9]{16})?$")
    outro: str = Field(default="", pattern="^([a-f0-9]{16})?$")
    music: str = Field(default="", pattern="^([a-f0-9]{16})?$")
    gain_db: float = Field(default=-24, ge=-45, le=-12, allow_inf_nan=False)


class Defaults(BaseModel):
    episode: Mix = Field(default_factory=Mix)
    clips: bool = False


def _root(pid):
    if not re.fullmatch(r"[\w-]+", pid):
        raise HTTPException(404, "Unknown profile.")
    return paths.root() / "production-media" / "profiles" / pid


def _shared():
    return paths.root() / "production-media" / "shared-music"


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(new_id() + ".tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def defaults(pid):
    path = _root(pid) / "defaults.json"
    return (
        Defaults.model_validate_json(path.read_text(encoding="utf-8"))
        if path.is_file()
        else Defaults()
    )


def _locate(pid, aid, expected=None):
    if not re.fullmatch("[a-f0-9]{16}", aid):
        raise HTTPException(404, "Media asset not found.")
    for folder in (_root(pid) / "assets", _shared()):
        path = folder / aid / "info.json"
        if path.is_file():
            row = json.loads(path.read_text(encoding="utf-8"))
            if expected and row["kind"] != expected:
                raise HTTPException(422, "Select media from the matching library.")
            file = path.parent / ("source" + row["suffix"])
            if not file.is_file():
                raise HTTPException(410, "The saved media file is missing.")
            return row, file
    raise HTTPException(404, "The selected media is unavailable for this profile.")


def resolve(pid, mix):
    return {
        kind: _locate(pid, asset, kind)[1]
        for kind in ("intro", "outro", "music")
        if (asset := getattr(mix, kind))
    }


@router.get("")
def library(profile_id: str):
    ensure_profile(profile_id)
    rows = []
    for folder in (_root(profile_id) / "assets", _shared()):
        for path in folder.glob("*/info.json"):
            rows.append(json.loads(path.read_text(encoding="utf-8")))
    return {
        "assets": sorted(rows, key=lambda r: (r["name"].casefold(), r["id"])),
        "defaults": defaults(profile_id),
    }


@router.put("/defaults")
def save_defaults(profile_id: str, body: Defaults):
    ensure_profile(profile_id)
    resolve(profile_id, body.episode)
    with _lock:
        _atomic(_root(profile_id) / "defaults.json", body.model_dump())
    return body


@router.post("/assets", status_code=201)
def upload(
    profile_id: str,
    kind: AssetKind = Form(...),
    file: UploadFile = File(...),
    shared: bool = Form(False),
):
    ensure_profile(profile_id)
    if shared and kind != "music":
        raise HTTPException(422, "Only music can be shared between profiles.")
    name = Path((file.filename or "media").replace("\\", "/")).name
    ext = Path(name).suffix.lower()
    if ext not in (AUDIO | VIDEO):
        raise HTTPException(415, "Choose an audio or video recording.")
    collection = _shared() if shared else _root(profile_id) / "assets"
    collection.mkdir(parents=True, exist_ok=True)
    aid = new_id()
    # Publish the audio/video and its metadata as a unit. Readers only see finished assets.
    with tempfile.TemporaryDirectory(dir=collection) as temp:
        stage = Path(temp) / "asset"
        stage.mkdir()
        media = stage / ("source" + ext)
        try:
            with media.open("xb") as out:
                shutil.copyfileobj(file.file, out, length=4 * 1024**2)
            info = podcast.media(media)
            if kind == "music" and not info["audio_count"]:
                raise ValueError("A music track needs an audio stream.")
            row = {
                "id": aid,
                "name": Path(name).stem[:180],
                "kind": kind,
                "suffix": ext,
                "duration": info["duration"],
                "has_video": bool(info["width"]),
                "shared": shared,
            }
            _atomic(stage / "info.json", row)
            stage.replace(collection / aid)
        except (ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise HTTPException(
                422, str(exc) if isinstance(exc, ValueError) else "Cannot open the recording."
            ) from exc
        finally:
            file.file.close()
    return row


@router.get("/assets/{asset_id}")
def preview(profile_id: str, asset_id: str):
    ensure_profile(profile_id)
    row, path = _locate(profile_id, asset_id)
    return FileResponse(
        path, filename=row["name"] + row["suffix"], content_disposition_type="inline"
    )


def snapshot(pid, mix=None):
    """Resolve profile inheritance before queueing an episode."""
    if mix is None:
        mix = defaults(pid).episode
    resolve(pid, mix)
    return mix.model_dump()


def finish_episode(pid, folder, result, saved_mix):
    mix = Mix.model_validate(saved_mix)
    assets = resolve(pid, mix)
    if not assets:
        return
    ext = ".mp4" if result["kind"] == "video" else ".m4a"
    body, output = folder / ("episode" + ext), folder / ("master" + ext)
    result.update(podcast_production.master(body, output, **assets, gain_db=mix.gain_db))
    podcast_production.finish_timeline(folder, output, result)
    result["master"] = output.name


def clip_settings(pid, *, own_intro=False):
    chosen = defaults(pid)
    plan = {}
    if chosen.clips:
        if chosen.episode.intro and not own_intro:
            plan["intro"] = chosen.episode.intro
        if chosen.episode.outro:
            plan["outro"] = chosen.episode.outro
    return plan


def branded_export(record, *, pid=None, plan=None, own_intro=False):
    """Keep the editable export clean. Cache the completed variant for repeat deliveries."""
    pid = pid or active_profile()
    if plan is None:
        plan = clip_settings(pid, own_intro=own_intro or bool(record.base_export_id))
    body = Path(record.path)
    if not plan:
        return body
    mix = Mix.model_validate(plan)
    assets = resolve(pid, mix)
    stat = body.stat()
    identity = json.dumps([record.id, pid, stat.st_mtime_ns, stat.st_size, plan], sort_keys=True)
    key = hashlib.sha256(identity.encode()).hexdigest()
    folder = _root(pid) / "renders"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (key + ".mp4")
    with _render_locks[int(key[:4], 16) % len(_render_locks)]:
        if not target.is_file():
            podcast_production.master(body, target, **assets)
    return target
