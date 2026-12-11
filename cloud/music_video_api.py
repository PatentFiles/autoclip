"""Authenticated music-video Studio: real footage analysis, editable timeline, quote, render.

The API never accepts a browser-provided signed media URL, duration, user ID,
GPU price or render manifest. All sources are resolved from owner-scoped
recordings. Expensive FFmpeg analysis takes place OUTSIDE database locks.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import compute, gateway, pricing, store
from . import music_video as music
from .core import Order, live_tier
from .studio import PRO, authorized_project


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    song_id: UUID
    style: str = Field(default="cinematic", max_length=32)
    look: str = Field(default="natural", max_length=32)
    density: float = Field(default=1.0, ge=0.6, le=1.6, allow_inf_nan=False)
    lyrics_lrc: str = Field(default="", max_length=14000)
    captions: bool = False
    overwrite: bool = False
    sequence_mode: str = Field(default="montage", pattern="^(ordered|montage)$")
    roles: dict[str, str] = Field(default_factory=dict, max_length=music.MAX_INPUTS)


class EditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    document: dict


class RenderRequest(compute.Selection):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    revision: int = Field(ge=1)
    max_credits: int = Field(ge=0)
    resolution: str = "1080p"
    codec: str = "h264"
    format: str = "mp4"
    aspect: str = "16:9"


def _pro_account(db, uid):
    acct = store.account(db, uid)
    if live_tier(acct, datetime.now(UTC)) not in PRO:
        raise HTTPException(402, "Music Video Studio requires an active Pro plan or higher.")
    return acct


def _music_project(db, uid, project_id):
    return authorized_project(db, uid, project_id, "music")


def _recordings(db, uid, project_id):
    return db.execute(
        "select id,name,media_type,duration_seconds,storage_path,size_bytes,audio_count,"
        "width,height,offset_seconds from public.autoclip_project_recordings "
        "where user_id=%s and project_id=%s order by created_at",
        (uid, project_id),
    ).fetchall()


def _timeline(db, uid, project_id):
    return db.execute(
        "select revision,document from public.autoclip_project_timelines "
        "where project_id=%s and user_id=%s",
        (project_id, uid),
    ).fetchone()


def _document(db, uid, project_id):
    _pro_account(db, uid)
    _music_project(db, uid, project_id)
    rows = _recordings(db, uid, project_id)
    item = _timeline(db, uid, project_id)
    if not item:
        raise HTTPException(409, "Generate a music edit plan first.")
    try:
        doc = music.validate_timeline(item["document"], rows)
    except ValueError as exc:
        raise HTTPException(409, "The music video timeline needs correction.") from exc
    return rows, item, doc


def _cost(doc, resolution, codec, format_name, aspect):
    if resolution not in music.OUTPUTS or aspect not in music.ASPECTS:
        raise HTTPException(422, "Unsupported resolution or frame shape.")
    if (
        codec not in music.OUTPUTS[resolution]["codecs"]
        or ((format_name == "webm") != (codec == "vp9"))
        or format_name not in ("mp4", "webm")
    ):
        raise HTTPException(422, "Choose a matching video container and codec.")
    estimate = music.render_estimate(
        doc["duration"],
        resolution,
        captions=bool(doc.get("captions_enabled") and doc.get("captions")),
        auto_grade=any(s.get("grade", {}).get("look") for s in doc["shots"]),
        style=doc["style"],
        base_credits_per_minute=float(pricing.rate("runpod-music")),
    )
    return estimate


def _enabled(resolution: str, estimate: dict) -> bool:
    if compute.backend() == "cpu":
        if not compute.cpu_enabled():
            return False
    elif not os.getenv("RUNPOD_API_KEY"):
        return False
    # Set aside worst-case per-user media egress, storage and non-GPU
    # infrastructure BEFORE granting any company-funded music-video job.
    # GPU costs must be actual measured per-minute worker benchmarks.
    yield_per_credit = float(pricing.conservative_net_credit_after_reserves())
    return music.measured_margin_ok(resolution, estimate, min_net_credit_usd=yield_per_credit)


def build_router(user_dependency):
    router = APIRouter(prefix="/v1/studio")
    uid_dep = Depends(user_dependency)

    @router.get("/music/styles")
    def styles(uid: UUID = uid_dep):
        return {
            "styles": [{"id": k, **v} for k, v in music.STYLES.items()],
            "looks": list(music.GRADES),
            "resolutions": [
                {
                    "id": k,
                    "pixels_16_9": music.dimensions(k, "16:9"),
                    "scale": v["scale"],
                    "codecs": list(v["codecs"]),
                }
                for k, v in music.OUTPUTS.items()
            ],
            "aspects": list(music.ASPECTS),
            "max_tracks": music.MAX_INPUTS,
            "max_song_seconds": music.MAX_SONG_SECONDS,
            "formats": ["mp4", "webm"],
        }

    @router.get("/projects/{project_id}/music/timeline")
    def get_timeline(project_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            _pro_account(db, uid)
            _music_project(db, uid, project_id)
            sources = _recordings(db, uid, project_id)
            row = _timeline(db, uid, project_id)
        return {
            "revision": row["revision"] if row else 0,
            "document": row["document"] if row else None,
            "sources": [
                {
                    "id": str(x["id"]),
                    "name": x["name"],
                    "media_type": x["media_type"],
                    "duration_seconds": float(x["duration_seconds"]),
                    "width": x["width"],
                    "height": x["height"],
                    "audio_count": x["audio_count"],
                    "storage_path": x["storage_path"],
                }
                for x in sources
            ],
        }

    @router.post("/projects/{project_id}/music/plan")
    def plan(project_id: UUID, data: PlanRequest, uid: UUID = uid_dep):
        if data.style not in music.STYLES or data.look not in music.GRADES:
            raise HTTPException(422, "Unsupported edit or color-grading style.")
        if any(v not in ("performance", "broll") for v in data.roles.values()):
            raise HTTPException(422, "Music video inputs must be performance or B-roll.")
        with store.connection() as db:
            _pro_account(db, uid)
            _music_project(db, uid, project_id)
            rows = _recordings(db, uid, project_id)
            old = _timeline(db, uid, project_id)
        if old and not data.overwrite:
            raise HTTPException(409, "An editable timeline already exists. Confirm replacement.")
        song = next((r for r in rows if r["id"] == data.song_id), None)
        videos = [r for r in rows if r["media_type"] == "video"]
        if not song or song["media_type"] != "audio":
            raise HTTPException(422, "Choose the uploaded finished song as the master audio.")
        if not 1 <= len(videos) <= music.MAX_INPUTS:
            raise HTTPException(422, "Upload one to twelve performance or B-roll recordings.")
        seconds = float(song["duration_seconds"])
        if not 1 <= seconds <= music.MAX_SONG_SECONDS:
            raise HTTPException(422, "Music videos support songs up to six minutes.")
        if any(float(r["duration_seconds"]) < 0.65 for r in videos):
            raise HTTPException(422, "Each video source needs at least one usable second.")
        if any(k not in {str(r["id"]) for r in videos} for k in data.roles):
            raise HTTPException(422, "A video role belongs to another project.")

        # Spend bounded CPU analysis time OUTSIDE DB transactions; all URLs
        # derived from verified, owner-scoped private server registrations.
        try:
            master_url = gateway.signed(song["storage_path"], ttl=900)[0]
            samples = music.audio_samples(master_url, seconds)
            beat_info = music.analyze_beat(samples)
            video_specs = []
            source_urls = {}
            for r in videos:
                signed = gateway.signed(r["storage_path"], ttl=900)[0]
                source_urls[str(r["id"])] = signed
                stats = music.sample_video(signed, seek=min(8, float(r["duration_seconds"]) / 2))
                if stats.get("unmeasured"):
                    raise ValueError(
                        "This footage could not be visually analyzed. "
                        "Try a supported video or re-upload the original."
                    )
                sync = {"offset": None, "confidence": 0, "status": "manual"}
                role = data.roles.get(str(r["id"]), "performance")
                if role == "performance" and int(r["audio_count"] or 0):
                    try:
                        cam_audio = music.audio_samples(
                            signed, min(music.MAX_SONG_SECONDS, float(r["duration_seconds"]))
                        )
                        sync = music.source_sync(samples, cam_audio)
                    except ValueError:
                        pass  # An unusable scratch track requires manual sync.
                video_specs.append(
                    {
                        "id": str(r["id"]),
                        "name": r["name"],
                        "duration_seconds": float(r["duration_seconds"]),
                        "role": role,
                        "sync_offset": sync["offset"],
                        "sync_confidence": sync["confidence"],
                        "stats": stats,
                    }
                )
            captions = music.read_lrc(data.lyrics_lrc, seconds) if data.captions else []
            document = music.make_timeline(
                str(data.song_id),
                video_specs,
                seconds,
                beat_info,
                data.style,
                data.look,
                captions=captions,
                density=data.density,
                ordered=data.sequence_mode == "ordered",
            )
            # Sample additional actual frames at distributed shot source
            # in-points, never paste a single source LUT across every take.
            # At most twelve extra FFmpeg reads regardless of edit length.
            measured = {
                v["id"]: [(min(8, v["duration_seconds"] / 2), v["stats"])] for v in video_specs
            }
            specs = {v["id"]: v for v in video_specs}
            step = max(1, math.ceil(len(document["shots"]) / 12))
            for shot in document["shots"][::step][:12]:
                source = specs[shot["source_id"]]
                seek = max(
                    0,
                    min(
                        source["duration_seconds"] - 0.1,
                        shot["source_start"] + min(0.6, (shot["end"] - shot["start"]) / 2),
                    ),
                )
                sampled = music.sample_video(source_urls[shot["source_id"]], seek=seek)
                if not sampled.get("unmeasured"):
                    measured[shot["source_id"]].append((seek, sampled))
            for shot in document["shots"]:
                samples = measured[shot["source_id"]]
                closest = min(samples, key=lambda entry: abs(entry[0] - shot["source_start"]))
                shot["grade"] = music.adaptive_grade(closest[1], data.look)
            music.validate_timeline(document, rows)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if len(json.dumps(document).encode("utf-8")) > 980_000:
            raise HTTPException(422, "The music video timeline is too large.")

        with store.connection() as db:
            _pro_account(db, uid)
            _music_project(db, uid, project_id)
            current = _timeline(db, uid, project_id)
            if (current["revision"] if current else 0) != (old["revision"] if old else 0):
                raise HTTPException(409, "The timeline changed during analysis. Reload.")
            if current:
                revision = int(current["revision"]) + 1
                db.execute(
                    "update public.autoclip_project_timelines "
                    "set document=%s,revision=%s,updated_at=now() "
                    "where project_id=%s and user_id=%s",
                    (Jsonb(document), revision, project_id, uid),
                )
            else:
                revision = 1
                db.execute(
                    "insert into public.autoclip_project_timelines "
                    "(user_id,project_id,revision,document) values(%s,%s,%s,%s)",
                    (uid, project_id, revision, Jsonb(document)),
                )
        return {
            "document": document,
            "revision": revision,
            "sync_review_count": sum(1 for s in document["shots"] if s["sync"] == "manual"),
            "captions_status": "timed"
            if captions
            else ("timed_lyrics_required" if data.captions else "off"),
        }

    @router.put("/projects/{project_id}/music/timeline")
    def save_timeline(project_id: UUID, data: EditRequest, uid: UUID = uid_dep):
        with store.connection() as db:
            _pro_account(db, uid)
            _music_project(db, uid, project_id)
            row = _timeline(db, uid, project_id)
            if not row:
                raise HTTPException(409, "Generate a timeline first.")
            if int(row["revision"]) != data.revision:
                raise HTTPException(409, "The timeline changed elsewhere. Reload before saving.")
            rows = _recordings(db, uid, project_id)
            try:
                clean = music.validate_timeline(data.document, rows)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if len(json.dumps(clean).encode("utf8")) > 980_000:
                raise HTTPException(422, "The timeline exceeds the editable size limit.")
            changed = db.execute(
                "update public.autoclip_project_timelines "
                "set document=%s,revision=revision+1,updated_at=now() "
                "where project_id=%s and user_id=%s and revision=%s "
                "returning revision",
                (Jsonb(clean), project_id, uid, data.revision),
            ).fetchone()
            if not changed:
                raise HTTPException(409, "Another edit was saved first.")
        return {"revision": changed["revision"], "document": clean}

    @router.get("/projects/{project_id}/music/quote")
    def music_quote(
        project_id: UUID,
        resolution: str = "1080p",
        codec: str = "h264",
        format: str = "mp4",
        aspect: str = "16:9",
        execution: compute.Selection = Depends(),
        uid: UUID = uid_dep,
    ):
        with store.connection() as db:
            _rows, row, doc = _document(db, uid, project_id)
            compute.selection(db, uid, **execution.model_dump())
        estimate = _cost(doc, resolution, codec, format, aspect)
        if execution.compute_target == "local":
            estimate = {
                **estimate,
                **dict.fromkeys(
                    (
                        "total",
                        "render",
                        "shot_grading",
                        "lyric_captions",
                        "dense_editing",
                        "base_per_minute",
                    ),
                    0,
                ),
            }
        return {
            **estimate,
            "revision": row["revision"],
            "available": execution.compute_target == "local" or _enabled(resolution, estimate),
            "width": music.dimensions(resolution, aspect)[0],
            "height": music.dimensions(resolution, aspect)[1],
            "render_format": format,
            "codec": codec,
            "aspect": aspect,
            "estimated_margin": (
                "Cloud pricing uses measured processing costs; "
                "local rendering uses no processing credits."
            ),
            "costs_quoted_before_reserve": True,
        }

    @router.post("/projects/{project_id}/music/render", status_code=202)
    def render(project_id: UUID, data: RenderRequest, uid: UUID = uid_dep):
        with store.connection() as db:
            rows, row, doc = _document(db, uid, project_id)
            selected = compute.selection(
                db, uid, data.compute_target, data.device_id, data.hardware
            )
            if int(row["revision"]) != data.revision:
                raise HTTPException(409, "Review the latest edit before rendering.")
            estimate = _cost(doc, data.resolution, data.codec, data.format, data.aspect)
            if data.compute_target == "local":
                estimate["total"] = 0
            if data.max_credits < estimate["total"]:
                raise HTTPException(409, "The processing quote changed. Review it again.")
            if data.compute_target == "cloud" and not _enabled(data.resolution, estimate):
                raise HTTPException(
                    503,
                    "A measured-cost music rendering worker is not configured for this resolution.",
                )
            master = next(r for r in rows if str(r["id"]) == doc["song_id"])
            # The frozen manifest contains only verified, signed-owner input IDs;
            # the worker receives URLs generated by the backend at dispatch.
            manifest = {
                "timeline": doc,
                "revision": row["revision"],
                "assets": [
                    {
                        "id": str(r["id"]),
                        "path": r["storage_path"],
                        "media_type": r["media_type"],
                        "duration_seconds": float(r["duration_seconds"]),
                    }
                    for r in rows
                    if r["media_type"] == "video" or str(r["id"]) == doc["song_id"]
                ],
                "resolution": data.resolution,
                "codec": data.codec,
                "format": data.format,
                "aspect": data.aspect,
            }
            signature = hashlib.sha256(
                json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            request = Order(
                request_id=data.request_id,
                capability="runpod-music",
                funding="company",
                source_path=master["storage_path"],
                seconds=int(math.ceil(float(doc["duration"]))),
                aspect=data.aspect,
                max_credits=data.max_credits,
                music_resolution=data.resolution,
                music_codec=data.codec,
                music_format=data.format,
                music_caption=bool(doc.get("captions_enabled") and doc.get("captions")),
                music_grade=True,
                music_style=doc["style"],
                music_timeline_hash=signature,
                **selected,
            )
            job = store.reserve(db, uid, request, True)
            old = db.execute(
                "select project_id from public.autoclip_project_render_links where job_id=%s",
                (job["id"],),
            ).fetchone()
            if old:
                if old["project_id"] != project_id:
                    raise HTTPException(409, "This request ID belongs to a different project.")
                return {"job_id": job["id"], "status": job["status"], "credits": estimate["total"]}
            db.execute(
                "update public.autoclip_jobs set payload=payload||%s where id=%s",
                (Jsonb({"music": manifest}), job["id"]),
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
        return {"job_id": job["id"], "status": job["status"], "credits": estimate["total"]}

    return router
