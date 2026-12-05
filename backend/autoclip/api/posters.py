"""Small, locally cached frame previews for existing projects and individual clips."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .. import paths
from ..db import store
from ..pipeline import media_art
from .media_art import selected_cover_path

router = APIRouter(tags=["previews"])


def _image(path: Path) -> FileResponse:
    return FileResponse(
        path, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"}
    )


def _frame(video: Path, directory: Path, frame_index: int) -> FileResponse:
    if not video.is_file():
        raise HTTPException(404, "The video file is unavailable.")
    stat = video.stat()
    key = hashlib.sha256(
        f"{video}|{stat.st_size}|{stat.st_mtime_ns}|{frame_index}".encode()
    ).hexdigest()[:24]
    path = directory / f"{key}.jpg"
    if not path.is_file():
        try:
            image = media_art.read_frame(video, frame_index)
            image.thumbnail((448, 336))
            directory.mkdir(parents=True, exist_ok=True)
            media_art.atomic_write(path, media_art.jpeg_bytes(image))
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "A video preview is unavailable.") from exc
    return _image(path)


def _job_source(job_id: str):
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Project not found.")
    source = store.get_source(job.source_id)
    if not source or not source.has_video:
        raise HTTPException(404, "This project has no video preview.")
    return source


@router.get("/jobs/{job_id}/thumbnail")
def project_thumbnail(job_id: str):
    source = _job_source(job_id)
    directory = paths.job_work_dir(job_id)
    # Prepare already generated this strip, including for failed and older projects.
    for filename in ("thumb_00002.jpg", "thumb_00001.jpg"):
        path = directory / "thumbnails" / filename
        if path.is_file() and path.stat().st_size:
            return _image(path)
    index = int(min(2.0, source.duration_s * 0.15) * (source.fps or 1.0))
    return _frame(Path(source.path), directory / "posters", index)


@router.get("/clips/{clip_id}/thumbnail")
def clip_thumbnail(clip_id: str, export_id: str | None = None):
    clip = store.get_clip(clip_id)
    if not clip:
        raise HTTPException(404, "Clip not found.")
    directory = paths.job_work_dir(clip.job_id) / "posters"
    if export_id:
        export = store.get_export(export_id)
        if not export or export.clip_id != clip.id:
            raise HTTPException(404, "Export not found for this clip.")
        cover = selected_cover_path(export.id)
        if cover:
            return _image(cover)
        if Path(export.path).is_file():
            return _frame(Path(export.path), directory, 0)
    source = _job_source(clip.job_id)
    seconds = clip.start_s + max(0, clip.end_s - clip.start_s) / 2
    return _frame(Path(source.path), directory, int(seconds * (source.fps or 1.0)))
