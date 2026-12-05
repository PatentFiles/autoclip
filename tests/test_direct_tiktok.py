from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from autoclip.api import direct, studio
from autoclip.api import direct_platforms as transport
from autoclip.api import direct_tiktok as tt
from fastapi import HTTPException


def test_login_challenge_consent_and_identity_scope(monkeypatch, initialised_db, fake_keyring):
    monkeypatch.setattr(direct.google, "_vault", lambda: fake_keyring)
    pid = studio.active_profile()
    tt.configure(pid, tt.AppCredentials(key="clientkey", secret="development-secret"))
    q = parse_qs(urlsplit(tt.connect(pid)["url"]).query)
    state = q["state"][0]
    verifier = tt._pending[state][2]
    assert q["code_challenge"] == [
        hashlib.sha256(verifier.encode()).hexdigest()
    ] and "secret" not in str(q)

    def http(r):
        if r.url.path.endswith("/oauth/token/"):
            form = parse_qs(r.content.decode())
            assert form["code_verifier"] == [verifier] and form["client_secret"] == [
                "development-secret"
            ]
            return httpx.Response(
                200,
                json={
                    "scope": "user.info.basic,video.upload",
                    "open_id": "1",
                    "access_token": "access",
                    "refresh_token": "refresh",
                    "expires_in": 1200,
                },
            )
        return httpx.Response(
            200,
            json={
                "error": {"code": "ok"},
                "data": {"user": {"open_id": "1", "display_name": "Artist"}},
            },
        )

    monkeypatch.setattr(
        transport, "http", lambda: httpx.Client(transport=httpx.MockTransport(http))
    )
    account = tt.finish(state, "code")
    assert account["label"] == "Artist" and account["platform"] == "tiktok"
    with pytest.raises(HTTPException, match="expired"):
        tt.finish(state, "replay")
    with pytest.raises(HTTPException, match="inbox"):
        direct.validate_options("tiktok", {"tiktok_mode": "review"})


@pytest.mark.parametrize("size", [128, 20_000_123])
def test_inbox_uses_exact_byte_ranges_without_forwarding_bearer_token(tmp_path, size):
    path = tmp_path / "video.mp4"
    with path.open("wb") as f:
        f.truncate(size)
    events = []

    def handle(r):
        if r.method == "POST":
            assert (
                r.url.path.endswith("/inbox/video/init/")
                and r.headers["authorization"] == "Bearer account"
            )
            info = json.loads(r.content)["source_info"]
            assert info["total_chunk_count"] == (2 if size > 10_000_000 else 1)
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok"},
                    "data": {
                        "publish_id": "job",
                        "upload_url": "https://upload.us.tiktokapis.com/file?token=private",
                    },
                },
            )
        assert "authorization" not in r.headers
        start = sum(events)
        events.append(len(r.content))
        assert r.headers["content-range"] == f"bytes {start}-{sum(events) - 1}/{size}"
        return httpx.Response(201 if sum(events) == size else 206)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert tt.inbox_upload(http, "account", path)["status"] == "submitted"
    assert sum(events) == size


def test_untrusted_media_host_and_receipt(monkeypatch, tmp_path):
    path = tmp_path / "v.mp4"
    path.write_bytes(b"v")

    def hostile(r):
        assert r.url.host == "open.tiktokapis.com"
        return httpx.Response(
            200,
            json={
                "error": {"code": "ok"},
                "data": {"publish_id": "x", "upload_url": "https://unrelated.example/upload"},
            },
        )

    with (
        httpx.Client(transport=httpx.MockTransport(hostile)) as http,
        pytest.raises(HTTPException, match="invalid upload"),
    ):
        tt.inbox_upload(http, "access", path)
    monkeypatch.setattr(tt, "access", lambda *a: "access")

    def accepted(r):
        assert json.loads(r.content) == {"publish_id": "receipt"}
        return httpx.Response(
            200, json={"error": {"code": "ok"}, "data": {"status": "SEND_TO_USER_INBOX"}}
        )

    monkeypatch.setattr(
        transport, "http", lambda: httpx.Client(transport=httpx.MockTransport(accepted))
    )
    assert tt.receipt("p", "a", "receipt")["status"] == "inbox"
