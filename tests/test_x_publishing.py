"""Offline contract tests for profile-bound X OAuth, refresh and video posting."""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from autoclip.api import direct, studio
from autoclip.api import direct_x as x
from autoclip.app import create_app
from fastapi import HTTPException
from fastapi.testclient import TestClient


def test_profile_oauth_replay_refresh_and_scope(isolated_vault, monkeypatch):
    pid = studio.active_profile()
    other = studio.create_profile(studio.Identity(name="Second"))["id"]
    monkeypatch.setenv("AUTOCLIP_NO_WORKER", "1")
    monkeypatch.setenv("AUTOCLIP_X_CLIENT_ID", "public123")
    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as browser:
        result = browser.post(f"/api/studio/profiles/{pid}/direct/x/connect")
        assert result.status_code == 200
        auth = parse_qs(urlsplit(result.json()["url"]).query)
        verifier = x._pending[auth["state"][0]].verifier
        assert auth["code_challenge"] == [
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        ]

        def handle(req):
            if req.url.path == "/2/users/me":
                assert req.headers["Authorization"] == "Bearer access"
                return httpx.Response(200, json={"data": {"id": "313", "username": "artist"}})
            form = parse_qs(req.content.decode())
            assert "client_secret" not in form and form["client_id"] == ["public123"]
            if form["grant_type"] == ["refresh_token"]:
                assert form["refresh_token"] == ["refresh"]
                return httpx.Response(
                    200,
                    json={"access_token": "next", "refresh_token": "rotated", "expires_in": 7200},
                )
            assert (
                form["code_verifier"] == [verifier] and form["redirect_uri"] == auth["redirect_uri"]
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "access",
                    "refresh_token": "refresh",
                    "scope": x.SCOPES,
                    "expires_in": 1,
                },
            )

        monkeypatch.setattr(x, "_http", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
        params = {"state": auth["state"][0], "code": "unused-fake"}
        connected = browser.get("/connect/x", params=params, follow_redirects=False)
        assert connected.status_code == 303 and "x=connected" in connected.headers["location"]
        assert browser.get("/connect/x", params=params, follow_redirects=False).status_code == 400
        acct = direct.accounts(pid)[0]
        assert not direct.accounts(other) and "access_token" not in acct
        with x._http() as client:
            with pytest.raises(HTTPException, match="unavailable"):
                x._access(client, other, acct["id"])
            assert x._access(client, pid, acct["id"]) == "next"
            assert direct._credentials(acct["id"])["refresh_token"] == "rotated"


@pytest.fixture
def isolated_vault(initialised_db, fake_keyring, monkeypatch):
    monkeypatch.setattr(direct.google, "_vault", lambda: fake_keyring)
    return fake_keyring


@pytest.mark.parametrize("processing_ok", [True, False])
def test_wait_for_video_then_create_exactly_one_post(tmp_path, monkeypatch, processing_ok):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"videoabc")
    monkeypatch.setattr(x, "CHUNK_BYTES", 3)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    chunks, posts = [], []

    def handle(req):
        assert req.headers["Authorization"] == "Bearer token" and req.url.host == "api.x.com"
        url = req.url.path
        if url.endswith("/initialize"):
            assert json.loads(req.content)["total_bytes"] == media.stat().st_size
            return httpx.Response(200, json={"data": {"id": "1234"}})
        if url.endswith("/append"):
            body = json.loads(req.content)
            assert body["segment_index"] == len(chunks)
            chunks.append(base64.b64decode(body["media"]))
            return httpx.Response(200, json={"data": {"expires_at": 123}})
        if url.endswith("/finalize"):
            return httpx.Response(
                200, json={"data": {"processing_info": {"state": "pending", "check_after_secs": 1}}}
            )
        if req.method == "GET":
            assert req.url.params["media_id"] == "1234"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "processing_info": {"state": "succeeded" if processing_ok else "failed"}
                    }
                },
            )
        assert url == "/2/tweets"
        posts.append(json.loads(req.content))
        return httpx.Response(201, json={"data": {"id": "999"}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        if processing_ok:
            assert x._publish(client, "token", media, "Artist #clip")["status"] == "published"
            assert posts == [{"text": "Artist #clip", "media": {"media_ids": ["1234"]}}]
        else:
            with pytest.raises(HTTPException, match="process this MP4"):
                x._publish(client, "token", media, "Artist #clip")
            assert posts == []
    assert b"".join(chunks) == media.read_bytes()
