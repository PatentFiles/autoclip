"""Artwork endpoints accept export IDs, never arbitrary filesystem paths or server URLs."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..db import store
from ..pipeline import local_cover, media_art

router = APIRouter(tags=["artwork"])
_generation_slot = threading.BoundedSemaphore(1)


def _export(export_id: str):
    record = store.get_export(export_id)
    if not record or not Path(record.path).is_file():
        raise HTTPException(404, "The rendered export is missing.")
    return record


def require_current_watermark(export) -> None:
    clip = store.get_clip(export.clip_id)
    if clip is None or clip.watermark != export.watermark:
        raise HTTPException(
            409,
            (
                "This export has a different watermark. Render the clip again and "
                "select the new "
                "export."
            ),
        )


def _art_path(record, *, preview: bool = False) -> Path:
    # An older project can have two export records pointing to the same media filename.
    # Keep approvals independent even when the original footage was shared on disk.
    key = hashlib.sha256(record.id.encode()).hexdigest()[:24]
    suffix = ".preview.jpg" if preview else ".jpg"
    return Path(record.path).parent / ("cover-" + key + suffix)


def selected_cover_path(export_id: str) -> Path | None:
    record = store.get_export(export_id)
    if record is None:
        return None
    cover = _art_path(record)
    return cover if cover.is_file() else None


class CoverRequest(BaseModel):
    frame: int = Field(ge=0)
    headline: str = Field(default="", max_length=96)
    mode: Literal["frame", "local_ai"] = "frame"
    checkpoint: str = Field(default="", max_length=400)
    prompt: str = Field(default="", max_length=500)


@router.get("/covers/local-models")
def get_local_models():
    try:
        return {"models": local_cover.models()}
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(
            503,
            "Start ComfyUI on this computer at 127.0.0.1:8188 with an SD 1.5 or SDXL checkpoint.",
        ) from exc


@router.post("/exports/{export_id}/cover-frames")
def find_candidates(export_id: str):
    record = _export(export_id)
    try:
        return media_art.ranked_frames(Path(record.path))
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/exports/{export_id}/frames/{frame}")
def frame_preview(export_id: str, frame: int):
    record = _export(export_id)
    try:
        image = media_art.read_frame(Path(record.path), frame)
        image.thumbnail((360, 360))
        return Response(media_art.jpeg_bytes(image), media_type="image/jpeg")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/exports/{export_id}/cover-info")
def cover_info(export_id: str):
    _export(export_id)
    cover = selected_cover_path(export_id)
    return {"version": cover.stat().st_mtime_ns if cover else None}


@router.get("/exports/{export_id}/cover")
def download_cover(export_id: str):
    cover = selected_cover_path(export_id)
    if not cover:
        raise HTTPException(404, "Generate and save a cover for this export first.")
    return FileResponse(
        cover, media_type="image/jpeg", filename=cover.name, headers={"Cache-Control": "no-store"}
    )


@router.post("/exports/{export_id}/cover-preview")
def prepare_cover(export_id: str, payload: CoverRequest):
    record = _export(export_id)
    try:
        image = media_art.read_frame(Path(record.path), payload.frame)
        if payload.mode == "local_ai":
            if not payload.prompt.strip() or not payload.checkpoint:
                raise HTTPException(422, "Select a checkpoint and describe the cover.")
            if not _generation_slot.acquire(blocking=False):
                raise HTTPException(409, "Another cover is generating. Try again when it finishes.")
            try:
                image = local_cover.generate(image, payload.checkpoint, payload.prompt.strip())
            finally:
                _generation_slot.release()
        data = media_art.jpeg_bytes(media_art.title_card(image, " ".join(payload.headline.split())))
        temp = _art_path(record, preview=True)
        media_art.atomic_write(temp, data)
        return {"revision": hashlib.sha256(data).hexdigest()}
    except (ValueError, KeyError, OSError, httpx.HTTPError) as exc:
        raise HTTPException(422, f"Cover generation failed: {exc}") from exc


@router.get("/exports/{export_id}/cover-preview/{revision}")
def preview_cover(export_id: str, revision: str):
    return Response(_preview_bytes(export_id, revision), media_type="image/jpeg")


def _preview_bytes(export_id: str, revision: str) -> bytes:
    temp = _art_path(_export(export_id), preview=True)
    try:
        data = temp.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(404, "Generate a preview first.") from exc
    if hashlib.sha256(data).hexdigest() != revision:
        raise HTTPException(409, "This preview was replaced. Generate a new preview.")
    return data


@router.put("/exports/{export_id}/cover/{revision}")
def select_cover(export_id: str, revision: str):
    cover = _art_path(_export(export_id))
    media_art.atomic_write(cover, _preview_bytes(export_id, revision))
    return {"version": cover.stat().st_mtime_ns}


@router.delete("/exports/{export_id}/cover", status_code=204)
def remove_cover(export_id: str):
    record = _export(export_id)
    _art_path(record).unlink(missing_ok=True)
