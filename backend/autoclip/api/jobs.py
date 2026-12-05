"""Job lifecycle and the SSE progress stream."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from ..config import ProviderName, Settings, settings_for_job
from ..config import load as load_settings
from ..db import connection, store
from ..db.models import Job, new_id, utcnow
from ..jobs.events import broker
from ..jobs.queue import queue
from ..providers import ProviderError
from ..providers.readiness import ensure_highlight_provider
from .schemas import JobCreateIn, JobOut, JobSettingsIn

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _apply_overrides(settings, overrides: JobSettingsIn):
    """Layer per-job overrides on top of saved settings."""
    merged = settings.model_copy(deep=True)

    if overrides.highlight_mode:
        merged.clips.highlight_mode = overrides.highlight_mode
    if overrides.provider:
        merged.active_provider = overrides.provider
    if overrides.whisper_model:
        merged.whisper.model = overrides.whisper_model
    if overrides.language is not None:
        merged.whisper.language = overrides.language
    if overrides.diarization is not None:
        merged.whisper.diarization = overrides.diarization
    if overrides.min_duration_s is not None:
        merged.clips.min_duration_s = overrides.min_duration_s
    if overrides.max_duration_s is not None:
        merged.clips.max_duration_s = overrides.max_duration_s
    if overrides.max_clips is not None:
        merged.clips.max_clips = overrides.max_clips
    if overrides.caption_style:
        merged.export.caption_style = overrides.caption_style
    if overrides.ratio:
        merged.export.ratio = overrides.ratio

    return merged


async def _require_provider(settings: Settings) -> None:
    if settings.clips.highlight_mode == "visual":
        return
    try:
        await ensure_highlight_provider(settings)
    except ProviderError as exc:
        raise HTTPException(409, str(exc)) from exc


async def _new_job_settings(overrides: JobSettingsIn) -> Settings:
    settings = _apply_overrides(load_settings(), overrides)
    if settings.clips.min_duration_s >= settings.clips.max_duration_s:
        raise HTTPException(400, "Minimum clip length must be below the maximum.")
    await _require_provider(settings)
    return settings


@router.post("/preflight")
async def preflight(payload: JobSettingsIn):
    """Check the chosen provider before asking the desktop to import large files."""
    settings = await _new_job_settings(payload)
    return {"provider": settings.active_provider}


@router.post("", response_model=JobOut, status_code=201)
async def create_job(payload: JobCreateIn) -> JobOut:
    source = await asyncio.to_thread(store.get_source, payload.source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found.")

    overrides = payload.settings
    if overrides.highlight_mode == "visual" and not source.has_video:
        raise HTTPException(
            422, "Visual highlights need a video track. Choose dialogue highlights for audio files."
        )
    if source.has_video and not source.has_audio:
        overrides = overrides.model_copy(
            update={"highlight_mode": "visual", "caption_style": "none"}
        )
    settings = await _new_job_settings(overrides)
    job = Job(
        id=new_id(),
        source_id=source.id,
        provider=settings.active_provider,
        settings=settings.model_dump(mode="json"),
    )
    await asyncio.to_thread(store.create_job, job)
    queue.notify()

    return JobOut.of(job, source)


@router.get("", response_model=list[JobOut])
async def list_jobs(limit: int = 25, archived: bool = False) -> list[JobOut]:
    def visible_jobs():
        with connection() as conn:
            rows = conn.execute(
                (
                    "SELECT j.* FROM jobs j LEFT JOIN archived_jobs a ON j.id=a.job_id\n   "
                    "                WHERE (a.job_id IS NOT NULL)=? ORDER BY j.created_at "
                    "DESC, j.rowid DESC LIMIT "
                    "?"
                ),
                (int(archived), max(0, limit)),
            )
            return [Job.from_row(row) for row in rows]

    jobs = await asyncio.to_thread(visible_jobs)
    out: list[JobOut] = []
    for job in jobs:
        source = await asyncio.to_thread(store.get_source, job.source_id)
        out.append(JobOut.of(job, source))
    return out


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: str) -> JobOut:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    source = await asyncio.to_thread(store.get_source, job.source_id)
    return JobOut.of(job, source)


class RenameJob(BaseModel):
    title: str = Field(min_length=1, max_length=250)


@router.patch("/{job_id}/title", response_model=JobOut)
async def rename_job(job_id: str, payload: RenameJob):
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Project not found")
    title = payload.title.strip()
    if not title:
        raise HTTPException(400, "Title cannot be empty")
    with connection() as conn:
        conn.execute("UPDATE sources SET title=? WHERE id=?", (title, job.source_id))
    return JobOut.of(job, store.get_source(job.source_id))


@router.delete("/{job_id}", status_code=204)
async def archive_job(job_id: str):
    with connection() as conn:
        row = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Project not found")
        if row[0] in ("queued", "running"):
            raise HTTPException(409, "Cancel processing before removing this project")
        conn.execute("INSERT OR IGNORE INTO archived_jobs VALUES (?)", (job_id,))


@router.post("/{job_id}/restore", status_code=204)
async def restore_job(job_id: str):
    with connection() as conn:
        conn.execute("DELETE FROM archived_jobs WHERE job_id=?", (job_id,))


@router.get("/{job_id}/events")
async def job_events(job_id: str, request: Request) -> EventSourceResponse:
    """Stream progress for a job as Server-Sent Events."""
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    async def stream():
        # Send the current state immediately: a client connecting mid-job (or
        # reconnecting) must not wait for the next progress tick to render.
        current = await asyncio.to_thread(store.get_job, job_id)
        if current is not None:
            source = await asyncio.to_thread(store.get_source, current.source_id)
            yield {
                "event": "snapshot",
                "data": JobOut.of(current, source).model_dump_json(),
            }
            if current.status in ("done", "failed", "cancelled"):
                return

        async for event in broker.subscribe(job_id):
            if await request.is_disconnected():
                break
            yield {"event": event.type, "data": event.to_sse().split("data: ", 1)[-1].strip()}

    return EventSourceResponse(stream())


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: str) -> JobOut:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    if not queue.cancel(job_id):
        raise HTTPException(
            status_code=409, detail=f"Job is already {job.status}; nothing to cancel."
        )

    updated = await asyncio.to_thread(store.get_job, job_id)
    return JobOut.of(updated or job)


class RetryJob(BaseModel):
    highlight_mode: Literal["speech", "visual"] | None = None
    provider: ProviderName | None = None


@router.post("/{job_id}/retry", response_model=JobOut)
async def retry_job(job_id: str, payload: RetryJob | None = None) -> JobOut:
    """Requeue a failed or cancelled job.

    Completed stages left their artifacts in ``work/{job_id}/``, so the retry
    resumes at the stage that failed rather than starting over.
    """
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status not in ("failed", "cancelled"):
        raise HTTPException(
            status_code=409,
            detail=f"Only failed or cancelled jobs can be retried (this one is {job.status}).",
        )

    current = load_settings()
    settings = settings_for_job(job.settings, current)
    selected = (payload.provider if payload else None) or job.provider or settings.active_provider
    settings.active_provider = selected
    # Pick up corrected endpoint/model settings while retaining the original edit,
    # transcription and export options. Credentials are read separately at runtime.
    settings.providers[selected] = current.provider(selected)
    if not await asyncio.to_thread(store.list_clips, job_id):
        if payload and payload.highlight_mode:
            if payload.highlight_mode == "visual":
                source = await asyncio.to_thread(store.get_source, job.source_id)
                if not source or not source.has_video:
                    raise HTTPException(422, "Visual highlights need a video track.")
                # A retry can recover an old failed transcription without loading Whisper.
                settings.export.caption_style = "none"
            settings.clips.highlight_mode = payload.highlight_mode
        await _require_provider(settings)
    with connection() as conn:
        changed = conn.execute(
            """UPDATE jobs SET status='queued', error=NULL, finished_at=NULL,
               provider=?, settings_json=?, updated_at=?
               WHERE id=? AND status IN ('failed','cancelled')
               AND NOT EXISTS (SELECT 1 FROM archived_jobs WHERE job_id=jobs.id)""",
            (selected, settings.model_dump_json(), utcnow(), job_id),
        ).rowcount
    if not changed:
        raise HTTPException(
            409, "Restore deleted projects before retrying, or refresh to see the current status."
        )
    queue.notify_retry(job_id)

    updated = await asyncio.to_thread(store.get_job, job_id)
    return JobOut.of(updated or job)


@router.get("/{job_id}/clips")
async def job_clips(job_id: str):
    from .clips import list_clips_for_job

    return await list_clips_for_job(job_id)
