"""Cloud Studio: validated recordings, private media previews and podcast job quotes.

This uses the same secure billing + RunPod dispatch system as regular jobs.
User-provided media metadata is never trusted for billing: FFprobe reads a
signed, owner-checked private object on the CPU backend before registration.
"""

import json
import math
import re
import subprocess
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import compute, gateway, production, store
from .core import Order, live_tier, quote

MEDIA_EXT = {
    ".mp4",
    ".mov",
    ".m4v",
    ".mkv",
    ".webm",
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".aiff",
}
MAX_TRACKS = 64
MAX_DURATION = 7200  # Initial cloud backend: up to 2h per episode. Adjustable after load tests.
MAX_BYTES = 1 << 30  # Existing private bucket object limit, per recording.
PRO = {"pro", "business", "enterprise_launch", "enterprise_agency", "enterprise_network"}


def authorized_project(db, uid, pid, kind=None):
    row = db.execute(
        "select * from public.autoclip_projects where id=%s and user_id=%s",
        (pid, uid),
    ).fetchone()
    if not row or kind and row["kind"] != kind:
        raise HTTPException(404, "Project not found.")
    return row


def path_ok(path, uid):
    parts = path.split("/")
    if len(parts) != 3 or parts[0] != str(uid) or parts[1] != "uploads":
        return False
    file = PurePosixPath(parts[-1])
    try:
        return file.suffix.lower() in MEDIA_EXT and str(UUID(file.stem)) == file.stem
    except (ValueError, AttributeError):
        return False


def probe(path):
    """CPU probe of a signed STORAGE url from *our* private bucket only."""
    try:
        signed, _token = gateway.signed(path, ttl=600)
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-rw_timeout",
                "25000000",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                signed,
            ],
            capture_output=True,
            timeout=35,
            check=True,
        )
        result = json.loads(completed.stdout)
        duration = float(result.get("format", {}).get("duration", 0))
        streams = result.get("streams", [])
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        video = next(
            (
                s
                for s in streams
                if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic")
            ),
            None,
        )
        if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION:
            raise ValueError("Outside the supported podcast duration (2 hours).")
        if len(streams) > 40 or not (audio or video):
            raise ValueError("Recording has no usable audio or video.")
        width = int(video.get("width", 0)) if video else 0
        height = int(video.get("height", 0)) if video else 0
        if width > 8192 or height > 8192:
            raise ValueError("Recording resolution exceeds supported dimensions.")
        return {
            "duration_seconds": round(duration, 3),
            "media_type": "video" if video else "audio",
            "width": width,
            "height": height,
            "audio_stream": 0,
            "audio_count": len(audio),
        }
    except (ValueError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        # Never return ffprobe error output: it can contain the signed source URL.
        raise HTTPException(
            422, "The recording could not be validated. Use a supported media file up to two hours."
        ) from exc


class RegisterRecording(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=260)
    name: str = Field(min_length=1, max_length=250)
    slot_id: UUID | None = None


class RenderRequest(compute.Selection):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    max_credits: int = Field(ge=0)
    use_pro_timeline: bool = False


def studio_inputs(db, uid, project_id, require_episode=True):
    project = authorized_project(db, uid, project_id, "podcast")
    episode = db.execute(
        "select * from public.autoclip_podcast_episodes where project_id=%s and user_id=%s "
        "order by created_at desc limit 1",
        (project_id, uid),
    ).fetchone()
    if require_episode and not episode:
        raise HTTPException(409, "Create the episode after uploading your recordings.")
    recordings = db.execute(
        "select * from public.autoclip_project_recordings where project_id=%s and user_id=%s "
        "and source_status='uploaded' order by created_at",
        (project_id, uid),
    ).fetchall()
    if require_episode and not recordings:
        raise HTTPException(409, "Upload at least one recording first.")
    settings = episode["settings"] if episode else project["settings"]
    return project, episode, recordings, (settings or {})


def validate_studio(db, uid, project_id, use_timeline=False):
    project, episode, recordings, settings = studio_inputs(db, uid, project_id)
    # New studios use named slots; old episodes without slots remain supported.
    # Slot IDs identify human-friendly camera/mic labels; recording UUIDs are
    # the actual verified storage inputs used by the GPU worker.
    inputs = db.execute(
        "select s.*,r.media_type,r.duration_seconds from public.autoclip_podcast_inputs s "
        "left join public.autoclip_project_recordings r "
        "on r.id=s.recording_id and r.user_id=s.user_id "
        "where s.project_id=%s and s.user_id=%s order by s.position,s.created_at",
        (project_id, uid),
    ).fetchall()
    if inputs:
        named = []
        camera_slots = {str(s["id"]): s for s in inputs if s["kind"] == "camera"}
        recordings_by_id = {str(r["id"]): r for r in recordings}
        for slot in inputs:
            if not slot["recording_id"]:
                continue
            recording = recordings_by_id.get(str(slot["recording_id"]))
            if not recording:
                raise HTTPException(409, "A selected input is missing its recording.")
            record = dict(recording)
            record["name"] = slot["label"]
            record["role"] = slot["mix_role"]
            record["linked_camera_id"] = None
            if record["role"] == "linked":
                if slot["kind"] == "camera":
                    record["linked_camera_id"] = record["id"]
                else:
                    camera = camera_slots.get(str(slot["target_camera_id"]))
                    if not camera or not camera["recording_id"]:
                        raise HTTPException(422, "Assign the microphone to an uploaded camera.")
                    record["linked_camera_id"] = camera["recording_id"]
            if record["role"] != "off" and not record.get("audio_count"):
                raise HTTPException(422, "The selected microphone source has no audio.")
            named.append(record)
        recordings = named
    by_id = {str(r["id"]): r for r in recordings}
    main_id = str(settings.get("main") or "")
    main = by_id.get(main_id)
    if not main:
        raise HTTPException(422, "Choose your primary video or audio recording.")
    video_ids = {str(r["id"]) for r in recordings if r["media_type"] == "video"}
    if video_ids and main_id not in video_ids:
        raise HTTPException(422, "Choose a video as the primary recording.")
    active = []
    for row in recordings:
        role = row["role"]
        if role == "off":
            continue
        if row["media_type"] == "audio" or role in ("shared", "linked", "voice"):
            # Actual audio stream count is verified during worker preflight.
            if role == "linked" and str(row["linked_camera_id"]) not in video_ids:
                raise HTTPException(422, "Assign each speaker microphone to an uploaded camera.")
            active.append(row)
    if not active:
        raise HTTPException(422, "Enable at least one microphone or mixed recording.")
    shared = [row for row in active if row["role"] == "shared"]
    if shared and len(active) > 1:
        raise HTTPException(422, "Use one shared mix OR individually linked microphones, not both.")
    production_mix = None
    if settings.get("production"):
        production_mix = production.resolve(
            db, uid, production.Mix.model_validate(settings["production"])
        )
    caption_mode = bool(settings.get("captions_enabled", False))
    silence = bool(settings.get("remove_silence", True))
    min_silence = float(settings.get("min_silence", 0.85))
    padding = float(settings.get("padding", 0.14))
    threshold = float(settings.get("threshold_db", -40))
    switch = float(settings.get("min_speaker_seconds", 2.2))
    if not (
        0.1 <= min_silence <= 15
        and 0 <= padding <= 2
        and -80 <= threshold <= -10
        and 1.0 <= switch <= 10
    ):
        raise HTTPException(422, "Invalid speech cleanup or camera-switch settings.")
    document = None
    if use_timeline:
        tier = live_tier(store.account(db, uid), datetime.now(UTC))
        if tier not in PRO:
            raise HTTPException(403, "The Multitrack Timeline Editor requires Pro or higher.")
        saved = db.execute(
            "select document from public.autoclip_project_timelines "
            "where project_id=%s and user_id=%s",
            (project_id, uid),
        ).fetchone()
        if not saved:
            raise HTTPException(409, "Save your timeline before requesting a revised render.")
        document = saved["document"]
    seconds = math.ceil(float(main["duration_seconds"]))
    if seconds > MAX_DURATION:
        raise HTTPException(
            422, "Episodes longer than two hours require the extended processing worker."
        )
    # Every additional video increases transcode work. Separate microphone files
    # cost an additional quarter credit per input minute after the first.
    input_min = math.ceil(seconds / 60)
    extra_video = max(0, len(video_ids) - 1)
    extra_audio = max(0, sum(1 for r in recordings if r["media_type"] == "audio") - 1)
    surcharge = input_min * extra_video + math.ceil(input_min * extra_audio * 0.25)
    order = Order(
        request_id=uuid4(),
        capability="runpod-podcast",
        funding="company",
        seconds=seconds,
        source_path=main["storage_path"],
        prompt="",
        aspect="16:9",
    )
    base = quote(order, production_mix)
    total = base + surcharge
    worker_settings = {
        "title": str(episode["title"])[:150],
        "main": main_id,
        "remove_silence": silence,
        "min_silence": min_silence,
        "threshold_db": threshold,
        "padding": padding,
        "min_speaker_seconds": switch,
        "captions_enabled": caption_mode,
        "rotate_shared": bool(settings.get("rotate_shared", False)),
        "angle_seconds": float(settings.get("angle_seconds", 16)),
        "sponsor_ranges": [],
    }
    if not 2 <= worker_settings["angle_seconds"] <= 180:
        raise HTTPException(422, "Invalid shared camera cut interval.")
    result = {
        "settings": worker_settings,
        "recordings": [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "path": r["storage_path"],
                "role": r["role"],
                "linked_camera_id": str(r["linked_camera_id"]) if r["linked_camera_id"] else None,
                "offset": float(r["offset_seconds"]) if r["offset_seconds"] is not None else None,
                "stream": r["audio_stream"],
                "media_type": r["media_type"],
                "duration_seconds": float(r["duration_seconds"]),
                "size_bytes": r["size_bytes"],
            }
            for r in recordings
        ],
        "production": production_mix,
        "timeline": document,
    }
    return total, base, surcharge, result, order


def build_router(user_dependency, capable):
    router = APIRouter(prefix="/v1/studio")
    uid_dep = Depends(user_dependency)

    @router.post("/projects/{project_id}/recordings", status_code=201)
    def register(project_id: UUID, data: RegisterRecording, uid: UUID = uid_dep):
        if not path_ok(data.path, uid):
            raise HTTPException(422, "Choose a media file uploaded on your own account.")
        with store.connection() as db:
            store.require_plan(store.account(db, uid, True))
            parent = authorized_project(db, uid, project_id)
            if parent["kind"] not in ("podcast", "music"):
                raise HTTPException(404, "Recording project not found.")
            if parent["kind"] == "music" and data.slot_id:
                raise HTTPException(422, "Music inputs do not use podcast slots.")
            slot = None
            if data.slot_id:
                slot = db.execute(
                    "select * from public.autoclip_podcast_inputs "
                    "where id=%s and user_id=%s and project_id=%s for update",
                    (data.slot_id, uid, project_id),
                ).fetchone()
                if not slot:
                    raise HTTPException(404, "Camera or microphone input slot is unavailable.")
                if slot["recording_id"]:
                    raise HTTPException(
                        409, "This slot already contains a recording. Delete the old file first."
                    )
            existing = db.execute(
                "select * from public.autoclip_project_recordings "
                "where storage_path=%s and user_id=%s",
                (data.path, uid),
            ).fetchone()
            if existing:
                if existing["project_id"] != project_id:
                    raise HTTPException(409, "Recording is already linked to another project.")
                if slot and existing["media_type"] != (
                    "video" if slot["kind"] == "camera" else "audio"
                ):
                    raise HTTPException(
                        422, "Camera slots need video and microphone slots need audio."
                    )
                if slot:
                    db.execute(
                        "update public.autoclip_podcast_inputs set recording_id=%s where id=%s",
                        (existing["id"], slot["id"]),
                    )
                return existing
            used = db.execute(
                "select count(*) as n from public.autoclip_project_recordings "
                "where project_id=%s and user_id=%s",
                (project_id, uid),
            ).fetchone()["n"]
            if used >= (13 if parent["kind"] == "music" else MAX_TRACKS):
                raise HTTPException(
                    422, "This episode supports up to 64 synchronized recording inputs."
                )
            obj = db.execute(
                "select metadata from storage.objects where bucket_id='autoclip-media' and name=%s",
                (data.path,),
            ).fetchone()
            size = (obj or {}).get("metadata", {}).get("size")
            if not str(size).isdigit() or not 0 < int(size) <= MAX_BYTES:
                raise HTTPException(
                    422, "The private recording is missing or exceeds the per-file size limit."
                )
            # CPU-side media metadata is authoritative (not browser duration).
            info = probe(data.path)
            if slot and info["media_type"] != ("video" if slot["kind"] == "camera" else "audio"):
                raise HTTPException(422, "Camera slots need video and microphone slots need audio.")
            role = (
                "linked"
                if info["media_type"] == "video" and info["audio_count"]
                else ("shared" if info["audio_count"] else "off")
            )
            created = db.execute(
                "insert into public.autoclip_project_recordings "
                "(user_id,project_id,name,storage_path,media_type,size_bytes,"
                "duration_seconds,width,height,audio_stream,role,audio_count)"
                "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *",
                (
                    uid,
                    project_id,
                    data.name.strip(),
                    data.path,
                    info["media_type"],
                    int(size),
                    info["duration_seconds"],
                    info["width"],
                    info["height"],
                    info["audio_stream"],
                    role,
                    info["audio_count"],
                ),
            ).fetchone()
            if created["role"] == "linked":
                created = db.execute(
                    "update public.autoclip_project_recordings "
                    "set linked_camera_id=id where id=%s returning *",
                    (created["id"],),
                ).fetchone()
            if slot:
                # Use just one shared mix by default; users can explicitly
                # enable individual microphones and map them to their cameras.
                others = db.execute(
                    "select count(*) as count from public.autoclip_podcast_inputs "
                    "where project_id=%s and user_id=%s and mix_role<>'off'",
                    (project_id, uid),
                ).fetchone()["count"]
                initial = "off" if not info["audio_count"] or others else "shared"
                db.execute(
                    "update public.autoclip_podcast_inputs "
                    "set recording_id=%s,mix_role=%s where id=%s",
                    (created["id"], initial, slot["id"]),
                )
            return created

    @router.delete("/projects/{project_id}/inputs/{slot_id}")
    def delete_input(project_id: UUID, slot_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            parent = authorized_project(db, uid, project_id, "podcast")
            if parent["status"] in ("queued", "processing"):
                raise HTTPException(409, "Wait for the current processing job to finish.")
            slot = db.execute(
                "select s.*,r.storage_path from public.autoclip_podcast_inputs s "
                "left join public.autoclip_project_recordings r "
                "on r.id=s.recording_id and r.user_id=s.user_id "
                "where s.id=%s and s.project_id=%s and s.user_id=%s for update of s",
                (slot_id, project_id, uid),
            ).fetchone()
            if not slot:
                raise HTTPException(404, "Input not found.")
            source = slot.get("storage_path")
            if source:
                if not source.startswith(str(uid) + "/uploads/"):
                    raise HTTPException(403, "A recording belongs to another account.")
                # Delete the original object before removing its private
                # metadata so a backend failure cannot silently orphan storage.
                gateway.remove_media(source)
            db.execute(
                "delete from public.autoclip_podcast_inputs where id=%s and user_id=%s",
                (slot_id, uid),
            )
            if slot["recording_id"]:
                db.execute(
                    "delete from public.autoclip_project_recordings where id=%s and user_id=%s",
                    (slot["recording_id"], uid),
                )
        return {"removed": True}

    @router.get("/recordings/{recording_id}/preview")
    def preview(recording_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            row = db.execute(
                "select storage_path from public.autoclip_project_recordings "
                "where id=%s and user_id=%s",
                (recording_id, uid),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Recording not found.")
        return {"url": gateway.signed(row["storage_path"], ttl=600)[0]}

    @router.get("/projects/{project_id}/quote")
    def estimate(project_id: UUID, execution: compute.Selection = Depends(), uid: UUID = uid_dep):
        if execution.compute_target == "cloud" and not capable("runpod-podcast", "company"):
            raise HTTPException(503, "The podcast processing worker is not yet configured.")
        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            compute.selection(db, uid, **execution.model_dump())
            total, base, extra, manifest, order = validate_studio(db, uid, project_id)
        if execution.compute_target == "local":
            total = base = extra = 0
        return {
            "credits": total,
            "base": base,
            "multicam_surcharge": extra,
            "recordings": len(manifest["recordings"]),
            "source_minutes": math.ceil(order.seconds / 60),
        }

    @router.post("/projects/{project_id}/render", status_code=202)
    def render(project_id: UUID, data: RenderRequest, uid: UUID = uid_dep):
        if data.compute_target == "cloud" and not capable("runpod-podcast", "company"):
            raise HTTPException(503, "The podcast processing worker is not yet configured.")
        with store.connection() as db:
            selected = compute.selection(
                db, uid, data.compute_target, data.device_id, data.hardware
            )
            total, base, surcharge, manifest, order = validate_studio(
                db, uid, project_id, data.use_pro_timeline
            )
            order = order.model_copy(update=selected)
            if data.compute_target == "local":
                total = 0
            if data.max_credits < total:
                raise HTTPException(409, "The processing quote changed. Refresh your estimate.")
            raw_rate = quote(order)
            actual = order.model_copy(
                update={"request_id": data.request_id, "max_credits": raw_rate}
            )
            job = store.reserve(db, uid, actual, True)
            old = db.execute(
                "select project_id from public.autoclip_project_render_links where job_id=%s",
                (job["id"],),
            ).fetchone()
            if old and old["project_id"] != project_id:
                raise HTTPException(409, "This request ID belongs to another project.")
            if not old:
                additional = total - raw_rate
                if additional:
                    row = store.account(db, uid, True)
                    if row["credits_available"] < additional:
                        raise HTTPException(
                            402,
                            (
                                "Not enough credits for additional cameras, microphones "
                                "or production media."
                            ),
                        )
                    db.execute(
                        "update public.autoclip_accounts set "
                        "credits_available=credits_available-%s,"
                        "credits_reserved=credits_reserved+%s where user_id=%s",
                        (additional, additional, uid),
                    )
                    db.execute(
                        "update public.autoclip_jobs set reserved_credits=reserved_credits+%s "
                        "where id=%s",
                        (additional, job["id"]),
                    )
                # Store trusted, owner-verified objects for the dispatcher; it
                # signs URLs only at worker dispatch time (short-lived URLs).
                frozen = {"studio": manifest, "_studio_surcharge": additional}
                db.execute(
                    "update public.autoclip_jobs set payload=payload||%s where id=%s",
                    (Jsonb(frozen), job["id"]),
                )
                db.execute(
                    "insert into public.autoclip_project_render_links(user_id,project_id,job_id)"
                    " values(%s,%s,%s)",
                    (uid, project_id, job["id"]),
                )
                db.execute(
                    "update public.autoclip_projects set status='queued',updated_at=now() "
                    "where id=%s and user_id=%s",
                    (project_id, uid),
                )
                db.execute(
                    "update public.autoclip_podcast_episodes set status='queued' "
                    "where project_id=%s and user_id=%s",
                    (project_id, uid),
                )
            return {"job_id": job["id"], "status": job["status"], "credits": total}

    @router.get("/projects/{project_id}/highlights/quote")
    def highlight_quote(
        project_id: UUID, execution: compute.Selection = Depends(), uid: UUID = uid_dep
    ):
        if execution.compute_target == "cloud" and not capable("runpod-clip", "company"):
            raise HTTPException(503, "The clipping worker is not deployed.")
        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            selected = compute.selection(db, uid, **execution.model_dump())
            source, task, mix = highlight_order(db, uid, project_id)
            task = task.model_copy(update=selected)
            amount = quote(task, mix)
        return {
            "credits": amount,
            "source_seconds": task.seconds,
            "max_clips": task.max_clips,
            "source_project": source["project_id"],
        }

    @router.post("/projects/{project_id}/highlights/render", status_code=202)
    def highlight_render(project_id: UUID, data: RenderRequest, uid: UUID = uid_dep):
        if data.compute_target == "cloud" and not capable("runpod-clip", "company"):
            raise HTTPException(503, "The clipping worker is not deployed.")
        with store.connection() as db:
            selected = compute.selection(
                db, uid, data.compute_target, data.device_id, data.hardware
            )
            _source, task, mix = highlight_order(db, uid, project_id)
            task = task.model_copy(update=selected)
            expected = quote(task, mix)
            if data.max_credits < expected:
                raise HTTPException(409, "Clipping quote changed. Refresh it.")
            base = quote(task)
            task = task.model_copy(update={"request_id": data.request_id, "max_credits": base})
            job = store.reserve(db, uid, task, True)
            existing = db.execute(
                "select project_id from public.autoclip_project_render_links where job_id=%s",
                (job["id"],),
            ).fetchone()
            if existing:
                if existing["project_id"] != project_id:
                    raise HTTPException(409, "This request ID belongs to another project.")
                # Idempotent replay. The original charge, production mix and
                # project status were already persisted. Do not reserve AGAIN.
                return {"job_id": job["id"], "status": job["status"]}
            added = expected - base
            if added:
                locked = store.account(db, uid, True)
                if locked["credits_available"] < added:
                    raise HTTPException(
                        402, "Not enough credits for the selected intro/outro/music mix."
                    )
                db.execute(
                    "update public.autoclip_accounts set credits_available=credits_available-%s,"
                    "credits_reserved=credits_reserved+%s where user_id=%s",
                    (added, added, uid),
                )
                db.execute(
                    "update public.autoclip_jobs "
                    "set reserved_credits=reserved_credits+%s where id=%s",
                    (added, job["id"]),
                )
            if mix:
                db.execute(
                    "update public.autoclip_jobs set payload=payload||%s where id=%s",
                    (Jsonb({"production": mix, "_studio_surcharge": added}), job["id"]),
                )
            db.execute(
                "insert into public.autoclip_project_render_links(user_id,project_id,job_id) "
                "values(%s,%s,%s) on conflict(job_id) do nothing",
                (uid, project_id, job["id"]),
            )
            db.execute(
                "update public.autoclip_projects set status='queued',updated_at=now() "
                "where id=%s and user_id=%s",
                (project_id, uid),
            )
        return {"job_id": job["id"], "status": job["status"]}

    @router.get("/projects/{project_id}/scene/quote")
    def scene_quote(project_id: UUID, uid: UUID = uid_dep):
        if not capable("runpod-scene", "company"):
            raise HTTPException(503, "The scene animation worker is not configured.")
        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            path, order = scene_order(db, uid, project_id)
        # Probe signed footage OUTSIDE database transactions to avoid holding
        # row locks while FFprobe reads the remote, private media object.
        info = probe(path)
        if info["media_type"] != "video":
            raise HTTPException(422, "Scene animation needs source video footage.")
        return {"credits": quote(order), "duration_seconds": order.seconds, "aspect": order.aspect}

    @router.post("/projects/{project_id}/scene/render", status_code=202)
    def scene_render(project_id: UUID, data: RenderRequest, uid: UUID = uid_dep):
        if data.compute_target != "cloud":
            raise HTTPException(422, "Scene generation is unavailable on an editing worker.")
        if not capable("runpod-scene", "company"):
            raise HTTPException(503, "The scene animation worker is not configured.")
        with store.connection() as db:
            path, order = scene_order(db, uid, project_id)
        info = probe(path)
        if info["media_type"] != "video":
            raise HTTPException(422, "Scene animation needs source video footage.")
        expected = quote(order)
        if data.max_credits < expected:
            raise HTTPException(409, "The scene animation quote changed. Review a fresh estimate.")
        with store.connection() as db:
            # Recheck project ownership and source before reserving actual
            # credits. Source storage objects use immutable, owner-scoped UUIDs.
            path, order = scene_order(db, uid, project_id)
            reserved = order.model_copy(
                update={
                    "request_id": data.request_id,
                    "max_credits": data.max_credits,
                }
            )
            job = store.reserve(db, uid, reserved, True)
            existing = db.execute(
                "select project_id from public.autoclip_project_render_links where job_id=%s",
                (job["id"],),
            ).fetchone()
            if existing:
                if existing["project_id"] != project_id:
                    raise HTTPException(409, "This request ID belongs to another project.")
                return {"job_id": job["id"], "status": job["status"], "credits": expected}
            db.execute(
                "insert into public.autoclip_project_render_links(user_id,project_id,job_id)"
                " values(%s,%s,%s) on conflict(job_id) do nothing",
                (uid, project_id, job["id"]),
            )
            db.execute(
                "update public.autoclip_projects set status='queued',updated_at=now() "
                "where id=%s and user_id=%s",
                (project_id, uid),
            )
        return {"job_id": job["id"], "status": job["status"], "credits": expected}

    return router


def highlight_order(db, uid, project_id):
    from urllib.parse import parse_qs, urlsplit

    project = authorized_project(db, uid, project_id, "clips")
    settings = project.get("settings") or {}
    quantity = int(settings.get("max_clips", 10))
    if not 1 <= quantity <= 20:
        raise HTTPException(422, "Select between 1 and 20 highlights for a single run.")
    source_project = settings.get("source_project")
    path = None
    youtube_id = None
    seconds = 0
    origin_project = project_id
    if source_project:
        try:
            source_project = UUID(str(source_project))
        except ValueError as exc:
            raise HTTPException(
                422, "Choose a completed podcast or music video as the source."
            ) from exc
        original = authorized_project(db, uid, source_project)
        if original["kind"] not in ("podcast", "music"):
            raise HTTPException(422, "Choose a completed podcast or music video.")
        export_id = settings.get("source_export")
        if export_id:
            try:
                export_id = UUID(str(export_id))
            except ValueError as exc:
                raise HTTPException(422, "Invalid original export.") from exc
        candidate = db.execute(
            "select project_id,storage_path,metadata from public.autoclip_exports "
            "where project_id=%s and user_id=%s and storage_path is not null "
            "and (%s::uuid is null or id=%s::uuid) "
            "order by created_at desc limit 1",
            (source_project, uid, export_id, export_id),
        ).fetchone()
        if not candidate:
            raise HTTPException(404, "The original finished export is unavailable.")
        if (candidate["metadata"] or {}).get("kind") == "audio":
            raise HTTPException(422, "Choose a finished video export to make vertical video clips.")
        origin_project = candidate["project_id"]
        raw = float((candidate["metadata"] or {}).get("duration") or 0)
        if not math.isfinite(raw) or not 0 < raw <= MAX_DURATION:
            raise HTTPException(422, "The original export duration could not be verified.")
        path = candidate["storage_path"]
        if not str(path).startswith(str(uid) + "/outputs/"):
            raise HTTPException(403, "The source does not belong to this account.")
        seconds = math.ceil(raw)
    else:
        source = db.execute(
            "select source_type,storage_path,source_url from public.autoclip_sources "
            "where project_id=%s and user_id=%s order by created_at desc limit 1",
            (project_id, uid),
        ).fetchone()
        if not source:
            raise HTTPException(409, "Add a source recording or YouTube link to start clipping.")
        if source["storage_path"]:
            path = source["storage_path"]
            if not str(path).startswith(str(uid) + "/uploads/"):
                raise HTTPException(403, "The upload does not belong to this account.")
            seconds = math.ceil(probe(path)["duration_seconds"])
        elif source["source_type"] == "youtube":
            url = urlsplit(source.get("source_url") or "")
            if url.scheme != "https" or (url.hostname or "").lower() not in (
                "youtu.be",
                "youtube.com",
                "www.youtube.com",
                "m.youtube.com",
            ):
                raise HTTPException(422, "Enter a YouTube video URL.")
            code = (
                url.path.lstrip("/")
                if url.hostname == "youtu.be"
                else (parse_qs(url.query).get("v") or [""])[0]
                if url.path == "/watch"
                else (
                    url.path.strip("/").split("/")[-1]
                    if url.path.startswith(("/shorts/", "/live/"))
                    else ""
                )
            )
            if not re.fullmatch("[a-zA-Z0-9_-]{11}", code):
                raise HTTPException(422, "Enter a valid YouTube video ID.")
            youtube_id = code
            try:
                minutes = float(settings.get("source_minutes", 60))
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, "Enter the approximate source length in minutes.") from exc
            if not math.isfinite(minutes) or not 1 <= minutes <= 120:
                raise HTTPException(422, "YouTube source length must be between 1 and 120 minutes.")
            seconds = math.ceil(minutes * 60)
        else:
            raise HTTPException(422, "Unsupported clip source.")
    production_mix = None
    if settings.get("production"):
        production_mix = production.resolve(
            db, uid, production.Mix.model_validate(settings["production"])
        )
    task = Order(
        request_id=uuid4(),
        capability="runpod-clip",
        funding="company",
        source_path=path,
        youtube_video_id=youtube_id,
        seconds=seconds,
        max_clips=quantity,
        aspect="9:16",
        clip_mode="music" if source_project and original["kind"] == "music" else "dialogue",
    )
    return {"project_id": origin_project}, task, production_mix


def finalize_project(db, jid, success, result=None):
    """Attach an already-settled job to its project exactly once.

    Dispatch invokes this only after a usable private output has been verified.
    The product must never create a "completed" project or export before the
    trusted worker object exists. Replayed webhooks cannot mint duplicate files.
    """
    linked = db.execute(
        "select project_id,user_id from public.autoclip_project_render_links where job_id=%s",
        (jid,),
    ).fetchone()
    if not linked:
        return
    uid, pid = linked["user_id"], linked["project_id"]
    status = "completed" if success else "failed"
    db.execute(
        "update public.autoclip_projects set status=%s,updated_at=now() where id=%s and user_id=%s",
        (status, pid, uid),
    )
    db.execute(
        "update public.autoclip_podcast_episodes set status=%s where project_id=%s and user_id=%s",
        (status, pid, uid),
    )
    if not success or not result or not result.get("path"):
        return
    # A stable job id de-duplicates ALL exports from the same settled job.
    # The clipping worker reports each actual encoded highlight with its
    # verified storage path and source-clock start/end; never fabricate cuts.
    already = db.execute(
        "select id from public.autoclip_exports "
        "where project_id=%s and user_id=%s and metadata->>'job_id'=%s",
        (pid, uid, str(jid)),
    ).fetchone()
    if already:
        return
    result_path = result["path"]
    if not str(result_path).startswith(str(uid) + "/outputs/"):
        raise ValueError("Worker output belongs to a different account.")
    task = db.execute(
        "select capability,payload from public.autoclip_jobs where id=%s and user_id=%s",
        (jid, uid),
    ).fetchone()
    if not task:
        raise ValueError("The completed job no longer exists.")
    aspect = (task["payload"] or {}).get("aspect", "16:9")
    if aspect not in (
        ("16:9", "9:16", "1:1", "4:5", "21:9")
        if task["capability"] == "runpod-music"
        else ("16:9", "9:16", "1:1")
    ):
        raise ValueError("Unexpected output aspect ratio.")

    clips = result.get("clips")
    if clips:
        if task["capability"] != "runpod-clip":
            raise ValueError("Unexpected multi-clip result from another worker.")
        source = db.execute(
            "select id from public.autoclip_sources "
            "where project_id=%s and user_id=%s order by created_at desc limit 1",
            (pid, uid),
        ).fetchone()
        source_id = source["id"] if source else None
        for rank, clip in enumerate(clips, start=1):
            path = clip["path"]
            if not str(path).startswith(str(uid) + "/outputs/"):
                raise ValueError("Highlight file belongs to another account.")
            created = db.execute(
                "insert into public.autoclip_clips"
                "(user_id,project_id,source_id,title,start_seconds,end_seconds,status) "
                "values(%s,%s,%s,%s,%s,%s,'exported') returning id",
                (uid, pid, source_id, clip["title"], clip["start_seconds"], clip["end_seconds"]),
            ).fetchone()
            if not created:
                raise ValueError("Failed to store the generated highlight.")
            db.execute(
                "insert into public.autoclip_exports"
                "(user_id,project_id,clip_id,storage_path,aspect_ratio,metadata) "
                "values(%s,%s,%s,%s,%s,%s)",
                (
                    uid,
                    pid,
                    created["id"],
                    path,
                    aspect,
                    Jsonb(
                        {
                            "job_id": str(jid),
                            "kind": "video",
                            "rank": rank,
                            "title": clip["title"],
                            "clip_count": len(clips),
                            "start_seconds": clip["start_seconds"],
                            "end_seconds": clip["end_seconds"],
                            "duration": round(clip["end_seconds"] - clip["start_seconds"], 3),
                            "source_duration": result.get("source_seconds"),
                        }
                    ),
                ),
            )
    else:
        # Backwards compatibility for previous single-output jobs.
        db.execute(
            "insert into public.autoclip_exports"
            "(user_id,project_id,storage_path,aspect_ratio,metadata) "
            "values(%s,%s,%s,%s,%s)",
            (
                uid,
                pid,
                result_path,
                aspect,
                Jsonb(
                    {
                        "job_id": str(jid),
                        "kind": result.get("kind", "video"),
                        "duration": result.get("duration"),
                        "source_duration": result.get("source_seconds"),
                        "shots": result.get("shots"),
                        "caption_status": result.get("captions_status", "off"),
                        "resolution": result.get("resolution"),
                        "codec": result.get("codec"),
                        "format": result.get("format"),
                        "audio_fidelity": result.get("audio_fidelity"),
                        "title_count": result.get("title_count"),
                    }
                ),
            ),
        )
    # The first successful automatic render becomes an editable timeline for
    # Pro+; later manual edits preserve their existing revision and document.
    acct = store.account(db, uid)
    if live_tier(acct, datetime.now(UTC)) not in PRO:
        return
    segments = result.get("edit_segments") or []
    if len(segments) > 3000:
        segments = segments[:3000]
    recordings = db.execute(
        "select r.id,coalesce(s.label,r.name) as name,r.media_type,r.duration_seconds "
        "from public.autoclip_project_recordings r "
        "left join public.autoclip_podcast_inputs s on s.recording_id=r.id and s.user_id=r.user_id "
        "where r.project_id=%s and r.user_id=%s order by r.created_at",
        (pid, uid),
    ).fetchall()
    if not recordings or not segments:
        # Other media modes bootstrap their video timeline directly from the
        # completed master in the browser; podcast edits need real camera shots.
        return
    # Persist compact RMS envelopes for real waveform tracks, not decorative
    # random peaks. Input owners only; regular browser cannot update this field.
    for track_id, peaks in (result.get("waveforms") or {}).items():
        if (
            isinstance(peaks, list)
            and len(peaks) <= 200
            and all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(v)
                and 0 <= v <= 1
                for v in peaks
            )
        ):
            db.execute(
                "update public.autoclip_project_recordings set waveform=%s "
                "where id=%s and user_id=%s and project_id=%s",
                (Jsonb(peaks), track_id, uid, pid),
            )
    tracks = []
    for r in recordings:
        kind = "video" if r["media_type"] == "video" else "audio"
        rid = str(r["id"])
        actions = [
            {
                "id": str(s["id"]),
                "start": float(s["start"]),
                "end": float(s["end"]),
                "source_start": float(s["source_start"]),
                "effectId": kind,
            }
            for s in segments
            if s.get("camera_id") == rid
        ]
        if not actions and kind == "audio":
            duration = max(0.1, float(result.get("duration") or r["duration_seconds"]))
            actions = [
                {
                    "id": "audio-" + rid,
                    "start": 0,
                    "end": duration,
                    "source_start": 0,
                    "effectId": "audio",
                }
            ]
        tracks.append({"id": rid, "label": r["name"], "kind": kind, "actions": actions})
    document = {
        "version": 1,
        "tracks": tracks,
        "captions": result.get("captions") or [],
        "captions_enabled": result.get("captions_status") not in ("off",),
        "duration": float(result.get("duration") or 0),
        "source_job_id": str(jid),
        "captions_status": result.get("captions_status", "off"),
    }
    db.execute(
        "insert into public.autoclip_project_timelines(project_id,user_id,document) "
        "values(%s,%s,%s) on conflict(project_id) do nothing",
        (pid, uid, Jsonb(document)),
    )


def scene_order(db, uid, project_id):
    """Create an owner-verified, actually executable Wan scene animation order.

    Source paths come exclusively from private project-linked Supabase uploads.
    This is not a placeholder project that saves a title without a worker job.
    """
    project = authorized_project(db, uid, project_id, "video")
    settings = project.get("settings") or {}
    prompt = settings.get("scene_prompt")
    if not isinstance(prompt, str) or not 10 <= len(prompt.strip()) <= 6000:
        raise HTTPException(422, "Describe the scene animation in 10?6000 characters.")
    seconds = settings.get("scene_seconds", 5)
    aspect = settings.get("scene_aspect", "16:9")
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 3 <= seconds <= 20:
        raise HTTPException(422, "The animated scene must be 3?20 seconds.")
    if aspect not in ("16:9", "9:16", "1:1"):
        raise HTTPException(422, "Choose a supported scene aspect ratio.")
    source = db.execute(
        "select source_type,storage_path from public.autoclip_sources "
        "where project_id=%s and user_id=%s order by created_at desc limit 1",
        (project_id, uid),
    ).fetchone()
    if not source or source["source_type"] != "upload" or not source["storage_path"]:
        raise HTTPException(409, "Upload source footage before generating the scene.")
    path = source["storage_path"]
    if not path_ok(path, uid) or PurePosixPath(path).suffix.lower() not in (
        ".mp4",
        ".mov",
        ".m4v",
        ".mkv",
        ".webm",
    ):
        raise HTTPException(422, "Scene source must be private video uploaded to this account.")
    order = Order(
        request_id=uuid4(),
        capability="runpod-scene",
        funding="company",
        source_path=path,
        seconds=seconds,
        aspect=aspect,
        prompt=prompt.strip(),
    )
    return path, order
