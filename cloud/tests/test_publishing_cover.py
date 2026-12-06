"""Publishing must preserve a successful YouTube video when optional cover fails."""

from unittest.mock import Mock
from uuid import uuid4

import pytest

from cloud import publishing


class FakeDB:
    def __init__(self):
        self.writes = []

    def execute(self, statement, values):
        self.writes.append((statement, values))


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *_):
        return False


@pytest.mark.parametrize(
    "with_cover,thumbnail_error,expected",
    [
        (True, False, "applied"),
        (True, True, "failed"),
        (False, False, "not_requested"),
    ],
)
def test_published_video_is_not_reuploaded_on_thumbnail_issue(
    monkeypatch,
    with_cover,
    thumbnail_error,
    expected,
):
    db = FakeDB()
    user = uuid4()
    job = {
        "id": uuid4(),
        "user_id": user,
        "thumbnail_path": f"{user}/uploads/{uuid4()}.png" if with_cover else None,
    }
    uploads = Mock(return_value="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    apply_cover = Mock(
        side_effect=RuntimeError("YouTube thumbnail rejected") if thumbnail_error else None
    )
    monkeypatch.setattr(publishing, "claim", lambda: job)
    monkeypatch.setattr(publishing, "youtube_upload", uploads)
    monkeypatch.setattr(publishing, "set_youtube_thumbnail", apply_cover)
    monkeypatch.setattr(publishing.store, "connection", lambda: FakeConnection(db))
    assert publishing.run_once()
    uploads.assert_called_once_with(job)
    assert len(db.writes) == 1
    statement, params = db.writes[0]
    assert "status='published'" in statement
    assert params[2] == expected
    if expected == "failed":
        assert "Video published successfully" in params[1]
    else:
        assert params[1] is None
    assert apply_cover.call_count == (1 if with_cover else 0)


def test_youtube_cover_does_not_access_another_users_storage():
    uid = uuid4()
    with pytest.raises(ValueError, match="not owned"):
        publishing.set_youtube_thumbnail(
            uid,
            f"{uuid4()}/uploads/{uuid4()}.png",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
