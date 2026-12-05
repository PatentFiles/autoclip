"""A durable local outbox. Preview and commit use the same destination and copy resolver."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import postiz
from ..db import connection, store
from ..db.models import new_id
from . import studio
from .platform_copy import compose
from .publishing import Draft

router = APIRouter(prefix="/api/studio/profiles/{pid}", tags=["publishing"])
log = logging.getLogger(__name__)


def current_export(cid, eid):
    from .media_art import require_current_watermark

    clip = store.get_clip(cid)
    export = store.get_export(eid)
    if not clip or not export or export.clip_id != cid or not Path(export.path).is_file():
        raise HTTPException(409, "A selected video file is missing. Export the clip again.")
    require_current_watermark(export)
    if clip.status == "discarded":
        raise HTTPException(409, "This clip has been discarded")
    # An intro inherits the age and edit state of its base master.
    master = store.get_export(export.base_export_id) if export.base_export_id else export
    edit = store.get_clip_edit(cid)
    if not master or (
        edit
        and (
            master.created_at < edit.updated_at
            or master.ratio != edit.ratio
            or master.style != edit.caption_style
        )
    ):
        raise HTTPException(
            409, "Captions or framing changed after this export. Render a fresh master."
        )
    return clip, export


def build_plan(pid: str, draft: Draft):
    from .media_art import selected_cover_path
    from .rewards import get_campaign, link_for_delivery

    studio.ensure_profile(pid)
    brief = get_campaign(pid, draft.reward_id) if draft.reward_id else None
    profile_ids = list(dict.fromkeys([pid, *draft.collaborators]))
    artists = {p: studio.ensure_profile(p) for p in profile_ids}
    channels = {d["key"]: d for p in profile_ids for d in studio.destinations(p)}
    if not draft.ids or len(set(draft.ids)) != len(draft.ids):
        raise HTTPException(422, "Select one or more distinct clips")
    try:
        zone = ZoneInfo(draft.timezone)
        local = datetime.fromisoformat(draft.first)
        if local.tzinfo:
            raise ValueError
        start = local.replace(tzinfo=zone).astimezone(UTC)
        if start.astimezone(zone).replace(tzinfo=None) != local:
            raise ValueError
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Enter a valid local release time and IANA timezone") from None
    rows = []
    for index, cid in enumerate(draft.ids):
        clip, export = current_export(cid, draft.exports.get(cid, ""))
        from .podcast_brand import clip_settings

        targets = draft.assignments.get(cid, [])
        if not targets:
            raise HTTPException(422, f"Choose destinations for {clip.title}")
        credited_ids = draft.artists.get(cid, profile_ids)
        if any(p not in artists for p in credited_ids):
            raise HTTPException(422, "A credited artist was removed from this collaboration")
        credited = [artists[p] for p in dict.fromkeys(credited_ids)]
        m = draft.metadata.get(cid, {})
        credited.extend(a.model_dump() for a in draft.guests.get(cid, []))
        cover = selected_cover_path(export.id)
        unique_accounts = set()
        for target in dict.fromkeys(targets):
            dest = channels.get(target)
            if dest is None:
                raise HTTPException(
                    409, "A selected account is disconnected. Update the clip destinations."
                )
            platform = dest["platform"]
            identity = (platform, dest.get("external", dest["id"]))
            if identity in unique_accounts:
                raise HTTPException(
                    422, f"{dest['label']} was selected twice through different profiles"
                )
            if platform == "x" and any(p == "x" for p, _ in unique_accounts):
                raise HTTPException(
                    422,
                    (
                        "Choose one X account for this clip. X restricts duplicate automated "
                        "posts across "
                        "accounts."
                    ),
                )
            unique_accounts.add(identity)
            options = draft.options.get(target, {})
            if platform.startswith("instagram") and "collaborators" in options:
                options = {
                    **options,
                    "collaborators": [
                        h.strip()
                        for h in options["collaborators"]
                        if isinstance(h, str) and h.strip()
                    ],
                }
            metadata = compose(
                platform,
                str(m.get("title") or clip.title),
                str(m.get("description") or clip.title),
                m.get("tags") or [],
                str(m.get("hashtags", draft.hashtags)),
                credited,
            )
            if platform == "youtube":
                if (
                    options.get("privacy") not in {"private", "public", "unlisted"}
                    or type(options.get("made_for_kids")) is not bool
                ):
                    raise HTTPException(
                        422, "Choose YouTube visibility and audience for this channel"
                    )
                metadata.update(privacy=options["privacy"], made_for_kids=options["made_for_kids"])
            if platform == "reddit" and not str(options.get("subreddit", "")).strip():
                raise HTTPException(422, "Choose a subreddit for this Reddit account")
            if platform == "tiktok" and options.get("tiktok_mode") not in {"inbox", "review"}:
                raise HTTPException(422, "Select the TikTok delivery mode")
            if dest["connector"] == "direct":
                from .direct import validate_options

                validate_options(platform, options)
            if dest["connector"] == "postiz":
                postiz.post_settings(platform, metadata["title"], options)
            chosen_cover = cover if platform in {"reddit", "youtube"} else None
            if platform == "reddit" and not chosen_cover:
                raise HTTPException(
                    422, "Select a thumbnail in the clip editor before scheduling to Reddit"
                )
            rows.append(
                {
                    "reward_id": link_for_delivery(
                        brief, platform, options, export.id, target, draft.reward_approvals
                    ),
                    "clip_id": cid,
                    "export_id": export.id,
                    "channel_idents": clip_settings(
                        dest["profile_id"], own_intro=bool(export.base_export_id)
                    ),
                    "destination_profile": dest["profile_id"],
                    "connector": dest["connector"],
                    "channel": dest["id"],
                    "platform": platform,
                    "label": dest["label"],
                    "due": (
                        start + timedelta(minutes=0 if draft.immediate else index * draft.interval)
                    ).isoformat(),
                    "metadata": metadata,
                    "options": options,
                    "cover": str(chosen_cover) if chosen_cover else None,
                    "cover_hash": hashlib.sha256(chosen_cover.read_bytes()).hexdigest()
                    if chosen_cover
                    else None,
                }
            )
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    return rows, digest


@router.post("/preview")
def preview(pid: str, draft: Draft):
    from .vault import warnings

    rows, digest = build_plan(pid, draft)
    return {
        "duplicates": warnings(draft.ids),
        "digest": digest,
        "deliveries": [
            {k: v for k, v in r.items() if k not in {"cover", "cover_hash"}} for r in rows
        ],
    }


class Schedule(BaseModel):
    draft: Draft
    digest: str


@router.post("/schedule")
def schedule(pid: str, body: Schedule):
    return commit_schedule(pid, body, origin="manual")


def commit_schedule(pid, body, *, origin):
    rows, digest = build_plan(pid, body.draft)
    if digest != body.digest:
        raise HTTPException(
            409, "The destination, export, cover or credits changed. Preview again."
        )
    now = datetime.now(UTC)
    if datetime.fromisoformat(rows[0]["due"]) < now - timedelta(minutes=5):
        raise HTTPException(422, "Choose a future first release time")
    added = 0
    with connection() as db:
        for r in rows:
            if origin == "monitor" and r["platform"] not in {"dropbox", "drive"}:
                from .vault import check_monitor_destination

                check_monitor_destination(db, r)
            fields = [
                pid,
                r["destination_profile"],
                r["connector"],
                r["channel"],
                r["platform"],
                r["label"],
                r["export_id"],
                r["due"],
            ]
            payload = json.dumps(
                {
                    "origin": origin,
                    "channel_idents": r.get("channel_idents", {}),
                    **{
                        k: r[k]
                        for k in (
                            "clip_id",
                            "metadata",
                            "options",
                            "cover",
                            "cover_hash",
                            "reward_id",
                        )
                    },
                }
            )
            # Deduplicate repeated clicks and retries. Cancelled rows can be explicitly rescheduled.
            added += db.execute(
                """INSERT INTO studio_deliveries
                (id,profile_id,destination_profile,connector,channel,platform,label,export_id,due,payload,status)
                VALUES(?,?,?,?,?,?,?,?,?,?,'queued')
                ON CONFLICT(destination_profile,connector,channel,export_id,due) DO UPDATE SET
                id=excluded.id,profile_id=excluded.profile_id,payload=excluded.payload,status='queued',detail=''
                WHERE studio_deliveries.status='cancelled'""",
                (new_id(), *fields, payload),
            ).rowcount
    return {"added": added, "total": len(rows)}


@router.get("/deliveries")
def history(pid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        rows = db.execute(
            (
                "SELECT * FROM studio_deliveries WHERE profile_id=? ORDER BY due DESC,"
                "rowid DESC LIMIT "
                "500"
            ),
            (pid,),
        )
        return [
            {
                **{
                    k: r[k]
                    for k in (
                        "id",
                        "label",
                        "platform",
                        "due",
                        "status",
                        "url",
                        "remote_id",
                        "detail",
                        "export_id",
                        "connector",
                        "destination_profile",
                        "channel",
                    )
                },
                "title": json.loads(r["payload"])["metadata"]["title"],
                "caption": json.loads(r["payload"])["metadata"].get("description")
                if r["platform"] == "tiktok"
                else None,
            }
            for r in rows
        ]


@router.post("/deliveries/{jid}/cancel")
def cancel(pid: str, jid: str):
    with connection() as db:
        updated = db.execute(
            (
                "UPDATE studio_deliveries SET status='cancelled' WHERE profile_id=? "
                "AND id=? AND status IN ('queued',"
                "'approval_hold')"
            ),
            (pid, jid),
        ).rowcount
    if not updated:
        raise HTTPException(409, "Only a waiting delivery can be cancelled")
    return {"status": "cancelled"}


@router.post("/deliveries/{jid}/release")
def release_approval_hold(pid: str, jid: str):
    from .applications import check

    with connection() as db:
        row = db.execute(
            (
                "SELECT * FROM studio_deliveries WHERE id=? AND profile_id=? AND "
                "status='approval_hold'"
            ),
            (jid, pid),
        ).fetchone()
    if not row:
        raise HTTPException(409, "Choose a delivery held for campaign approval.")
    data = json.loads(row["payload"])
    check(data["reward_id"], f"{row['destination_profile']}:{row['connector']}:{row['channel']}")
    with connection() as db:
        changed = db.execute(
            (
                "UPDATE studio_deliveries SET status='queued',detail='' WHERE id=? AND "
                "profile_id=? AND status='approval_hold' AND remote_id IS "
                "NULL"
            ),
            (jid, pid),
        ).rowcount
    if not changed:
        raise HTTPException(409, "This delivery has already changed. Refresh the queue.")
    return {"status": "queued"}


@router.post("/deliveries/{jid}/refresh")
def refresh(pid: str, jid: str):
    from . import social

    with connection() as db:
        row = db.execute(
            "SELECT * FROM studio_deliveries WHERE profile_id=? AND id=?", (pid, jid)
        ).fetchone()
    if not row or not row["remote_id"]:
        raise HTTPException(409, "This delivery has no provider receipt")
    if row["connector"] == "direct":
        from . import direct

        receipt = direct.receipt(row["destination_profile"], row["channel"], row["remote_id"])
    elif row["connector"] == "postiz":
        receipt = social.receipt_status(row["destination_profile"], row["remote_id"])
    else:
        raise HTTPException(409, "This delivery has no pending provider receipt")
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET status=?,url=COALESCE(?,url),detail=? WHERE id=?",
            (receipt["status"], receipt.get("url"), receipt.get("warning") or "", jid),
        )
        if (
            receipt["status"] == "published"
            and json.loads(row["payload"]).get("reward_id")
            and (receipt.get("url") or row["url"])
        ):
            from .applications import observe

            observe(db, jid, datetime.now(UTC))
    return receipt


@router.post("/deliveries/{jid}/cover")
def retry_cover(pid: str, jid: str):
    from . import google

    with connection() as db:
        row = db.execute(
            "SELECT * FROM studio_deliveries WHERE profile_id=? AND id=?", (pid, jid)
        ).fetchone()
    if not row or row["platform"] != "youtube" or not row["remote_id"]:
        raise HTTPException(409, "Select an uploaded YouTube video")
    google.retry_cover(
        row["destination_profile"], row["channel"], row["remote_id"], row["export_id"]
    )
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET detail=? WHERE id=?", ("Selected cover applied.", jid)
        )
    return {"attached": True}


def run_one():
    from . import google, social

    now = datetime.now(UTC)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE studio_deliveries SET status='check_account',
                    detail='Upload interrupted. Check the destination before scheduling again.'
                    WHERE status='sending' AND last_attempt<?""",
            ((now - timedelta(hours=3)).isoformat(),),
        )
        from .monitor_delivery import hold_due

        hold_due(db, now)
        row = db.execute(
            (
                "SELECT * FROM studio_deliveries WHERE status='queued' AND due<=? "
                "ORDER BY due,rowid LIMIT "
                "1"
            ),
            (now.isoformat(),),
        ).fetchone()
        if not row:
            return False
        db.execute(
            "UPDATE studio_deliveries SET status='sending',last_attempt=? WHERE id=?",
            (now.isoformat(), row["id"]),
        )
    payload = json.loads(row["payload"])
    status, remote, url, detail = "check_account", None, None, ""
    try:
        if payload.get("reward_id"):
            from .applications import check

            try:
                check(
                    payload["reward_id"],
                    f"{row['destination_profile']}:{row['connector']}:{row['channel']}",
                )
            except HTTPException:
                status = "approval_hold"
                raise
        _, export = current_export(payload["clip_id"], row["export_id"])
        from .podcast_brand import branded_export

        media = branded_export(
            export, pid=row["destination_profile"], plan=payload.get("channel_idents", {})
        )
        cover = Path(payload["cover"]) if payload["cover"] else None
        if cover and (
            not cover.is_file()
            or hashlib.sha256(cover.read_bytes()).hexdigest() != payload["cover_hash"]
        ):
            raise HTTPException(
                409, "The selected cover changed. Preview and schedule this export again."
            )
        pid, channel = row["destination_profile"], row["channel"]
        if row["connector"] == "google":
            result = google.deliver(pid, channel, media, payload["metadata"], cover)
            status = "archived" if row["platform"] == "drive" else "uploaded"
        elif row["connector"] == "direct":
            from . import direct

            result = direct.deliver(
                pid,
                channel,
                media,
                payload["metadata"],
                payload["options"],
                row["export_id"],
                cover,
            )
            status = result["status"]
        else:
            result = social.publish(
                pid, channel, media, payload["metadata"], payload["options"], thumbnail=cover
            )
            status = result.get("status", "submitted")
        remote, url, detail = result["id"], result.get("url"), result.get("warning") or ""
    except HTTPException as exc:
        detail = str(exc.detail)[:500]
    except Exception:
        log.exception("Delivery %s needs review", row["id"])
        detail = "Check the destination account and its connection before sending again."
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET status=?,remote_id=?,url=?,detail=? WHERE id=?",
            (status, remote, url, detail, row["id"]),
        )
        if status == "published" and payload.get("reward_id") and url:
            from .applications import observe

            observe(db, row["id"], datetime.now(UTC))
    return True


async def deliver_due():
    # Ambiguous attempts are never silently repeated after restart.
    while True:
        try:
            if await asyncio.to_thread(run_one):
                continue
        except Exception:
            log.exception("Could not poll the local publishing queue")
        try:
            from .google import retry_due_cover

            await asyncio.to_thread(retry_due_cover)
        except Exception:
            log.exception("Could not check pending YouTube covers")
        await asyncio.sleep(5)
