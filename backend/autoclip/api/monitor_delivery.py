"""Monitor timing policy for the local outbox and explicit recovery of missed posts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException

from ..db import connection
from . import publishing

GRACE = timedelta(minutes=5)
REPLANNING = "Replanning previously held recipients."
HELD = "AutoClip missed this automatic release time. Review it in Channel monitoring."


def hold_due(db, now):
    """Run in the same write transaction as the next delivery claim, including legacy rows."""
    current = now.isoformat()
    if (
        not db.execute(
            "SELECT 1 FROM studio_deliveries WHERE status='queued' AND due<=? LIMIT 1", (current,)
        ).fetchone()
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='youtube_slots'"
        ).fetchone()
    ):
        return
    # Several closely-spaced releases may all be inside the grace period after waking.
    # Only the most recent slot for an artist can catch up; its selected platforms stay together.
    rows = db.execute(
        """SELECT d.id,d.profile_id,d.due FROM studio_deliveries d
        JOIN youtube_slots s ON s.profile_id=d.profile_id
          AND s.export_id=d.export_id AND s.due=d.due
        WHERE d.status='queued' AND d.due<=? AND (
          d.due < ? OR EXISTS(SELECT 1 FROM youtube_slots newer WHERE newer.profile_id=s.profile_id
            AND newer.due>s.due AND newer.due<=?
            AND newer.state IN ('pending','scheduled','missed')))
        AND json_extract(d.payload,'$.clip_id')=s.clip_id AND (
          json_extract(d.payload,'$.origin')='monitor' OR (
          json_extract(d.payload,'$.origin') IS NULL AND EXISTS(
            SELECT 1 FROM json_each(s.draft,'$.assignments') clip,
            json_each(clip.value) dest WHERE clip.key=s.clip_id
            AND dest.value=d.destination_profile||':'||d.connector||':'||d.channel)))""",
        (current, (now - GRACE).isoformat(), current),
    ).fetchall()
    if rows:
        db.executemany(
            "UPDATE studio_deliveries SET status='missed_slot',detail=? WHERE id=?",
            [(HELD, r["id"]) for r in rows],
        )
        db.executemany(
            "UPDATE youtube_slots SET state='missed',detail=? WHERE profile_id=? AND due=?",
            [(HELD, p, due) for p, due in {(r["profile_id"], r["due"]) for r in rows}],
        )


def _future_slots(policy, now, occupied):
    from . import channel_monitor

    # Most installations fill the next 24 hours. Continue to the following weeks for a free
    # configured time rather than pushing a laptop's entire backlog into this afternoon.
    for day in range(31):
        for local, instant in channel_monitor.release_slots(policy, now + timedelta(days=day)):
            stamp = instant.isoformat()
            if stamp not in occupied:
                occupied.add(stamp)
                yield local, stamp


def replan(pid):
    """Move unsent targets to distinct future slots, retaining the previous delivery history."""
    from . import channel_monitor, studio

    studio.ensure_profile(pid)
    policy, _ = channel_monitor.rule(pid)
    if not (policy.enabled and policy.publish):
        raise HTTPException(409, "Enable automatic publishing and save your release times first.")
    now = datetime.now(UTC)
    moved = []
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        hold_due(db, now)
        occupied = {
            r[0] for r in db.execute("SELECT due FROM youtube_slots WHERE profile_id=?", (pid,))
        }
        slots = _future_slots(policy, now, occupied)
        previous = db.execute(
            "SELECT * FROM youtube_slots WHERE profile_id=? AND state='missed' ORDER BY due", (pid,)
        ).fetchall()
        for s in previous:
            draft = publishing.Draft.model_validate_json(s["draft"])
            original = draft.assignments.get(s["clip_id"], [])
            deliveries = db.execute(
                """SELECT id,status,destination_profile,connector,channel,
                json_extract(payload,'$.origin') origin FROM studio_deliveries
                WHERE profile_id=? AND due=? AND export_id=?
                AND json_extract(payload,'$.clip_id')=?""",
                (pid, s["due"], s["export_id"], s["clip_id"]),
            ).fetchall()
            rows = {
                f"{r['destination_profile']}:{r['connector']}:{r['channel']}": r for r in deliveries
            }
            # Missing rows occur if the monitor stopped after reserving a slot and before
            # inserting its outbox. Verified, ambiguous and manually cancelled attempts stay put.
            selected = [
                k
                for k in original
                if k in policy.destinations
                and (
                    k not in rows
                    or (rows[k]["status"] == "missed_slot" and rows[k]["origin"] != "manual")
                )
            ]
            if not selected:
                db.execute(
                    "UPDATE youtube_slots SET detail=? WHERE profile_id=? AND due=?",
                    ("No remaining destination is enabled and awaiting delivery.", pid, s["due"]),
                )
                continue
            next_slot = next(slots, None)
            if not next_slot:
                break
            local, stamp = next_slot
            new = draft.model_copy(
                update={
                    "first": local.isoformat(),
                    "timezone": policy.timezone,
                    "assignments": {s["clip_id"]: selected},
                    "immediate": False,
                }
            )
            db.execute(
                """UPDATE youtube_slots SET due=?,draft=?,state='pending',detail=?
                WHERE profile_id=? AND due=?""",
                (stamp, new.model_dump_json(), REPLANNING, pid, s["due"]),
            )
            db.executemany(
                "UPDATE studio_deliveries SET status='cancelled',detail=? "
                "WHERE id=? AND status='missed_slot'",
                [
                    ("Replanned by the artist for " + stamp, rows[k]["id"])
                    for k in selected
                    if k in rows
                ],
            )
            moved.append((dict(s), stamp, new))
    # An interrupted replan leaves durable pending records for the normal monitor to finish.
    for record, stamp, draft in moved:
        channel_monitor.dispatch(pid, "youtube_slots", record, stamp, draft)
    result = channel_monitor.status(pid)
    with connection() as db:
        result["replanned"] = sum(
            bool(
                db.execute(
                    "SELECT 1 FROM youtube_slots WHERE profile_id=? AND due=? "
                    "AND state='scheduled'",
                    (pid, stamp),
                ).fetchone()
            )
            for _, stamp, _ in moved
        )
    return result
