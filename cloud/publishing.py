"""Owner-validated YouTube publishing queue and conservative resumable uploader.

Uploads are always PRIVATE by default. After a possible submission failure,
the job is put in manual review rather than automatically posting a duplicate.
"""
import logging
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import gateway, integrations, store, pricing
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
            "select e.id,e.storage_path,p.title from public.autoclip_exports e "
            "join public.autoclip_projects p on p.id=e.project_id and p.user_id=e.user_id "
            "where e.id=%s and e.user_id=%s", (req.export_id, uid),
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
        inserted = db.execute(
            "insert into public.autoclip_upload_queue"
            "(user_id,export_id,platform,status,scheduled_at,caption,privacy)"
            " values(%s,%s,'youtube','scheduled',%s,%s,%s)"
            " returning id",
            (uid, req.export_id, when, req.description, req.privacy),
        ).fetchone()
    return {"id": inserted["id"], "status": "scheduled"}


def claim():
    with store.connection() as db:
        job = db.execute(
            "select q.*,e.storage_path,p.title from public.autoclip_upload_queue q "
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
            "set status='publishing',last_error=null where id=%s",
            (job["id"],),
        )
    return job


def youtube_upload(job):
    uid = job["user_id"]
    source = job["storage_path"]
    if not source or not source.startswith(str(uid) + "/"):
        raise HTTPException(403, "Invalid output location.")
    if not source.lower().endswith((".mp4", ".mov", ".webm")):
        raise HTTPException(422, "Only MP4, MOV and WebM video exports can be published.")
    mime = ("video/mp4" if source.lower().endswith(".mp4") else
            "video/quicktime" if source.lower().endswith(".mov") else "video/webm")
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
                "snippet": {"title": job["title"][:100], "description": (job["caption"] or "")[:4900]},
                "status": {"privacyStatus": job.get("privacy") or "private", "selfDeclaredMadeForKids": False},
            },
        )
        if not initiation.is_success:
            raise HTTPException(502, "YouTube did not accept the upload request.")
        upload_url = initiation.headers.get("Location", "")
        from urllib.parse import urlparse
        parsed = urlparse(upload_url)
        if parsed.scheme != "https" or parsed.hostname not in (
            "www.googleapis.com", "upload.googleapis.com", "upload.youtube.com"):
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
    answer = http.put(url, content=payload, headers={
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(payload)),
        "Content-Range": f"bytes {start}-{end}/{total}",
    })
    if end + 1 < total:
        if answer.status_code != 308:
            raise RuntimeError("YouTube did not confirm a partial upload.")
        received = answer.headers.get("Range", "")
        if received and received != f"bytes=0-{end}":
            raise RuntimeError("YouTube resumable offset disagreed with the uploaded bytes.")
    elif not answer.is_success:
        raise RuntimeError("YouTube rejected the final video chunk.")
    return answer


def run_once():
    job = claim()
    if not job:
        return False
    job_id = job["id"]
    try:
        url = youtube_upload(job)
        with store.connection() as db:
            db.execute(
                "update public.autoclip_upload_queue set status='published',"
                "published_url=%s,published_at=now(),last_error=null where id=%s",
                (url, job_id),
            )
        log.info("YouTube upload finished for queue item %s", job_id)
    except Exception as exc:
        # A rejected preflight is safe to label failed; any network interruption
        # after an upload attempt is ambiguous and must not trigger retry.
        log.exception("Upload requires manual verification for queue item %s", job_id)
        with store.connection() as db:
            db.execute(
                "update public.autoclip_upload_queue set status='review',"
                "last_error=%s where id=%s",
                ("Check YouTube Studio before retrying. Upload status could not be verified.", job_id),
            )
    return True
