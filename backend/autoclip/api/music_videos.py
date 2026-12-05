"""Profile-local music storyboards, resumable generation, and full-song masters."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import paths
from ..db import store
from ..db.models import new_id, utcnow
from ..pipeline import music_diffusion, music_edit
from .studio import ensure_profile

router = APIRouter(prefix="/api/studio/profiles/{pid}/music-videos", tags=["music videos"])
Engine = Literal[
    "wan21_t2v_1_3b", "wan22_ti2v_5b", "wan-vace-1.3b", "wan-vace-14b", "higgsfield-kling-flash"
]
Style = Literal["realism", "paper", "clay", "cel", "anime", "comic"]
CLOUD = "higgsfield-kling-flash"
_lock = threading.RLock()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="music-video")
_cancels = {}
_instance = uuid4().hex


class Concept(BaseModel):
    source_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=160)
    idea: str = Field(min_length=1, max_length=2500)
    style: Style = "realism"
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    engine: Engine = "wan22_ti2v_5b"


class ShotEdit(BaseModel):
    id: str
    prompt: str = Field(min_length=1, max_length=5200)


class Edits(BaseModel):
    revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    engine: Engine | None = None
    shots: list[ShotEdit] = Field(default_factory=list)


class Render(BaseModel):
    revision: int = Field(ge=1)
    cloud_confirmed: bool = False
    shot_id: str | None = Field(default=None, max_length=60)


def base(pid):
    ensure_profile(pid)
    if not re.fullmatch(r"[\w-]+", pid):
        raise HTTPException(404, "Profile not found.")
    return paths.root() / "music-videos" / pid


def directory(pid, key):
    root = base(pid)
    if not re.fullmatch(r"[a-f0-9]{16}", key) or not (root / key / "project.json").is_file():
        raise HTTPException(404, "Music video not found in this profile.")
    return root / key


def write(d, item):
    tmp = d / ("state-" + uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(item, ensure_ascii=False), encoding="utf8")
    os.replace(tmp, d / "project.json")


def read(d):
    item = json.loads((d / "project.json").read_text(encoding="utf8"))
    if item["state"] in {"running", "queued"} and item.get("worker") != _instance:
        item.update(
            state="failed",
            error="AutoClip closed during generation. Resume to use the completed shots.",
        )
        for shot in item["shots"]:
            if shot["state"] == "running":
                shot["state"] = "pending"
        write(d, item)
    return item


def signature(item, shot):
    values = [
        2,
        item["engine"],
        item["aspect"],
        shot["id"],
        shot["frames"],
        shot["prompt"],
        shot["seed"],
    ]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()[:24]


def asset(d, item, shot):
    return d / "shots" / (shot["id"] + "-" + signature(item, shot) + ".mp4")


def version(item):
    data = [signature(item, shot) for shot in item["shots"]]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()[:24]


def master(d, item):
    # An edited storyboard never changes a previous vault entry's media.
    return d / ("music-" + version(item) + ".mp4")


def present(d, item):
    shots = [dict(s) for s in item["shots"]]
    for shot in shots:
        if shot["state"] != "running":
            shot["state"] = "done" if asset(d, item, shot).is_file() else "pending"
    missing = [s for s in shots if s["state"] != "done"]
    result = {k: v for k, v in item.items() if k not in {"worker", "source_stamp"}}
    return dict(
        result,
        shots=shots,
        remaining_shots=len(missing),
        cloud_billable_seconds=sum(max(3, math.ceil(s["frames"] / 24)) for s in missing),
    )


def source_file(key):
    s = store.get_source(key)
    if not s or not s.has_audio or not Path(s.path).is_file():
        raise HTTPException(422, "Choose an available recording with an audio track.")
    p = Path(s.path)
    stat = p.stat()
    return s, p, [stat.st_size, stat.st_mtime_ns]


@router.get("")
def projects(pid: str):
    with _lock:
        return sorted(
            [present(p.parent, read(p.parent)) for p in base(pid).glob("*/project.json")],
            key=lambda row: row["created"],
            reverse=True,
        )


@router.get("/readiness")
def readiness(pid: str, engine: Engine):
    ensure_profile(pid)
    if engine in music_diffusion.ENGINES:
        return music_diffusion.probe_engine(engine)
    if engine.startswith("wan-vace-"):
        from ..pipeline.cinema_motion import probe_engine

        state = probe_engine(engine)
        return {
            "ready": state["ready"],
            "engine": engine,
            "issues": [str(state.get("error") or "Install the required VACE models.")]
            if not state["ready"]
            else [],
            "models": state.get("models", {}),
            "docs_url": "https://comfyanonymous.github.io/ComfyUI_examples/wan/",
        }
    from .cinema import require_engine

    try:
        require_engine("music", engine)
    except (HTTPException, ValueError) as exc:
        return {
            "ready": False,
            "engine": engine,
            "issues": [str(getattr(exc, "detail", exc))],
            "models": {},
            "docs_url": "",
        }
    return {"ready": True, "engine": engine, "issues": [], "models": {}, "docs_url": ""}


@router.post("", status_code=201)
def create(pid: str, body: Concept):
    root = base(pid)
    s, path, stamp = source_file(body.source_id)
    title, idea = body.title.strip(), body.idea.strip()
    if not title or not idea:
        raise HTTPException(422, "Enter a title and a visual concept.")
    try:
        duration, bpm, shots = music_edit.storyboard(path, idea, body.style, secrets.randbits(30))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    key = new_id()
    d = root / key
    (d / "shots").mkdir(parents=True)
    item = {
        "id": key,
        "created": utcnow(),
        **body.model_dump(),
        "title": title,
        "idea": idea,
        "source_title": s.title,
        "source_stamp": stamp,
        "duration": duration,
        "bpm": bpm,
        "fps": 24,
        "shots": shots,
        "revision": 1,
        "state": "draft",
        "error": "",
        "progress": 0,
    }
    write(d, item)
    return present(d, item)


@router.get("/{key}")
def project(pid: str, key: str):
    with _lock:
        d = directory(pid, key)
        return present(d, read(d))


def editable(item, revision):
    if item["revision"] != revision:
        raise HTTPException(409, "This storyboard changed. Reload before saving or generating.")
    if item["state"] in {"running", "queued"}:
        raise HTTPException(409, "Stop the current render before editing this storyboard.")


@router.patch("/{key}")
def patch(pid: str, key: str, body: Edits):
    with _lock:
        d = directory(pid, key)
        item = read(d)
        editable(item, body.revision)
        before = version(item)
        if body.title is not None:
            if not body.title.strip():
                raise HTTPException(422, "Enter a project title.")
            item["title"] = body.title.strip()
        if body.engine:
            item["engine"] = body.engine
        updates = {s.id: s.prompt.strip() for s in body.shots}
        if (
            len(updates) != len(body.shots)
            or not set(updates) <= {s["id"] for s in item["shots"]}
            or any(not p for p in updates.values())
        ):
            raise HTTPException(
                422, "Choose existing shots and give each a distinct entry with a nonempty prompt."
            )
        for s in item["shots"]:
            if s["id"] in updates:
                s["prompt"] = updates[s["id"]]
        if before != version(item):
            item.update(state="done" if master(d, item).is_file() else "draft", error="")
        item["shots"] = present(d, item)["shots"]
        done = sum(s["frames"] for s in item["shots"] if s["state"] == "done")
        item.update(
            revision=item["revision"] + 1,
            progress=100
            if item["state"] == "done"
            else int(98 * done / sum(s["frames"] for s in item["shots"])),
        )
        write(d, item)
        return present(d, item)


def generate(output, item, shot, progress, cancelled, receipt):
    width, height = music_edit.dimensions(item["engine"], item["aspect"])
    args = {
        "prompt": shot["prompt"],
        "duration": shot["frames"] / 24,
        "width": width,
        "height": height,
        "progress": progress,
        "cancelled": cancelled,
    }
    if item["engine"] == CLOUD:
        from ..pipeline import cinema_cloud

        return cinema_cloud.generate_shot(output, receipt=receipt, **args)
    if item["engine"].startswith("wan-vace-"):
        from ..pipeline import cinema_motion

        return cinema_motion.generate_shot(output, model=item["engine"], seed=shot["seed"], **args)
    return music_diffusion.generate_shot(output, model=item["engine"], seed=shot["seed"], **args)


def work(d, item, song, event, selected=None):
    total = sum(s["frames"] for s in item["shots"])
    complete = sum(
        s["frames"]
        for s in item["shots"]
        if (selected and selected != s["id"]) and asset(d, item, s).is_file()
    )
    try:
        item["state"] = "running"
        with _lock:
            write(d, item)
        for shot in item["shots"]:
            if selected and selected != shot["id"]:
                continue
            if event.is_set():
                raise InterruptedError("Render cancelled. Completed shots are saved.")
            result = asset(d, item, shot)
            if not result.is_file():
                shot["state"] = "running"
                with _lock:
                    write(d, item)

                def progress(fraction, completed_frames=complete, shot_frames=shot["frames"]):
                    percent = int(
                        96
                        * (completed_frames + max(0, min(float(fraction), 1)) * shot_frames)
                        / total
                    )
                    if percent != item["progress"]:
                        item["progress"] = percent
                        with _lock:
                            write(d, item)

                with tempfile.TemporaryDirectory(dir=d) as temp:
                    raw = Path(temp) / (
                        "generated.webm"
                        if item["engine"] in music_diffusion.ENGINES
                        else "generated.mp4"
                    )
                    part = Path(temp) / "ready.mp4"
                    generate(
                        raw, item, shot, progress, event.is_set, result.with_suffix(".receipt.json")
                    )
                    if event.is_set():
                        raise InterruptedError("Render cancelled. Completed shots are saved.")
                    music_edit.conform(raw, part, shot["frames"], item["aspect"])
                    part.replace(result)
            shot["state"] = "done"
            complete += shot["frames"]
            item["progress"] = int(96 * complete / total)
            with _lock:
                write(d, item)
        if event.is_set():
            raise InterruptedError("Render cancelled. Completed shots are saved.")
        if selected:
            item.update(state="draft", error="")
            return
        item["progress"] = 98
        with _lock:
            write(d, item)
        with tempfile.TemporaryDirectory(dir=d) as temp:
            output = Path(temp) / "music.mp4"
            ordered = [{**s, "asset": asset(d, item, s).name} for s in item["shots"]]
            music_edit.assemble(d, song, ordered, item["duration"], output)
            if event.is_set():
                raise InterruptedError("Render cancelled. Completed shots are saved.")
            output.replace(master(d, item))
        item.update(state="done", progress=100, error="")
    except InterruptedError as exc:
        item.update(state="cancelled", error=str(exc)[:600])
    except Exception as exc:
        info = getattr(exc, "stderr", b"")
        detail = info.decode(errors="replace") if isinstance(info, bytes) else str(info or "")
        item.update(
            state="failed", error=(detail.strip() or str(getattr(exc, "detail", exc)))[:800]
        )
    finally:
        for shot in item["shots"]:
            if shot["state"] == "running":
                shot["state"] = "pending"
        with _lock:
            write(d, item)
            _cancels.pop(d, None)


@router.post("/{key}/render", status_code=202)
def render(pid: str, key: str, body: Render):
    with _lock:
        d = directory(pid, key)
        item = read(d)
        editable(item, body.revision)
        if item["state"] == "done" and master(d, item).is_file():
            return present(d, item)
        _, song, stamp = source_file(item["source_id"])
        if stamp != item["source_stamp"]:
            raise HTTPException(
                409, "The audio file changed. Plan a new storyboard from the updated recording."
            )
        shots = present(d, item)["shots"]
        if body.shot_id:
            target = next((s for s in shots if s["id"] == body.shot_id), None)
            if not target:
                raise HTTPException(404, "Choose a shot in this storyboard.")
            if target["state"] == "done":
                return present(d, item)
        if any(s["state"] != "done" for s in shots):
            if item["engine"] == CLOUD and not body.cloud_confirmed:
                raise HTTPException(422, "Confirm the paid generation for the remaining shots.")
            from .cinema import require_engine

            require_engine("music", item["engine"])
        event = threading.Event()
        _cancels[d] = event
        item.update(state="queued", error="", worker=_instance, revision=item["revision"] + 1)
        write(d, item)
        snapshot = present(d, item)
        _pool.submit(work, d, item, song, event, body.shot_id)
        return snapshot


@router.post("/{key}/cancel")
def cancel(pid: str, key: str):
    with _lock:
        d = directory(pid, key)
        if d in _cancels:
            _cancels[d].set()
        return present(d, read(d))


@router.get("/{key}/file")
def file(pid: str, key: str, download: bool = False):
    with _lock:
        d = directory(pid, key)
        item = read(d)
        p = master(d, item)
        if item["state"] != "done" or not p.is_file():
            raise HTTPException(409, "Finish rendering the music video first.")
        title = re.sub(r"[^\w .-]", "", item["title"]).strip()[:90] or "Music video"
        return FileResponse(
            p, media_type="video/mp4", filename=title + ".mp4" if download else None
        )


@router.get("/{key}/shots/{sid}/file")
def shot_file(pid: str, key: str, sid: str):
    with _lock:
        d = directory(pid, key)
        item = read(d)
        shot = next((s for s in item["shots"] if s["id"] == sid), None)
        if not shot or not asset(d, item, shot).is_file():
            raise HTTPException(404, "This shot has not finished rendering.")
        return FileResponse(asset(d, item, shot), media_type="video/mp4")


@router.post("/{key}/vault")
def vault(pid: str, key: str):
    from .restyle import register_video_in_vault

    with _lock:
        d = directory(pid, key)
        item = read(d)
        p = master(d, item)
        if item["state"] != "done" or not p.is_file():
            raise HTTPException(409, "Finish rendering the music video first.")
        # Media version determines the export ID so a later revision cannot replace
        # a clip that is already in the library or in the publishing queue.
        vault_id = hashlib.sha256((key + version(item)).encode()).hexdigest()[:16]
        return register_video_in_vault(vault_id, p, item["title"])


def stop_workers():
    """The desktop shutdown path can stop polling without forfeiting saved shots."""
    with _lock:
        for event in _cancels.values():
            event.set()
