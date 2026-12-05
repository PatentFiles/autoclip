"""Opt-in desktop channel scanning, a durable clip vault, and release planning."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import config
from ..db import connection, store
from ..db.models import Job, new_id
from ..jobs.queue import queue
from . import channel_catalog as catalog
from . import deliveries, publishing, studio
from .channel_catalog import router

log = logging.getLogger(__name__)


class Policy(BaseModel):
    enabled: bool = False
    channels: list[str] = Field(default_factory=list)
    history: bool = True
    scan_minutes: int = Field(default=15, ge=1, le=1440)
    source_limit: int = Field(default=3, ge=1, le=200)
    cadence: Literal["arrivals", "hourly", "times"] = "arrivals"
    clip_times: list[str] = Field(default_factory=lambda: ["07:00"])
    highlight_mode: Literal["speech", "visual"] = "speech"
    captions_enabled: bool | None = None
    clips_per_source: int = Field(default=5, ge=1, le=50)
    vault_target: int = Field(default=50, ge=1, le=2000)
    timezone: str = "America/Phoenix"
    publish: bool = False
    release_times: list[str] = Field(
        default_factory=lambda: ["07:00", "10:00", "13:00", "16:00", "19:00"]
    )
    destinations: list[str] = Field(default_factory=list)
    options: dict[str, dict] = Field(default_factory=dict)
    archive: str = ""
    hashtags: str = Field(default="", max_length=500)
    reward_id: str = Field(default="", max_length=200)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, v):
        try:
            ZoneInfo(v)
        except (ValueError, ZoneInfoNotFoundError) as e:
            raise ValueError("Enter an IANA time zone.") from e
        return v

    @field_validator("clip_times", "release_times")
    @classmethod
    def valid_times(cls, values):
        for value in values:
            if (
                len(value) != 5
                or not value[0:2].isdigit()
                or value[2] != ":"
                or not value[3:].isdigit()
                or int(value[:2]) >= 24
                or int(value[3:]) >= 60
            ):
                raise ValueError("Enter times in 24-hour HH:MM format.")
        return sorted(set(values))

    @model_validator(mode="after")
    def validate_policy(self):
        self.channels = list(dict.fromkeys(self.channels))
        self.destinations = list(dict.fromkeys(self.destinations))
        if self.enabled and not self.channels:
            raise ValueError("Choose at least one saved source channel.")
        if self.cadence == "times" and not self.clip_times:
            raise ValueError("Choose at least one clipping time.")
        if self.publish and (not self.release_times or not self.destinations):
            raise ValueError("Choose posting times and destinations.")
        return self


def rule(pid):
    with connection() as db:
        row = db.execute("SELECT * FROM youtube_rules WHERE profile_id=?", (pid,)).fetchone()
    return (Policy.model_validate_json(row["config"]), dict(row)) if row else (Policy(), {})


STOCK = (
    "FROM youtube_candidates i JOIN jobs j ON j.id=i.job_id JOIN clips c "
    "ON c.job_id=j.id\n JOIN exports e ON e.id=(SELECT ex.id FROM exports "
    "ex WHERE ex.clip_id=c.id AND ex.base_export_id IS NULL ORDER BY "
    "ex.created_at DESC, ex.rowid DESC LIMIT 1)\n WHERE i.profile_id=? AND "
    "j.status='done' AND c.status!='discarded'\n AND NOT EXISTS(SELECT 1 "
    "FROM archived_jobs a WHERE "
    "a.job_id=j.id)"
)


def stock(pid):
    with connection() as db:
        rows = db.execute(
            "SELECT c.id clip_id,c.title,c.score,e.id export_id,e.path,j.id job_id "
            + STOCK
            + " ORDER BY j.created_at,c.rank,c.id",
            (pid,),
        ).fetchall()
    return [dict(r) for r in rows if Path(r["path"]).is_file()]


def vault(pid):
    exports = stock(pid)
    with connection() as db:
        planned = {
            r[0] for r in db.execute("SELECT clip_id FROM youtube_slots WHERE profile_id=?", (pid,))
        }
        # Upcoming posts are still unpublished stock, even after being reserved for a time.
        upcoming = {
            r[0]
            for r in db.execute(
                (
                    "SELECT s.clip_id FROM youtube_slots s WHERE s.profile_id=? AND (\n    "
                    "        s.state='pending' OR EXISTS(SELECT 1 FROM studio_deliveries d "
                    "WHERE d.profile_id=s.profile_id\n            AND "
                    "d.export_id=s.export_id AND d.due=s.due AND d.status IN ('queued',"
                    "'sending')))"
                ),
                (pid,),
            )
        }
    return [e for e in exports if e["clip_id"] not in planned], len(
        [e for e in exports if e["clip_id"] not in planned or e["clip_id"] in upcoming]
    )


@router.get("/monitor")
def status(pid: str):
    studio.ensure_profile(pid)
    policy, row = rule(pid)
    available, total = vault(pid)
    with connection() as db:
        failures = [
            dict(r)
            for r in db.execute(
                (
                    "SELECT i.video_id,c.title,i.detail,i.job_id,j.error,i.state FROM "
                    "youtube_candidates i\n            JOIN youtube_catalog c "
                    "USING(profile_id,video_id) LEFT JOIN jobs j ON j.id=i.job_id\n        "
                    "    WHERE i.profile_id=? AND (i.state='failed' OR j.status='failed') "
                    "ORDER BY i.rowid DESC LIMIT "
                    "12"
                ),
                (pid,),
            )
        ]
        candidates = db.execute(
            "SELECT count(*) FROM youtube_candidates WHERE profile_id=? AND state='available'",
            (pid,),
        ).fetchone()[0]
        releases = [
            dict(r)
            for r in db.execute(
                (
                    "SELECT * FROM (SELECT s.due,s.state,s.detail,c.title,'Release' kind "
                    "FROM youtube_slots s JOIN clips c ON c.id=s.clip_id WHERE "
                    "s.profile_id=? UNION ALL SELECT a.due,a.state,a.detail,c.title,"
                    "'Archive' kind FROM youtube_archives a JOIN clips c ON c.id=a.clip_id "
                    "WHERE a.profile_id=?) ORDER BY state IN ('blocked','missed') DESC,due "
                    "DESC LIMIT "
                    "30"
                ),
                (pid, pid),
            )
        ]
    return {
        "policy": policy,
        "vault": total,
        "available": len(available),
        "sources": candidates,
        "detail": row.get("detail", ""),
        "next_scan": row.get("next_scan", 0),
        "failures": failures,
        "releases": releases,
    }


@router.put("/monitor")
def save_policy(pid: str, body: Policy):
    studio.ensure_profile(pid)
    known = {r["id"] for r in catalog.saved(pid)}
    if set(body.channels) - known:
        raise HTTPException(422, "One of the source channels was removed. Reload the page.")
    from .rewards import get_campaign, link_for_delivery

    brief = get_campaign(pid, body.reward_id) if body.reward_id and body.publish else None
    if brief and brief["approval"]:
        raise HTTPException(
            422,
            (
                "This campaign requires draft approval per video. Build the vault here "
                "and approve releases in Upload "
                "queue."
            ),
        )
    connections = {d["key"]: d for d in studio.destinations(pid)}
    for target in ([*body.destinations] if body.publish else []) + (
        [body.archive] if body.archive else []
    ):
        if target not in connections:
            raise HTTPException(409, "A selected destination is disconnected.")
        dest = connections[target]
        opts = body.options.get(target, {})
        if brief and target in body.destinations:
            link_for_delivery(brief, dest["platform"], opts, "", target, [])
        if dest["platform"] == "youtube" and (
            opts.get("privacy") not in {"private", "unlisted", "public"}
            or type(opts.get("made_for_kids")) is not bool
        ):
            raise HTTPException(422, "Choose YouTube visibility and audience.")
        if dest["platform"] == "tiktok" and opts.get("tiktok_mode") not in {"inbox", "review"}:
            raise HTTPException(422, "Choose TikTok inbox or draft review.")
        if dest["platform"] == "reddit" and not opts.get("subreddit"):
            raise HTTPException(
                422,
                "Choose a subreddit in Upload queue, save the draft, then load its options here.",
            )
    if body.archive and connections[body.archive]["platform"] not in {"drive", "dropbox"}:
        raise HTTPException(422, "Choose a Drive or Dropbox account for the vault.")
    if body.archive in body.destinations:
        raise HTTPException(422, "The archive destination is already selected for publishing.")
    old, existing = rule(pid)
    with connection() as db:
        if existing and old.history != body.history:
            db.execute("DELETE FROM youtube_watch WHERE profile_id=?", (pid,))
            if not body.history:
                db.execute(
                    (
                        "UPDATE youtube_candidates SET state='baseline' WHERE profile_id=? AND "
                        "state='available'"
                    ),
                    (pid,),
                )
            else:
                db.execute(
                    (
                        "UPDATE youtube_candidates SET state='available' WHERE profile_id=? "
                        "AND state='baseline'"
                    ),
                    (pid,),
                )
        db.execute(
            """INSERT INTO youtube_rules(profile_id,config) VALUES(?,?) ON CONFLICT(profile_id)
            DO UPDATE SET config=excluded.config,next_scan=0,detail=''""",
            (pid, body.model_dump_json()),
        )
    return status(pid)


@router.post("/monitor/scan")
def request_scan(pid: str):
    studio.ensure_profile(pid)
    if not rule(pid)[0].enabled:
        raise HTTPException(409, "Enable and save this monitor first.")
    with connection() as db:
        db.execute("UPDATE youtube_rules SET next_scan=0 WHERE profile_id=?", (pid,))
    return {"requested": True}


@router.post("/monitor/retry/{vid}")
def retry_source(pid: str, vid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        changed = db.execute(
            (
                "UPDATE youtube_candidates SET state='available',detail='',"
                "claimed_day='' WHERE profile_id=? AND video_id=? AND "
                "state='failed'"
            ),
            (pid, vid),
        ).rowcount
        if not changed:
            raise HTTPException(
                409, "Use Retry on the project page for a failed highlight or render job."
            )
    return status(pid)


@router.post("/monitor/replan-missed")
def replan_missed(pid: str):
    from . import monitor_delivery

    return monitor_delivery.replan(pid)


@router.post("/monitor/replan")
def replan(pid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        for table in ("youtube_slots", "youtube_archives"):
            db.execute(f"DELETE FROM {table} WHERE profile_id=? AND state='blocked'", (pid,))
    return status(pid)


def note(pid, message):
    with connection() as db:
        db.execute(
            "UPDATE youtube_rules SET detail=? WHERE profile_id=?", (str(message)[:900], pid)
        )


def remember(pid, cid, videos):
    with connection() as db:
        db.executemany(
            (
                "INSERT OR IGNORE INTO youtube_candidates(profile_id,video_id,"
                "channel_id,published,job_id)\n            VALUES(?,?,?,?,"
                "?)"
            ),
            ((pid, v["id"], cid, v["published"], new_id()) for v in videos),
        )


def discover(pid, policy):
    errors = []
    channels = {r["id"]: r for r in catalog.saved(pid)}
    for cid in policy.channels:
        if cid not in channels:
            continue
        try:
            with connection() as db:
                cursor = db.execute(
                    "SELECT * FROM youtube_watch WHERE profile_id=? AND channel_id=?", (pid, cid)
                ).fetchone()
            page = catalog.fetch_page(pid, channels[cid])
            first = page["items"]
            if not first and not page["next_page_token"]:
                continue
            if cursor or policy.history:
                target = cursor["head"] if cursor else ""
                # If the app was closed, walk until the last seen upload so bursts aren't missed.
                # A missing/private anchor stops at a previously discovered item.
                records = first
                paging = page["next_page_token"]
                while True:
                    boundary = next((i for i, v in enumerate(records) if v["id"] == target), None)
                    remember(pid, cid, records if boundary is None else records[:boundary])
                    if not target or boundary is not None or not paging:
                        break
                    with connection() as db:
                        old = db.execute(
                            (
                                "SELECT published FROM youtube_catalog WHERE profile_id=? AND "
                                "video_id=?"
                            ),
                            (pid, target),
                        ).fetchone()
                    if (
                        old
                        and old[0]
                        and records
                        and records[-1]["published"]
                        and records[-1]["published"] <= old[0]
                    ):
                        break
                    batch = catalog.fetch_page(pid, channels[cid], paging)
                    records = batch["items"]
                    paging = batch["next_page_token"]
            tail = cursor["back_token"] if cursor else page["next_page_token"]
            if cursor and policy.history and tail:
                with connection() as db:
                    available = db.execute(
                        (
                            "SELECT count(*) FROM youtube_candidates WHERE profile_id=? AND "
                            "channel_id=? AND state='available'"
                        ),
                        (pid, cid),
                    ).fetchone()[0]
                if available < policy.source_limit:
                    older = catalog.fetch_page(pid, channels[cid], tail)
                    remember(pid, cid, older["items"])
                    tail = older["next_page_token"]
            with connection() as db:
                db.execute(
                    """INSERT INTO youtube_watch VALUES(?,?,?,?) ON CONFLICT(profile_id,channel_id)
                           DO UPDATE SET head=excluded.head,back_token=excluded.back_token""",
                    (pid, cid, first[0]["id"] if first else "", tail),
                )
        except Exception as e:
            errors.append(channels[cid]["title"] + ": " + str(getattr(e, "detail", e)))
    return "; ".join(errors)


def cadence_key(policy, now):
    local = now.astimezone(ZoneInfo(policy.timezone))
    day = local.date().isoformat()
    if policy.cadence == "arrivals":
        return day, day
    if policy.cadence == "hourly":
        return day, f"{day} {local.hour:02}:00"
    past = [t for t in policy.clip_times if t <= local.strftime("%H:%M")]
    return day, (day + " " + past[-1]) if past else ""


def claim(pid, policy, now):
    day, slot = cadence_key(policy, now)
    if not slot:
        return None
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        used = db.execute(
            (
                "SELECT claimed_day FROM youtube_candidates WHERE profile_id=? AND "
                "substr(claimed_day,1,"
                "10)=?"
            ),
            (pid, day),
        ).fetchall()
        if len(used) >= policy.source_limit or (
            policy.cadence != "arrivals" and any(r[0] == slot for r in used)
        ):
            return None
        allowed = ",".join("?" for _ in policy.channels)
        row = db.execute(
            (
                "SELECT i.* FROM youtube_candidates i JOIN youtube_channels c "
                "USING(profile_id,channel_id)\n"
                "            WHERE i.profile_id=? AND i.state='available' "
                f"AND i.channel_id IN ({allowed})\n"
                "            ORDER BY i.published DESC,i.rowid LIMIT 1"
            ),
            (pid, *policy.channels),
        ).fetchone()
        if row:
            db.execute(
                (
                    "UPDATE youtube_candidates SET state='importing',claimed_day=?,"
                    "attempts=attempts+1 WHERE profile_id=? AND "
                    "video_id=?"
                ),
                (slot, pid, row["video_id"]),
            )
        return dict(row) if row else None


def source_for(pid, item):
    # A previous process may have committed the import immediately before shutdown.
    with connection() as db:
        rows = db.execute(
            """SELECT s.id,s.path FROM youtube_source_items y JOIN sources s ON s.id=y.source_id
            WHERE y.profile_id=? AND y.video_id=? AND y.position=0 AND NOT EXISTS(
             SELECT 1 FROM youtube_source_items y2 WHERE y2.source_id=y.source_id AND y2.position>0)
            ORDER BY y.rowid DESC""",
            (pid, item["video_id"]),
        ).fetchall()
    for row in rows:
        if Path(row["path"]).is_file():
            return store.get_source(row["id"])
    return catalog.import_selection(pid, [item["video_id"]])


def update_item(pid, vid, state, detail="", source=None):
    with connection() as db:
        db.execute(
            (
                "UPDATE youtube_candidates SET state=?,detail=?,source_id=coalesce(?,"
                "source_id) WHERE profile_id=? AND "
                "video_id=?"
            ),
            (state, str(detail)[:850], source, pid, vid),
        )


async def produce(pid, policy, now, remaining):
    from ..providers.readiness import ensure_highlight_provider

    day, slot = cadence_key(policy, now)
    with connection() as db:
        timestamps = [
            r[0]
            for r in db.execute(
                (
                    "SELECT claimed_day FROM youtube_candidates WHERE profile_id=? AND "
                    "substr(claimed_day,1,"
                    "10)=?"
                ),
                (pid, day),
            )
        ]
    if (
        not slot
        or len(timestamps) >= policy.source_limit
        or (policy.cadence != "arrivals" and slot in timestamps)
    ):
        return
    used_settings = config.load().model_copy(deep=True)
    used_settings.clips.max_clips = min(policy.clips_per_source, remaining)
    used_settings.clips.highlight_mode = policy.highlight_mode
    if policy.captions_enabled is False:
        used_settings.export.caption_style = "none"
    elif policy.captions_enabled and used_settings.export.caption_style == "none":
        used_settings.export.caption_style = "bold_pop"
    if policy.highlight_mode == "speech":
        await ensure_highlight_provider(used_settings)
    item = claim(pid, policy, now)
    if not item:
        return
    try:
        source = await asyncio.to_thread(source_for, pid, item)
        current = rule(pid)[0]
        if not current.enabled or item["channel_id"] not in current.channels:
            update_item(pid, item["video_id"], "available", source=source.id)
            return
        # Stable persisted job identity bridges an interrupted insert/claim handoff.
        if not store.get_job(item["job_id"]):
            store.create_job(
                Job(
                    item["job_id"],
                    source.id,
                    provider=used_settings.active_provider,
                    settings=used_settings.model_dump(mode="json"),
                )
            )
        update_item(pid, item["video_id"], "queued", source=source.id)
        queue.notify()
    except Exception as exc:
        update_item(pid, item["video_id"], "failed", getattr(exc, "detail", str(exc)))
        raise


def release_slots(policy, now):
    zone = ZoneInfo(policy.timezone)
    today = now.astimezone(zone).date()
    for date in (today, today + timedelta(days=1)):
        for clock in policy.release_times:
            naive = datetime.fromisoformat(date.isoformat() + "T" + clock)
            instant = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
            if instant.astimezone(zone).replace(tzinfo=None) != naive:
                continue
            if now + timedelta(seconds=15) <= instant <= now + timedelta(hours=24):
                yield naive, instant


def make_draft(policy, record, local, targets, archive=False):
    cid = record["clip_id"]
    fields = {
        "ids": [cid],
        "exports": {cid: record["export_id"]},
        "assignments": {cid: targets},
        "first": local.isoformat(),
        "timezone": "UTC" if archive else policy.timezone,
        "options": policy.options,
        "hashtags": policy.hashtags,
    }
    if not archive:
        # Reuse the highlight analysis so unattended slots get substantive copy without
        # a second model call. The normal planner still applies each account's limits.
        clip = store.get_clip(cid)
        if clip:
            job = store.get_job(clip.job_id)
            source = store.get_source(job.source_id) if job else None
            channel = (source.channel or "").strip() if source else ""
            body = (clip.hook or clip.title).strip()
            if channel:
                body = f"{body} From {channel}." if body else f"From {channel}."
            tags = ([channel] if channel else []) + [
                word.strip("#") for word in policy.hashtags.split() if word.startswith("#")
            ]
            fields["metadata"] = {cid: {"title": clip.title, "description": body, "tags": tags}}
    if policy.reward_id and not archive:
        fields["reward_id"] = policy.reward_id
    return publishing.Draft(**fields)


def dispatch(pid, table, record, stamp, draft):
    if table not in {"youtube_slots", "youtube_archives"}:
        raise ValueError("Unknown outbox table.")
    with connection() as db:
        db.execute(
            (
                f"INSERT OR IGNORE INTO {table}(profile_id,due,clip_id,export_id,draft) "
                "VALUES(?,?,?,?,?)"
            ),
            (pid, stamp, record["clip_id"], record["export_id"], draft.model_dump_json()),
        )
        pending = db.execute(
            f"SELECT * FROM {table} WHERE profile_id=? AND clip_id=?", (pid, record["clip_id"])
        ).fetchone()
    if not pending or pending["state"] != "pending":
        return
    from .monitor_delivery import GRACE, HELD, REPLANNING

    if (
        table == "youtube_slots"
        and datetime.fromisoformat(pending["due"]) < datetime.now(UTC) - GRACE
    ):
        with connection() as db:
            db.execute(
                (
                    "UPDATE youtube_slots SET state='missed',detail=? WHERE profile_id=? "
                    "AND due=? AND state='pending'"
                ),
                (HELD, pid, pending["due"]),
            )
        return
    retained = publishing.Draft.model_validate_json(pending["draft"])
    # Idempotent outbox commit; recovery can find a successfully scheduled release after restart.
    with connection() as db:
        existing = {
            ":".join(r)
            for r in db.execute(
                (
                    "SELECT destination_profile,connector,channel FROM studio_deliveries "
                    "WHERE profile_id=? AND due=? AND "
                    "export_id=?"
                ),
                (pid, pending["due"], pending["export_id"]),
            )
        }
        exists = set(retained.assignments[pending["clip_id"]]).issubset(existing)
    try:
        if not exists:
            _, digest = deliveries.build_plan(pid, retained)
            deliveries.commit_schedule(
                pid,
                deliveries.Schedule(draft=retained, digest=digest),
                origin="monitor" if table == "youtube_slots" else "archive",
            )
        state, detail = "scheduled", ""
    except Exception as exc:
        # A partially delivered slot may only ever replan its remaining destinations.
        # Preserve that narrowed reservation even when configuration or an export needs repair.
        state = "missed" if pending["detail"] == REPLANNING else "blocked"
        detail = str(getattr(exc, "detail", exc))[:800]
    with connection() as db:
        db.execute(
            (
                f"UPDATE {table} SET state=?,detail=? WHERE profile_id=? "
                "AND clip_id=? AND state='pending'"
            ),
            (state, detail, pid, pending["clip_id"]),
        )


def plan_releases(pid, policy, now):
    if not policy.enabled:
        return
    # Finish incomplete commits first. Never dispatch a plan after its destination was removed.
    for table, targets in [
        ("youtube_slots", policy.destinations if policy.publish else []),
        ("youtube_archives", [policy.archive] if policy.archive else []),
    ]:
        if not targets:
            continue
        with connection() as db:
            pending = db.execute(
                f"SELECT * FROM {table} WHERE profile_id=? AND state='pending'", (pid,)
            ).fetchall()
        for record in pending:
            draft = publishing.Draft.model_validate_json(record["draft"])
            if set(draft.assignments[record["clip_id"]]).issubset(targets):
                dispatch(pid, table, dict(record), record["due"], draft)
    if policy.archive:
        with connection() as db:
            archive_blocked = db.execute(
                "SELECT 1 FROM youtube_archives WHERE profile_id=? AND state='blocked' LIMIT 1",
                (pid,),
            ).fetchone()
            done = {
                r[0]
                for r in db.execute(
                    "SELECT clip_id FROM youtube_archives WHERE profile_id=?", (pid,)
                )
            }
        local = (now + timedelta(seconds=30)).astimezone(UTC).replace(tzinfo=None, microsecond=0)
        for r in stock(pid):
            if not archive_blocked and r["clip_id"] not in done:
                draft = make_draft(policy, r, local, [policy.archive], True)
                dispatch(pid, "youtube_archives", r, local.replace(tzinfo=UTC).isoformat(), draft)
                with connection() as db:
                    if db.execute(
                        (
                            "SELECT 1 FROM youtube_archives WHERE profile_id=? AND clip_id=? AND "
                            "state='blocked'"
                        ),
                        (pid, r["clip_id"]),
                    ).fetchone():
                        break
    if not policy.publish:
        return
    with connection() as db:
        if db.execute(
            "SELECT 1 FROM youtube_slots WHERE profile_id=? AND state='blocked' LIMIT 1", (pid,)
        ).fetchone():
            return
    available, _ = vault(pid)
    with connection() as db:
        reserved = {
            r[0] for r in db.execute("SELECT due FROM youtube_slots WHERE profile_id=?", (pid,))
        }
    for local, instant in release_slots(policy, now):
        if not available:
            break
        if instant.isoformat() in reserved:
            continue
        record = available.pop(0)
        dispatch(
            pid,
            "youtube_slots",
            record,
            instant.isoformat(),
            make_draft(policy, record, local, policy.destinations),
        )
        # A required platform setting needs attention. Leave remaining stock in the vault.
        with connection() as db:
            state = db.execute(
                "SELECT state FROM youtube_slots WHERE profile_id=? AND due=?",
                (pid, instant.isoformat()),
            ).fetchone()
        if state and state[0] == "blocked":
            break


def init():
    catalog.init_tables()
    with connection() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS youtube_archives(\n            profile_id "
            "TEXT NOT NULL,due TEXT NOT NULL,clip_id TEXT NOT NULL,export_id TEXT "
            "NOT NULL,\n            draft TEXT NOT NULL,state TEXT NOT NULL "
            "DEFAULT 'pending',detail TEXT NOT NULL DEFAULT '',\n            "
            "PRIMARY KEY(profile_id,"
            "clip_id))"
        )


def recover():
    with connection() as db:
        db.execute(
            "UPDATE youtube_candidates SET state=CASE WHEN EXISTS(SELECT 1 FROM "
            "jobs j WHERE j.id=youtube_candidates.job_id)\n                   THEN "
            "'queued' ELSE 'available' END,claimed_day=CASE WHEN EXISTS(SELECT 1 "
            "FROM jobs j WHERE j.id=youtube_candidates.job_id)\n                   "
            "THEN claimed_day ELSE '' END WHERE "
            "state='importing'"
        )


async def tick(pid, now):
    policy, record = rule(pid)
    if not policy.enabled:
        return
    await asyncio.to_thread(plan_releases, pid, policy, now)
    if record.get("next_scan", 0) <= now.timestamp():
        with connection() as db:
            db.execute(
                "UPDATE youtube_rules SET next_scan=? WHERE profile_id=?",
                (now.timestamp() + policy.scan_minutes * 60, pid),
            )
        note(pid, await asyncio.to_thread(discover, pid, policy))
    current = rule(pid)[0]
    if not current.enabled:
        return
    _, total = vault(pid)
    with connection() as db:
        active = db.execute(
            (
                "SELECT count(*) FROM jobs j JOIN youtube_candidates i ON "
                "i.job_id=j.id WHERE i.profile_id=? AND j.status IN ('queued',"
                "'running')"
            ),
            (pid,),
        ).fetchone()[0]
        pending = db.execute(
            "SELECT 1 FROM youtube_candidates WHERE profile_id=? AND state='available' LIMIT 1",
            (pid,),
        ).fetchone()
    if not active and pending and total < current.vault_target:
        await produce(pid, current, datetime.now(UTC), current.vault_target - total)


async def run():
    recover()
    outstanding = {}
    retry_at = {}

    async def once(pid):
        try:
            await tick(pid, datetime.now(UTC))
        except Exception as exc:
            note(pid, getattr(exc, "detail", str(exc)))
            retry_at[pid] = asyncio.get_running_loop().time() + 60

    try:
        while True:
            with connection() as db:
                pids = [r[0] for r in db.execute("SELECT profile_id FROM youtube_rules")]
            for pid in pids:
                if (
                    pid not in outstanding or outstanding[pid].done()
                ) and asyncio.get_running_loop().time() >= retry_at.get(pid, 0):
                    outstanding[pid] = asyncio.create_task(once(pid))
            await asyncio.sleep(15)
    finally:
        for task in outstanding.values():
            task.cancel()
        await asyncio.gather(*outstanding.values(), return_exceptions=True)
