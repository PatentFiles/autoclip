"""Deferred YouTube cover attachment after a successful video upload."""

from __future__ import annotations

import hashlib
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi import HTTPException

from ..db import connection
from . import google_media

PENDING = "YouTube is processing this video. AutoClip will attach the cover while running."
cover_lock = threading.Lock()


@contextmanager
def _db():
    with connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS google_cover_queue (
            account TEXT NOT NULL, video TEXT NOT NULL, profile TEXT NOT NULL, path TEXT NOT NULL,
            digest TEXT NOT NULL, due INTEGER NOT NULL, deadline INTEGER NOT NULL,
            tries INTEGER NOT NULL,
            PRIMARY KEY(account,video))""")
        yield db


def fingerprint(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def enqueue(profile, account, video, path, digest):
    now = int(time.time())
    with _db() as db:
        db.execute(
            """INSERT INTO google_cover_queue(account,video,profile,path,digest,due,deadline,tries)
            VALUES(?,?,?,?,?,?,?,0) ON CONFLICT(account,video) DO NOTHING""",
            (account, video, profile, str(path), digest, now + 30, now + 86400),
        )


def finish(account, video, outcome):
    with _db() as db:
        db.execute("DELETE FROM google_cover_queue WHERE account=? AND video=?", (account, video))
        # Keep unrelated notices, e.g. Google enforcing private visibility.
        db.execute(
            """UPDATE studio_deliveries SET detail=trim(replace(detail,?,?))
            WHERE connector='google' AND channel=? AND remote_id=? AND platform='youtube'""",
            (PENDING, outcome, account, video),
        )


def retry_due_cover():
    """Claim one existing video for a cover-only operation; no upload API is reachable here."""
    from .google import _authorized

    if not cover_lock.acquire(blocking=False):
        return
    try:
        now = int(time.time())
        with _db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM google_cover_queue WHERE due<=? ORDER BY due LIMIT 1", (now,)
            ).fetchone()
            if row is None:
                return
            # A crash before saving the receipt can only repeat a thumbnail assignment.
            db.execute(
                "UPDATE google_cover_queue SET due=?,tries=tries+1 WHERE account=? AND video=?",
                (now + 600, row["account"], row["video"]),
            )
        try:
            if now >= row["deadline"]:
                raise HTTPException(
                    409, "Cover retry expired. Reapply the cover from the upload queue."
                )
            path = Path(row["path"])
            if not path.is_file() or fingerprint(path) != row["digest"]:
                raise HTTPException(409, "The approved cover file changed. Select the cover again.")
            _, http = _authorized(row["profile"], row["account"], "youtube")
            with http:
                google_media.attach_cover(http, row["video"], path, polls=1)
        except (google_media.Processing, httpx.TransportError):
            _postpone(row, now)
            return
        except HTTPException as exc:
            if exc.status_code in {429, 500, 502, 503, 504}:
                _postpone(row, now)
                return
            outcome = str(exc.detail)
        except (ValueError, KeyError, OSError):
            outcome = "Could not apply the cover. Retry it from the upload queue."
        else:
            outcome = "The selected cover was attached to the uploaded video."
        finish(row["account"], row["video"], outcome)
    finally:
        cover_lock.release()


def _postpone(row, now):
    delay = min(30 * 2 ** min(row["tries"], 6), 1800)
    with _db() as db:
        db.execute(
            "UPDATE google_cover_queue SET due=? WHERE account=? AND video=?",
            (min(now + delay, row["deadline"]), row["account"], row["video"]),
        )
