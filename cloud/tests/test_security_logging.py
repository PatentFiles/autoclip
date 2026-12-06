"""Provider exceptions never leak signed storage/YouTube session URLs into logs."""

from __future__ import annotations

import logging
from uuid import uuid4

from cloud import publishing


class FakeDB:
    def __init__(self):
        self.writes = []

    def execute(self, query, args):
        self.writes.append((query, args))


class FakeContext:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *_):
        return False


def test_publishing_exception_logs_type_not_signed_url(monkeypatch, caplog):
    db = FakeDB()
    job = {"id": uuid4(), "user_id": uuid4(), "thumbnail_path": None}

    def bad_upload(_job):
        raise RuntimeError(
            "Upload failed at https://upload.youtube.com/session?token="
            "DO_NOT_EXPOSE_THIS_SIGNED_URL"
        )

    monkeypatch.setattr(publishing, "claim", lambda: job)
    monkeypatch.setattr(publishing, "youtube_upload", bad_upload)
    monkeypatch.setattr(publishing.store, "connection", lambda: FakeContext(db))

    with caplog.at_level(logging.WARNING, logger="autoclip.publisher"):
        assert publishing.run_once()

    assert "DO_NOT_EXPOSE_THIS_SIGNED_URL" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert len(db.writes) == 1
    query, args = db.writes[0]
    assert "status='review'" in query
    assert "Check YouTube Studio" in args[0]
