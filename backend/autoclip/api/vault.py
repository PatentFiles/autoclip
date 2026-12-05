"""Local, incremental visual comparison of clips. Review decisions never change media."""

from __future__ import annotations

import bisect
import hashlib
import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException

from .. import paths
from ..db import connection

router = APIRouter(prefix="/api/studio/vault", tags=["clip vault"])
log = logging.getLogger(__name__)
_lock = threading.Lock()
_states = {}
_SAMPLE_TIMES = (0.07, 0.21, 0.35, 0.49, 0.63, 0.77, 0.91)
_LIBRARY = """SELECT c.id,c.job_id,c.title,c.start_s,c.end_s,s.id AS source_id,
    s.path AS source_path,s.title AS project,s.has_video,c.created_at,
    (SELECT path FROM exports e WHERE e.clip_id=c.id AND e.base_export_id IS NULL
     ORDER BY e.created_at DESC,e.rowid DESC LIMIT 1) AS master
    FROM clips c JOIN jobs j ON j.id=c.job_id JOIN sources s ON s.id=j.source_id
    WHERE j.status='done' AND c.status!='discarded'
    AND NOT EXISTS(SELECT 1 FROM archived_jobs a WHERE a.job_id=c.job_id)
    ORDER BY c.created_at,c.id"""


def schema(db):
    # This records completion of both halves of indexing. A crash after fingerprinting
    # a file but before comparing it must still trigger its comparisons on restart.
    db.execute("""CREATE TABLE IF NOT EXISTS vault_indexed(
        clip TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE, revision TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vault_prints(
        clip TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
        revision TEXT NOT NULL, data TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vault_pairs(
        key TEXT PRIMARY KEY, a TEXT NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
        b TEXT NOT NULL REFERENCES clips(id) ON DELETE CASCADE, evidence TEXT NOT NULL,
        hidden INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vault_scan(id INTEGER PRIMARY KEY CHECK(id=1),
        finished TEXT, total INTEGER, unreadable INTEGER)""")


def describe(r):
    source = Path(r["source_path"])
    master = Path(r["master"]) if r["master"] else None
    use_master = master is not None and master.is_file()
    file = master if use_master else source
    stat = file.stat()
    revision = hashlib.sha256(
        json.dumps(
            [3, str(file), stat.st_size, stat.st_mtime_ns, r["source_id"], r["start_s"], r["end_s"]]
        ).encode()
    ).hexdigest()
    return file, use_master, revision


def sample(file, start, duration):
    import cv2
    import imagehash
    from PIL import Image

    cap = cv2.VideoCapture(str(file))
    frames = []
    try:
        for fraction in _SAMPLE_TIMES:
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + duration * fraction) * 1000)
            ok, frame = cap.read()
            if not ok:
                frames.append(None)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # Discard the outer margin, where caption bars and watermarks vary.
            h, w = gray.shape
            roi = gray[h // 10 : h - h // 10, w // 10 : w - w // 10]
            if roi.size == 0 or roi.std() < 7:
                frames.append(None)
                continue
            frames.append(str(imagehash.phash(Image.fromarray(roi))))
    finally:
        cap.release()
    return frames


def fingerprint(row, file, master):
    duration = row["end_s"] - row["start_s"]
    digest = ""
    if master:
        with file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "duration": duration,
        "source": [row["source_id"], row["start_s"], row["end_s"]],
        "digest": digest,
        "frames": sample(file, 0 if master else row["start_s"], duration)
        if row["has_video"] and duration > 0
        else [],
    }


def evidence(a, b):
    if a["digest"] and a["digest"] == b["digest"]:
        return "Identical exported files"
    if a["source"] == b["source"]:
        return "Same source and time range"
    if abs(a["duration"] - b["duration"]) > max(0.45, min(a["duration"], b["duration"]) * 0.025):
        return None
    samples = [
        (int(x, 16), int(y, 16)) for x, y in zip(a["frames"], b["frames"], strict=False) if x and y
    ]
    near = [(x, y) for x, y in samples if (x ^ y).bit_count() <= 9]
    # A shared bumper or static slate alone is insufficient for a visual match.
    if len(near) >= 5 and any((x ^ near[0][0]).bit_count() >= 8 for x, _ in near):
        return f"Similar picture at {len(near)} of {len(_SAMPLE_TIMES)} moments"
    return None


def pair_key(a, b, revisions):
    values = [(k, revisions[k]) for k in sorted((a, b))]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def scan(key):
    try:
        with connection() as db:
            schema(db)
            rows = list(map(dict, db.execute(_LIBRARY)))
            indexed = dict(db.execute("SELECT clip,revision FROM vault_indexed"))
            previous_pairs = list(db.execute("SELECT key,a,b,evidence FROM vault_pairs"))
            cache = {r["clip"]: r for r in db.execute("SELECT * FROM vault_prints")}
        update(key, total=len(rows))
        data, revisions, errors = {}, {}, 0
        for index, row in enumerate(rows):
            cid = row["id"]
            try:
                file, master, rev = describe(row)
                cached = cache.get(cid)
                if cached and cached["revision"] == rev:
                    item = json.loads(cached["data"])
                else:
                    item = fingerprint(row, file, master)
                    with connection() as db:
                        db.execute(
                            "INSERT OR REPLACE INTO vault_prints VALUES(?,?,?)",
                            (cid, rev, json.dumps(item)),
                        )
                if row["has_video"] and not any(item["frames"]):
                    errors += 1
                data[cid], revisions[cid] = item, rev
            except Exception as exc:
                log.info("Could not fingerprint %s: %s", cid, type(exc).__name__)
                errors += 1
            update(key, processed=index + 1)
        # Limit near-match comparisons to clips of similar length. Exact hashes and
        # original source ranges also match across duration buckets.
        by_time = sorted((d["duration"], cid) for cid, d in data.items())
        times = [t for t, _ in by_time]
        exact = {}
        for cid, current in data.items():
            exact.setdefault(("source", *current["source"]), set()).add(cid)
            if current["digest"]:
                exact.setdefault(("file", current["digest"]), set()).add(cid)
        changed = {cid for cid, rev in revisions.items() if indexed.get(cid) != rev}
        pairs = {
            row["key"]: tuple(row)
            for row in previous_pairs
            if row["a"] in data and row["b"] in data and not ({row["a"], row["b"]} & changed)
        }
        for cid in changed:
            current = data[cid]
            t = current["duration"]
            # evidence() applies the precise duration threshold after this broad search.
            margin = max(0.45, t * 0.026)
            begin, end = (
                bisect.bisect_left(times, t - margin),
                bisect.bisect_right(times, t + margin),
            )
            candidates = {other for _, other in by_time[begin:end]}
            candidates.update(exact[("source", *current["source"])])
            candidates.update(exact.get(("file", current["digest"]), ()))
            for other in candidates:
                if other == cid or (other in changed and other < cid):
                    continue
                reason = evidence(current, data[other])
                if reason:
                    a, b = sorted((cid, other))
                    identifier = pair_key(a, b, revisions)
                    pairs[identifier] = (identifier, a, b, reason)
        finished = datetime.now(UTC).isoformat()
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for cid in indexed.keys() - revisions.keys():
                db.execute("DELETE FROM vault_indexed WHERE clip=?", (cid,))
            db.executemany(
                "INSERT OR REPLACE INTO vault_indexed VALUES(?,?)",
                [(cid, revisions[cid]) for cid in changed],
            )
            for row in db.execute("SELECT key FROM vault_pairs").fetchall():
                if row[0] not in pairs:
                    db.execute("DELETE FROM vault_pairs WHERE key=?", (row[0],))
            db.executemany(
                (
                    "INSERT INTO vault_pairs(key,a,b,evidence) VALUES(?,?,?,?) ON "
                    "CONFLICT(key) DO UPDATE SET "
                    "evidence=excluded.evidence"
                ),
                pairs.values(),
            )
            db.execute(
                "INSERT OR REPLACE INTO vault_scan VALUES(1,?,?,?)", (finished, len(rows), errors)
            )
        update(key, running=False, finished=finished, unreadable=errors)
    except Exception:
        log.exception("Vault scan interrupted")
        update(key, running=False, error="Scan interrupted. Retry to finish comparing the vault.")


def update(key, **fields):
    with _lock:
        _states.setdefault(key, {}).update(fields)


def start_scan():
    key = str(paths.db_path())
    with _lock:
        if _states.get(key, {}).get("running"):
            return False
        _states[key] = {"running": True, "processed": 0, "total": 0, "error": ""}
    threading.Thread(target=scan, args=(key,), daemon=True, name="vault-scan").start()
    return True


@router.post("/scan")
def request_scan():
    return {"started": start_scan()}


@router.get("/duplicates")
def duplicates():
    with connection() as db:
        schema(db)
        saved = db.execute("SELECT * FROM vault_scan WHERE id=1").fetchone()
        rows = list(map(dict, db.execute(_LIBRARY)))
        clips = {
            r["id"]: {k: r[k] for k in ("id", "job_id", "title", "project", "has_video")}
            for r in rows
        }
        pairs = []
        for r in db.execute("SELECT * FROM vault_pairs WHERE hidden=0 ORDER BY rowid"):
            if r["a"] in clips and r["b"] in clips:
                pairs.append(
                    {
                        "key": r["key"],
                        "evidence": r["evidence"],
                        "a": clips[r["a"]],
                        "b": clips[r["b"]],
                    }
                )
        hidden = db.execute("SELECT COUNT(*) FROM vault_pairs WHERE hidden=1").fetchone()[0]
    with _lock:
        state = dict(_states.get(str(paths.db_path()), {}))
    return {
        "running": False,
        "processed": 0,
        "error": "",
        "total": len(rows),
        "unreadable": 0,
        "finished": None,
        **(dict(saved) if saved else {}),
        **state,
        "pairs": pairs,
        "kept": hidden,
    }


@router.post("/duplicates/{key}/keep")
def keep_both(key: str):
    with connection() as db:
        schema(db)
        if not db.execute("UPDATE vault_pairs SET hidden=1 WHERE key=?", (key,)).rowcount:
            raise HTTPException(
                404, "This version of the match no longer exists. Refresh the vault."
            )
    return {"saved": True}


@router.post("/duplicates/reset")
def reset():
    with connection() as db:
        schema(db)
        db.execute("UPDATE vault_pairs SET hidden=0")
    return {"reset": True}


def warnings(clip_ids):
    ids = set(clip_ids)
    if not ids:
        return []
    return [p for p in duplicates()["pairs"] if p["a"]["id"] in ids or p["b"]["id"] in ids]


async def background():
    import asyncio

    while True:
        await asyncio.sleep(60)
        start_scan()
        await asyncio.sleep(14 * 60)


def check_monitor_destination(db, delivery):
    """Hold a second indexed rendition on a destination that already has its sibling."""
    schema(db)
    cid = delivery["clip_id"]
    pair = db.execute(
        """SELECT vp.evidence FROM vault_pairs vp JOIN studio_deliveries d
        ON json_extract(d.payload,'$.clip_id')=CASE vp.a WHEN ? THEN vp.b ELSE vp.a END
        JOIN clips c ON c.id=json_extract(d.payload,'$.clip_id')
        WHERE (vp.a=? OR vp.b=?) AND vp.hidden=0 AND d.destination_profile=?
        AND d.connector=? AND d.channel=? AND d.status NOT IN ('cancelled','missed_slot')
        LIMIT 1""",
        (
            cid,
            cid,
            cid,
            delivery["destination_profile"],
            delivery["connector"],
            delivery["channel"],
        ),
    ).fetchone()
    if pair:
        raise HTTPException(
            409,
            (
                f"Duplicate review: {pair[0]}. This account already has the other clip. "
                "Review the pair in Clip library."
            ),
        )
