from __future__ import annotations

from contextlib import nullcontext

import pytest
from autoclip.api import google, google_covers, google_media


def test_processing_video_eventually_gets_exact_cover(monkeypatch, initialised_db, tmp_path):
    cover = tmp_path / "art.jpg"
    cover.write_bytes(b"approved")
    now = [1000]
    monkeypatch.setattr(google_covers.time, "time", lambda: now[0])
    monkeypatch.setattr(
        google, "_authorized", lambda *args: ({"service": "youtube"}, nullcontext(None))
    )
    monkeypatch.setattr(
        google_media,
        "publish_video",
        lambda *args: {
            "id": "original",
            "url": "youtube",
            "cover_pending": True,
            "warning": "Private.",
        },
    )
    receipt = google.deliver("profile", "destination", tmp_path / "movie.mp4", {}, cover)
    assert receipt["id"] == "original" and google_covers.PENDING in receipt["warning"]
    calls = []

    def attach(_http, video, image, polls=3):
        calls.append((video, image.read_bytes(), polls))
        if len(calls) == 1:
            raise google_media.Processing(409, "processing")

    monkeypatch.setattr(
        google_media, "publish_video", lambda *args: pytest.fail("Uploaded video twice")
    )
    monkeypatch.setattr(google_media, "attach_cover", attach)
    google.retry_due_cover()
    assert not calls
    now[0] = 1050
    google.retry_due_cover()
    now[0] += 60
    google.retry_due_cover()
    now[0] += 4000
    google.retry_due_cover()
    assert calls == [("original", b"approved", 1), ("original", b"approved", 1)]


def test_changed_cover_never_reaches_google(monkeypatch, initialised_db, tmp_path):
    cover = tmp_path / "art.jpg"
    cover.write_bytes(b"approved")
    google_covers.enqueue("p", "a", "v", cover, google_covers.fingerprint(cover))
    with google_covers._db() as db:
        db.execute("UPDATE google_cover_queue SET due=0")
    cover.write_bytes(b"replaced")
    monkeypatch.setattr(google, "_authorized", lambda *args: pytest.fail("Changed image was sent"))
    google.retry_due_cover()
    with google_covers._db() as db:
        assert not db.execute("SELECT 1 FROM google_cover_queue").fetchone()
