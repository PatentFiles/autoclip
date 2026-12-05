from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest
from autoclip.api import clips, direct, dropbox_storage
from autoclip.api import direct_threads as t
from autoclip.db import connection, store
from autoclip.db.models import Clip, Job, Source
from fastapi import HTTPException


@pytest.mark.parametrize("poll_state", ["FINISHED", "ERROR"])
def test_threads_staged_delivery_and_cleanup(monkeypatch, tmp_path, poll_state):
    calls = []

    def fake(req):
        assert req.headers["Authorization"] == "Bearer test-token"
        calls.append((req.method, req.url.path))
        if req.url.path.endswith("/threads"):
            assert b"video_url=https" in req.content
            data = {"id": "123"}
        elif req.url.path.endswith("/123"):
            data = {"status": poll_state}
        elif req.url.path.endswith("/threads_publish"):
            assert b"creation_id=123" in req.content
            data = {"id": "456"}
        elif req.url.path.endswith("/456"):
            data = {"permalink": "https://www.threads.com/@artist/post/test"}
        else:
            raise AssertionError(req.url)
        return httpx.Response(200, json=data)

    http = httpx.Client(transport=httpx.MockTransport(fake))
    dbx = Mock()
    dbx.files_get_temporary_link.return_value.link = "https://example.test/temporary"
    monkeypatch.setattr(direct, "provider_http", lambda: nullcontext(http))
    monkeypatch.setattr(direct, "_account", lambda *a: {})
    monkeypatch.setattr(
        direct,
        "_credentials",
        lambda a: {"token": "test-token", "dropbox_id": "storage", "checked": t.time.time()},
    )
    monkeypatch.setattr(dropbox_storage, "client", lambda c: nullcontext(dbx))
    monkeypatch.setattr(dropbox_storage, "archive", lambda *a: {"id": "temporary-only"})
    if poll_state == "ERROR":
        with pytest.raises(HTTPException, match="processing"):
            t.deliver(
                "pid",
                "aid",
                {"remote_id": "remote"},
                tmp_path / "file.mp4",
                {"description": "A clip."},
            )
        assert all("publish" not in path for _, path in calls)
    else:
        result = t.deliver(
            "pid", "aid", {"remote_id": "remote"}, tmp_path / "file.mp4", {"description": "A clip."}
        )
        assert result["status"] == "published" and result["id"] == "456"
    dbx.files_delete_v2.assert_called_once_with("temporary-only")
    http.close()


def test_shelf_filters_deleted_and_discarded(initialised_db, tmp_path):
    for jid, title in [("A", "Launch"), ("B", "Hidden"), ("C", "Second")]:
        store.create_source(Source("s" + jid, "upload", str(tmp_path), title=title))
        store.create_job(Job(jid, "s" + jid, status="done"))
        store.replace_clips(
            jid,
            [
                Clip(jid + "1", jid, 0, 10, title="Opening"),
                Clip(jid + "2", jid, 10, 25, title="Unused", status="discarded"),
            ],
        )
    with connection() as db:
        db.execute("INSERT INTO archived_jobs VALUES('B')")
    assert clips.library_clips("Launch", 0)["total"] == 1
    assert {i["id"] for i in clips.library_clips("Opening", 0)["items"]} == {"A1", "C1"}
    assert not clips.library_clips("Hidden", 0)["items"]
