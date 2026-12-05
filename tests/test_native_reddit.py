from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from autoclip.api import direct, studio
from autoclip.api import direct_reddit as reddit
from fastapi import HTTPException

FLAIR = "f59c46d1-6750-4295-88ce-932a0ba43503"


def test_installed_oauth_profile_scopes_and_replay(initialised_db, monkeypatch):
    pid = studio.active_profile()
    config = reddit.save_config(
        pid, reddit.AppConfig(client_id="public-app-123", developer="test_owner")
    )
    assert config["configured"]
    result = reddit.begin(pid)
    url = urlsplit(result["url"])
    params = parse_qs(url.query)
    assert url.hostname in {"www.reddit.com", "reddit.com"}
    assert params["redirect_uri"] == [reddit.CALLBACK]
    assert params["duration"] == ["permanent"]
    assert set(params["scope"][0].replace(",", " ").split()) == set(reddit.SCOPES)
    client = MagicMock()
    client.auth.authorize.return_value = "example-refresh-token"
    client.auth.scopes.return_value = set(reddit.SCOPES)
    client.user.me.return_value = SimpleNamespace(id="abc123", name="test_artist")

    @contextmanager
    def session(*_):
        yield client

    monkeypatch.setattr(reddit, "session", session)
    linked = MagicMock(return_value={"label": "u/test_artist"})
    monkeypatch.setattr(direct, "link_account", linked)
    key = params["state"][0]
    assert reddit.finish(key, "temporary-code") == {"label": "u/test_artist"}
    profile, platform, ident, _, credentials = linked.call_args.args
    assert (profile, platform, ident) == (pid, "reddit", "abc123")
    assert credentials["refresh_token"] == "example-refresh-token"
    with pytest.raises(HTTPException):
        reddit.finish(key, "temporary-code")


def test_scope_denial_never_creates_destination(initialised_db, monkeypatch):
    pid = studio.active_profile()
    reddit.save_config(pid, reddit.AppConfig(client_id="public-app-123", developer="test_owner"))
    url = reddit.begin(pid)["url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    client = MagicMock()
    client.auth.authorize.return_value = "example"
    client.auth.scopes.return_value = {"identity"}

    @contextmanager
    def session(*_):
        yield client

    monkeypatch.setattr(reddit, "session", session)
    monkeypatch.setattr(
        direct,
        "link_account",
        lambda *_: pytest.fail("Denied scopes should never write credentials."),
    )
    with pytest.raises(HTTPException, match="requested Reddit permissions"):
        reddit.finish(state, "temporary")


def test_native_reddit_uploads_file_cover_and_flair_once(tmp_path, monkeypatch):
    client = MagicMock()
    sub = client.subreddit.return_value
    sub.allow_videos = True
    sub.post_requirements.return_value = {"is_flair_required": True}
    client.get.return_value = [{"id": FLAIR, "text": "Music"}]
    sub.submit.return_value = SimpleNamespace(id="x82ab")

    @contextmanager
    def account(*_):
        yield client

    monkeypatch.setattr(reddit, "account_client", account)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video fixture")
    image = tmp_path / "cover.jpg"
    image.write_bytes(b"cover fixture")
    metadata = {"title": "Studio session", "description": "Live session"}
    opts = {"subreddit": "r/TestCommunity", "flair_id": FLAIR}
    result = reddit.deliver("pid", "aid", {}, video, metadata, opts, image)
    assert result == {
        "status": "published",
        "id": "x82ab",
        "url": "https://www.reddit.com/comments/x82ab/",
    }
    args = sub.submit.call_args
    assert args.args == ("Studio session",)
    assert args.kwargs["selftext"] == "Live session"
    assert args.kwargs["flair_id"] == FLAIR
    assert args.kwargs["video"]["media"].name == "clip.mp4"
    assert args.kwargs["video"]["thumbnail"].name == "cover.jpg"
    for bad in [dict(opts, flair_id=""), dict(opts, subreddit="https://example.org")]:
        with pytest.raises(HTTPException):
            reddit.deliver("pid", "aid", {}, video, metadata, bad, image)
    sub.submit.assert_called_once()


def test_callback_never_accepts_an_unknown_state(initialised_db):
    with pytest.raises(HTTPException, match="expired"):
        reddit.finish("other-browser", "unused")
