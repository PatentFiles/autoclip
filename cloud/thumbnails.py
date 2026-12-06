"""Optional per-project cover art: uploads, final-video frames and AI images.

Thumbnails are NOT projects. The original image and generated artwork remain
private; the canonical JPEG cover is a server-owned object associated with the
containing project and optionally published on supported destinations.
"""

import math
import subprocess
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import gateway, store
from .core import Order, quote

MAX_IMAGE = 2 << 20  # YouTube custom thumbnail maximum is 2 MB.
COVER_SIZE = (1280, 720)
ALLOWED = {".png", ".jpg", ".jpeg", ".webp"}


class UploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=260)


class FrameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    second: float = Field(ge=0, le=7200, allow_inf_nan=False)


class GeneratorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    prompt: str = Field(min_length=12, max_length=1800)
    max_credits: int = Field(ge=1)


def path_ok(path, uid):
    parts = path.split("/")
    if len(parts) != 3 or parts[0] != str(uid) or parts[1] != "uploads":
        return False
    f = PurePosixPath(parts[-1])
    try:
        return f.suffix.lower() in ALLOWED and str(UUID(f.stem)) == f.stem
    except ValueError:
        return False


def project(db, uid, pid):
    item = db.execute(
        "select id,title,kind from public.autoclip_projects where id=%s and user_id=%s",
        (pid, uid),
    ).fetchone()
    if not item:
        raise HTTPException(404, "Project not found.")
    return item


def trusted_url(path, ttl=600):
    signed, _ = gateway.signed(path, ttl=ttl)
    parsed = urlsplit(signed)
    base = urlsplit(gateway.origin())
    if (
        parsed.scheme != "https"
        or parsed.hostname != base.hostname
        or parsed.port not in (None, 443)
        or not parsed.path.startswith("/storage/v1/object/sign/autoclip-media/")
    ):
        raise RuntimeError("Unexpected private storage URL.")
    return signed


def ffmpeg_jpeg(*, image: bytes | None = None, video_url: str | None = None, second=0):
    """Normalize to a predictable 1280x720 JPEG in <=45 seconds.

    FFmpeg never receives a user-supplied arbitrary URL. All remote inputs
    originate from gateway.signed() and are restricted to our own storage.
    """
    if (image is None) == (video_url is None):
        raise ValueError("Select one input source.")
    flags = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    if image is not None:
        args = [*flags, "-i", "pipe:0"]
    else:
        args = [*flags, "-rw_timeout", "20000000", "-ss", str(second), "-i", video_url]
    args += [
        "-frames:v",
        "1",
        "-vf",
        f"scale={COVER_SIZE[0]}:{COVER_SIZE[1]}:force_original_aspect_ratio=increase,"
        f"crop={COVER_SIZE[0]}:{COVER_SIZE[1]},setsar=1",
        "-q:v",
        "4",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(args, input=image, capture_output=True, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(422, "The image/frame could not be processed.") from exc
    if proc.returncode or not proc.stdout.startswith(b"\xff\xd8\xff"):
        raise HTTPException(422, "Choose a usable image or video frame.")
    if len(proc.stdout) > MAX_IMAGE:
        raise HTTPException(422, "This cover exceeds 2 MB after conversion.")
    return proc.stdout


def put_cover(db, uid, pid, raw, origin):
    if not 0 < len(raw) <= MAX_IMAGE or raw[:3] != b"\xff\xd8\xff":
        raise HTTPException(422, "Invalid optimized thumbnail file.")
    path = f"{uid}/covers/{uuid4()}.jpg"
    gateway.store_image(path, raw, content_type="image/jpeg")
    db.execute(
        "insert into public.autoclip_project_thumbnails"
        "(project_id,user_id,storage_path,mime_type,size_bytes,origin) "
        "values(%s,%s,%s,'image/jpeg',%s,%s) "
        "on conflict(project_id) do update set "
        "storage_path=excluded.storage_path,mime_type=excluded.mime_type,"
        "size_bytes=excluded.size_bytes,origin=excluded.origin,updated_at=now()",
        (pid, uid, path, len(raw), origin),
    )
    return {"path": path, "size_bytes": len(raw), "mime_type": "image/jpeg", "origin": origin}


def retrieve_small_image(path):
    url = trusted_url(path)
    with httpx.Client(follow_redirects=False, timeout=25) as client:
        try:
            resp = client.get(url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(502, "The private image could not be loaded.") from exc
        if len(resp.content) > MAX_IMAGE:
            raise HTTPException(422, "The source image exceeds 2 MB.")
        return resp.content


def attachment(db, uid, pid, job_id):
    task = db.execute(
        "select j.status,j.result from public.autoclip_thumbnail_jobs t "
        "join public.autoclip_jobs j on j.id=t.job_id and j.user_id=t.user_id "
        "where t.project_id=%s and t.user_id=%s and t.job_id=%s",
        (pid, uid, job_id),
    ).fetchone()
    if not task or task["status"] != "completed" or not task["result"]:
        raise HTTPException(409, "The image has not finished generating.")
    if not str(task["result"].get("path", "")).startswith(f"{uid}/outputs/"):
        raise ValueError("The generated output is outside this account.")
    original = retrieve_small_image(task["result"]["path"])
    raw = ffmpeg_jpeg(image=original)
    return put_cover(db, uid, pid, raw, "generated")


def poll_pending(limit=4):
    """Optional scheduled reconciliation for completed image jobs."""
    completed = 0
    with store.connection() as db:
        pending = db.execute(
            "select t.project_id,t.user_id,t.job_id from public.autoclip_thumbnail_jobs t "
            "join public.autoclip_jobs j on j.id=t.job_id "
            "left join public.autoclip_project_thumbnails m on m.project_id=t.project_id "
            "where j.status='completed' and (m.project_id is null or m.updated_at<t.created_at) "
            "order by t.created_at limit %s",
            (limit,),
        ).fetchall()
    for item in pending:
        try:
            with store.connection() as db:
                attachment(db, item["user_id"], item["project_id"], item["job_id"])
                completed += 1
        except Exception as exc:
            # This fails closed: the paid image is still in private storage,
            # and users can manually request a server-side attachment later.
            import logging

            logging.getLogger("autoclip.thumbnails").warning(
                "Failed to attach generated cover (%s)", type(exc).__name__
            )
    return completed


def build_router(user_dependency, capable):
    router = APIRouter(prefix="/v1/studio")
    uid_dep = Depends(user_dependency)

    @router.post("/projects/{project_id}/thumbnail/upload")
    def from_upload(project_id: UUID, body: UploadBody, uid: UUID = uid_dep):
        if not path_ok(body.path, uid):
            raise HTTPException(422, "Only images uploaded to this account can be used.")
        with store.connection() as db:
            project(db, uid, project_id)
            obj = db.execute(
                "select metadata from storage.objects where bucket_id='autoclip-media' and name=%s",
                (body.path,),
            ).fetchone()
            size = (obj or {}).get("metadata", {}).get("size")
            if not str(size).isdigit() or not 0 < int(size) <= MAX_IMAGE:
                raise HTTPException(422, "Upload a JPG, PNG or WebP image smaller than 2 MB.")
            raw = ffmpeg_jpeg(image=retrieve_small_image(body.path))
            return put_cover(db, uid, project_id, raw, "uploaded")

    @router.post("/projects/{project_id}/thumbnail/frame")
    def from_frame(project_id: UUID, body: FrameBody, uid: UUID = uid_dep):
        with store.connection() as db:
            project(db, uid, project_id)
            source = db.execute(
                "select storage_path,metadata from public.autoclip_exports "
                "where project_id=%s and user_id=%s and storage_path is not null "
                "order by created_at desc limit 1",
                (project_id, uid),
            ).fetchone()
            if not source or not source["storage_path"].lower().endswith((".mp4", ".mov", ".webm")):
                raise HTTPException(409, "Render a finished video before selecting a frame.")
            duration = float((source["metadata"] or {}).get("duration") or 0)
            if not math.isfinite(duration) or (duration and body.second >= duration):
                raise HTTPException(422, "Frame time is outside the video.")
            raw = ffmpeg_jpeg(
                video_url=trusted_url(source["storage_path"]),
                second=body.second,
            )
            return put_cover(db, uid, project_id, raw, "frame")

    @router.post("/projects/{project_id}/thumbnail/quote")
    def quote_generation(project_id: UUID, body: GeneratorBody, uid: UUID = uid_dep):
        if not capable("openai-thumbnail", "company"):
            raise HTTPException(503, "AI thumbnail generation is not configured.")
        with store.connection() as db:
            project(db, uid, project_id)
            store.require_plan(store.account(db, uid))
        task = Order(
            request_id=body.request_id,
            capability="openai-thumbnail",
            funding="company",
            prompt=body.prompt,
            seconds=1,
            aspect="16:9",
        )
        return {"credits": quote(task)}

    @router.post("/projects/{project_id}/thumbnail/generate", status_code=202)
    def generate(project_id: UUID, body: GeneratorBody, uid: UUID = uid_dep):
        if not capable("openai-thumbnail", "company"):
            raise HTTPException(503, "AI thumbnail generation is not configured.")
        with store.connection() as db:
            project(db, uid, project_id)
            task = Order(
                request_id=body.request_id,
                capability="openai-thumbnail",
                funding="company",
                prompt=body.prompt,
                seconds=1,
                aspect="16:9",
                max_credits=body.max_credits,
            )
            job = store.reserve(db, uid, task, True)
            linked = db.execute(
                "select project_id from public.autoclip_thumbnail_jobs "
                "where job_id=%s and user_id=%s",
                (job["id"], uid),
            ).fetchone()
            if linked and linked["project_id"] != project_id:
                raise HTTPException(409, "This request ID belongs to another project.")
            if not linked:
                db.execute(
                    "insert into public.autoclip_thumbnail_jobs(job_id,project_id,user_id) "
                    "values(%s,%s,%s) on conflict(job_id) do nothing",
                    (job["id"], project_id, uid),
                )
            return {"job_id": job["id"], "status": job["status"]}

    @router.post("/projects/{project_id}/thumbnail/attach/{job_id}")
    def attach_job(project_id: UUID, job_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            project(db, uid, project_id)
            return attachment(db, uid, project_id, job_id)

    @router.delete("/projects/{project_id}/thumbnail")
    def remove(project_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            project(db, uid, project_id)
            db.execute(
                "delete from public.autoclip_project_thumbnails where project_id=%s and user_id=%s",
                (project_id, uid),
            )
        return {"removed": True}

    return router
