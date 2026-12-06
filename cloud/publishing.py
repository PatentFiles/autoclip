"""Owner-validated YouTube publishing queue and conservative resumable uploader.

Uploads are always PRIVATE by default. After a possible submission failure,
the job is put in manual review rather than automatically posting a duplicate.
"""

import logging
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import gateway, integrations, pricing, store
from .core import live_tier

log = logging.getLogger("autoclip.publisher")
CHUNK_SIZE = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 1024 * 1024 * 1024
# Publishing caps scale with the subscription, independent of included GPU credits.
CAPS = {p["id"]: max(1, p["parallel"] * 5) for p in pricing.plans()}


class PublishRequest(BaseModel):
    export_id: UUID
    description: str = Field(default="", max_length=4900)
    scheduled_at: datetime | None = None
    privacy: str = Field(default="private", pattern=r"^(private|unlisted)$")


def schedule(uid: UUID, req: PublishRequest):
    when = req.scheduled_at or datetime.now(UTC)
    if when.tzinfo is None:
        raise HTTPException(422, "Schedule time must include a timezone.")
    if when > datetime.now(UTC) + timedelta(days=90):
        raise HTTPException(422, "Scheduling is limited to the next 90 days.")
    if not integrations.ready("youtube"):
        raise HTTPException(503, "YouTube OAuth is not configured.")
    with store.connection() as db:
        own = store.account(db, uid, True)
        tier = live_tier(own, datetime.now(UTC))
        maximum = CAPS.get(tier, 1)
        used = db.execute(
            "select count(*) as count from public.autoclip_upload_queue "
            "where user_id=%s and platform='youtube' and created_at>now()-interval '24 hours'",
            (uid,),
        ).fetchone()["count"]
        if used >= maximum:
            raise HTTPException(429, "Daily publishing queue limit reached for your plan.")
        file = db.execute(
            "select e.id,e.project_id,e.storage_path,p.title from public.autoclip_exports e "
            "join public.autoclip_projects p on p.id=e.project_id and p.user_id=e.user_id "
            "where e.id=%s and e.user_id=%s",
            (req.export_id, uid),
        ).fetchone()
        if not file or not file["storage_path"]:
            raise HTTPException(404, "Export is not ready for publishing.")
        if not file["storage_path"].startswith(str(uid) + "/"):
            raise HTTPException(403, "Export does not belong to this account.")
        authorized = db.execute(
            "select 1 from autoclip_private.oauth_tokens where user_id=%s and provider='youtube'",
            (uid,),
        ).fetchone()
        if not authorized:
            raise HTTPException(409, "Connect your YouTube channel under Social accounts first.")
        # Snapshot the project's selected cover at scheduling time. A video
        # can publish successfully even when no custom thumbnail exists.
        cover = db.execute(
            "select storage_path from public.autoclip_project_thumbnails "
            "where project_id=%s and user_id=%s",
            (file["project_id"], uid),
        ).fetchone()
        cover_path = cover["storage_path"] if cover else None
        if cover_path and not cover_path.startswith(str(uid) + "/"):
            raise HTTPException(403, "Thumbnail belongs to another account.")
        inserted = db.execute(
            "insert into public.autoclip_upload_queue"
            "(user_id,export_id,platform,status,scheduled_at,caption,privacy,"
            "thumbnail_path,thumbnail_status)"
            " values(%s,%s,'youtube','scheduled',%s,%s,%s,%s,%s)"
            " returning id",
            (
                uid,
                req.export_id,
                when,
                req.description,
                req.privacy,
                cover_path,
                "pending" if cover_path else "not_requested",
            ),
        ).fetchone()
    return {"id": inserted["id"], "status": "scheduled"}


def claim():
    with store.connection() as db:
        job = db.execute(
            "select q.*,e.storage_path,"
            "coalesce(nullif(e.metadata->>'title',''),p.title) as title "
            "from public.autoclip_upload_queue q "
            "join public.autoclip_exports e on e.id=q.export_id and e.user_id=q.user_id "
            "join public.autoclip_projects p on p.id=e.project_id and p.user_id=q.user_id "
            "where q.status='scheduled' and q.platform='youtube' and "
            "(q.scheduled_at is null or q.scheduled_at<=now()) "
            "order by q.scheduled_at asc nulls first "
            "limit 1 for update of q skip locked",
        ).fetchone()
        if not job:
            return None
        db.execute(
            "update public.autoclip_upload_queue "
            "set status='publishing',claimed_at=now(),last_error=null where id=%s",
            (job["id"],),
        )
    return job


def reconcile_stale(limit: int = 20) -> int:
    """Place interrupted uploads in manual review, never requeue them.

    A killed publisher might have uploaded the video before it lost its API
    response. Automatically retrying could post identical content twice.
    """
    if not 1 <= limit <= 100:
        raise ValueError("Unsupported publisher recovery batch size.")
    with store.connection() as db:
        rows = db.execute(
            "select id from public.autoclip_upload_queue "
            "where status='publishing' and claimed_at<now()-interval '4 hours' "
            "order by claimed_at limit %s for update skip locked",
            (limit,),
        ).fetchall()
        for row in rows:
            db.execute(
                "update public.autoclip_upload_queue set status='review',last_error=%s where id=%s",
                (
                    "This upload was interrupted. Check YouTube Studio for an already "
                    "published video before retrying manually.",
                    row["id"],
                ),
            )
    return len(rows)


def youtube_upload(job):
    uid = job["user_id"]
    source = job["storage_path"]
    if not source or not source.startswith(str(uid) + "/"):
        raise HTTPException(403, "Invalid output location.")
    if not source.lower().endswith((".mp4", ".mov", ".webm")):
        raise HTTPException(422, "Only MP4, MOV and WebM video exports can be published.")
    mime = (
        "video/mp4"
        if source.lower().endswith(".mp4")
        else "video/quicktime"
        if source.lower().endswith(".mov")
        else "video/webm"
    )
    with store.connection() as db:
        obj = db.execute(
            "select metadata from storage.objects where bucket_id='autoclip-media' and name=%s",
            (source,),
        ).fetchone()
        if not obj:
            raise HTTPException(404, "Export file is missing.")
        size = int((obj["metadata"] or {}).get("size") or 0)
        if not 1 <= size <= MAX_VIDEO_BYTES:
            raise HTTPException(422, "Video file exceeds the supported size or has no known size.")
        token = integrations.load_token(db, uid, "youtube")
    download_url, _ = gateway.signed(source, ttl=3600)
    with httpx.Client(timeout=httpx.Timeout(35, read=120), follow_redirects=False) as http:
        initiation = http.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "X-Upload-Content-Type": mime,
                "X-Upload-Content-Length": str(size),
            },
            json={
                "snippet": {
                    "title": job["title"][:100],
                    "description": (job["caption"] or "")[:4900],
                },
                "status": {
                    "privacyStatus": job.get("privacy") or "private",
                    "selfDeclaredMadeForKids": False,
                },
            },
        )
        if not initiation.is_success:
            raise HTTPException(502, "YouTube did not accept the upload request.")
        upload_url = initiation.headers.get("Location", "")
        from urllib.parse import urlparse

        parsed = urlparse(upload_url)
        if parsed.scheme != "https" or parsed.hostname not in (
            "www.googleapis.com",
            "upload.googleapis.com",
            "upload.youtube.com",
        ):
            raise HTTPException(502, "YouTube returned an unexpected upload destination.")
        # Start of a potentially accepted upload. Never automatically retry after here.
        result = None
        with http.stream("GET", download_url) as source_stream:
            source_stream.raise_for_status()
            offset = 0
            pending = bytearray()
            for piece in source_stream.iter_bytes(chunk_size=1024 * 1024):
                pending.extend(piece)
                while len(pending) >= CHUNK_SIZE:
                    payload = bytes(pending[:CHUNK_SIZE])
                    del pending[:CHUNK_SIZE]
                    result = upload_chunk(http, upload_url, payload, offset, size)
                    offset += len(payload)
            if pending:
                payload = bytes(pending)
                result = upload_chunk(http, upload_url, payload, offset, size)
                offset += len(payload)
            if offset != size:
                raise RuntimeError("Source size differs from its stored metadata.")
        if not result or result.status_code not in (200, 201):
            raise RuntimeError("YouTube did not confirm the completed upload.")
        response = result.json()
        video_id = response.get("id", "")
        if not isinstance(video_id, str) or len(video_id) != 11:
            raise RuntimeError("YouTube returned an unexpected video ID.")
        return "https://www.youtube.com/watch?v=" + video_id


def upload_chunk(http, url, payload, start, total):
    end = start + len(payload) - 1
    answer = http.put(
        url,
        content=payload,
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(payload)),
            "Content-Range": f"bytes {start}-{end}/{total}",
        },
    )
    if end + 1 < total:
        if answer.status_code != 308:
            raise RuntimeError("YouTube did not confirm a partial upload.")
        received = answer.headers.get("Range", "")
        if received and received != f"bytes=0-{end}":
            raise RuntimeError("YouTube resumable offset disagreed with the uploaded bytes.")
    elif not answer.is_success:
        raise RuntimeError("YouTube rejected the final video chunk.")
    return answer


def set_youtube_thumbnail(uid, path, video_url):
    """Attach a private project cover AFTER YouTube has confirmed the video ID.

    A thumbnail error must NEVER cause us to reupload or duplicate the video.
    WebP is converted to JPEG since the YouTube upload API accepts JPEG/PNG.
    """
    video_id = video_url.rsplit("=", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("YouTube video ID not verified.")
    if not path or not path.startswith(str(uid) + "/"):
        raise ValueError("Thumbnail path not owned by the publisher.")
    ext = PurePosixPath(path).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        raise ValueError("Unsupported custom thumbnail format.")
    with store.connection() as db:
        obj = db.execute(
            "select metadata from storage.objects where bucket_id='autoclip-media' and name=%s",
            (path,),
        ).fetchone()
        size = int(((obj or {}).get("metadata") or {}).get("size") or 0)
        if not 4 <= size <= 2 * 1024 * 1024:
            raise ValueError("The saved thumbnail is missing or exceeds 2 MB.")
        token = integrations.load_token(db, uid, "youtube")
    url, _token = gateway.signed(path, ttl=600)
    with httpx.Client(timeout=httpx.Timeout(30, read=60), follow_redirects=False) as http:
        image_response = http.get(url)
        image_response.raise_for_status()
        blob = image_response.content
        if len(blob) != size:
            raise ValueError("The thumbnail changed since it was saved.")
        if ext == ".webp":
            converted = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "image2pipe",
                    "-i",
                    "pipe:0",
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "pipe:1",
                ],
                input=blob,
                capture_output=True,
                timeout=30,
                check=True,
            )
            blob, mime = converted.stdout, "image/jpeg"
        else:
            mime = "image/png" if ext == ".png" else "image/jpeg"
        if not 4 <= len(blob) <= 2 * 1024 * 1024:
            raise ValueError("Thumbnail conversion exceeds the upload size limit.")
        answer = http.post(
            "https://youtube.googleapis.com/upload/youtube/v3/thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            headers={"Authorization": "Bearer " + token, "Content-Type": mime},
            content=blob,
        )
        if not answer.is_success:
            raise RuntimeError("YouTube did not accept the custom thumbnail.")


def run_once():
    job = claim()
    if not job:
        return False
    job_id = job["id"]
    try:
        url = youtube_upload(job)
        thumbnail_status = "not_requested"
        thumbnail_error = None
        if job.get("thumbnail_path"):
            thumbnail_status = "pending"
            try:
                set_youtube_thumbnail(job["user_id"], job["thumbnail_path"], url)
                thumbnail_status = "applied"
            except Exception as exc:
                # Video already exists! Preserve its published status and URL,
                # surface a manual thumbnail fix instead of retrying the video.
                log.warning(
                    "Custom thumbnail not applied to video %s (%s)", job_id, type(exc).__name__
                )
                thumbnail_status = "failed"
                thumbnail_error = (
                    "Video published successfully, but YouTube did not apply "
                    "the custom thumbnail. Set it manually in YouTube Studio."
                )
        with store.connection() as db:
            db.execute(
                "update public.autoclip_upload_queue set status='published',"
                "published_url=%s,published_at=now(),last_error=%s,"
                "thumbnail_status=%s where id=%s",
                (url, thumbnail_error, thumbnail_status, job_id),
            )
        log.info("YouTube upload finished for queue item %s", job_id)
    except Exception as exc:
        # A rejected preflight is safe to label failed; any network interruption
        # after an upload attempt is ambiguous and must not trigger retry.
        log.warning(
            "Upload requires manual verification for queue item %s (%s)", job_id, type(exc).__name__
        )
        with store.connection() as db:
            db.execute(
                "update public.autoclip_upload_queue set status='review',last_error=%s where id=%s",
                (
                    "Check YouTube Studio before retrying. Upload status could not be verified.",
                    job_id,
                ),
            )
    return True
