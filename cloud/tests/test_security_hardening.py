"""Phase 3 API security regression tests; no live provider calls or data writes."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from cloud.app import app
from cloud.core import Order
from cloud.security import (
    GROUP_LIMITS,
    MAX_JSON_BYTES,
    MAX_WEBHOOK_BYTES,
    CloudSecurityMiddleware,
    FixedWindowLimiter,
    key_for,
    route_group,
)
from cloud.studio import path_ok as studio_path_ok
from cloud.thumbnails import path_ok as thumbnail_path_ok


def test_headers_and_bearer_authorization_fail_closed():
    client = TestClient(app)
    response = client.get("/v1/jobs", headers={"X-Forwarded-For": "1.1.1.1"})
    assert response.status_code in (401, 403)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert not response.headers.get("access-control-allow-origin")


def test_body_limit_blocks_webhook_and_json_before_processing():
    client = TestClient(app)
    oversized = client.post("/v1/billing/webhook", content=b"x" * (MAX_WEBHOOK_BYTES + 1))
    assert oversized.status_code == 413
    assert "large" in oversized.json()["detail"]
    limit = client.post("/v1/checkout", content=b"x" * (MAX_JSON_BYTES + 1))
    assert limit.status_code == 413
    assert "large" in limit.json()["detail"]


def test_malformed_signed_webhook_json_returns_generic_error(monkeypatch):
    # This mocks *only* signature verification. The endpoint must reject
    # malformed JSON before touching the production database.
    from cloud import billing

    monkeypatch.setattr(billing, "verify_signature", lambda *args: None)
    client = TestClient(app)
    res = client.post("/v1/billing/webhook", content=b"not-json")
    assert res.status_code == 400
    assert res.json() == {"detail": "Invalid signed webhook JSON."}


def test_rate_limiter_window_and_nonspooky_headers():
    limiter = FixedWindowLimiter()
    assert limiter.allow("client", "checkout", 2, now=100) == (True, 0)
    assert limiter.allow("client", "checkout", 2, now=101) == (True, 0)
    allowed, retry = limiter.allow("client", "checkout", 2, now=102)
    assert not allowed and retry >= 1
    assert limiter.allow("client", "checkout", 2, now=161) == (True, 0)
    hdr_a = [(b"authorization", b"Bearer some-secret"), (b"x-forwarded-for", b"1.1.1.1")]
    hdr_b = [(b"authorization", b"Bearer some-secret"), (b"x-forwarded-for", b"8.8.8.8")]
    assert key_for(hdr_a, "127.0.0.1") == key_for(hdr_b, "127.0.0.1")
    assert "some-secret" not in key_for(hdr_a, "127.0.0.1")
    assert key_for([(b"x-forwarded-for", b"1.1.1.1")], "127.0.0.1") == "ip:127.0.0.1"
    assert route_group("POST", "/v1/checkout") == "checkout"
    assert route_group("POST", "/v1/studio/projects/1/render") == "studio-render"


def test_limiter_applies_to_http_endpoints(monkeypatch):
    from cloud import security

    security.limiter.clear()
    monkeypatch.setitem(GROUP_LIMITS, "catalog", 2)
    client = TestClient(app)
    a = client.get("/v1/catalog")
    b = client.get("/v1/catalog")
    c = client.get("/v1/catalog")
    assert a.status_code == b.status_code == 200
    assert c.status_code == 429
    assert 1 <= int(c.headers["retry-after"]) <= 60
    security.limiter.clear()


def test_streamed_body_without_content_length_is_bounded():
    received = []

    async def app_stub(_scope, _receive, send):
        received.append("invoked")
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    security = CloudSecurityMiddleware(app_stub)
    messages = [
        {"type": "http.request", "body": b"a" * (MAX_JSON_BYTES // 2), "more_body": True},
        {"type": "http.request", "body": b"b" * (MAX_JSON_BYTES // 2 + 1), "more_body": False},
    ]
    emitted = []

    async def next_message():
        return messages.pop(0)

    async def output(message):
        emitted.append(message)

    asyncio.run(
        security(
            {
                "type": "http",
                "path": "/v1/checkout",
                "method": "POST",
                "client": ("127.0.0.55", 4444),
                "headers": [],
            },
            next_message,
            output,
        )
    )
    assert emitted[0]["status"] == 413
    assert not received


def test_sql_injection_and_cross_account_file_paths_rejected_by_models():
    owner = uuid4()
    source = uuid4()
    assert studio_path_ok(f"{owner}/uploads/{source}.mp4", owner)
    assert thumbnail_path_ok(f"{owner}/uploads/{source}.jpg", owner)
    for value in (
        f"{owner}/uploads/../../.env",
        f"{uuid4()}/uploads/{source}.mp4",
        f"{owner}/outputs/{source}.mp4",
        f"{owner}/uploads/{source}.jpg",
    ):
        assert not studio_path_ok(value, owner)
    with pytest.raises(ValueError):
        Order(
            request_id="' OR 1=1 --",
            capability="runpod-clip",
            funding="company",
            source_path=f"{owner}/uploads/{source}.mp4",
        )


def test_csrf_cookie_does_not_replace_bearer_authentication():
    client = TestClient(app)
    result = client.post(
        "/v1/checkout",
        json={"product": "regular", "request_id": str(uuid4())},
        cookies={"sb-access-token": "forged-cookie"},
        headers={"Origin": "https://attacker.invalid"},
    )
    assert result.status_code in (401, 403)


def test_upload_ticket_rejects_executable_and_traversal_names(monkeypatch):
    from cloud import gateway

    monkeypatch.setattr(gateway, "identity", lambda _token: str(uuid4()))
    client = TestClient(app)
    for filename in ("shell.exe", "payload.php", "../test.mp4.exe", "../../secret.env"):
        res = client.post(
            "/v1/uploads",
            headers={"Authorization": "Bearer fake-token"},
            json={"name": filename},
        )
        assert res.status_code == 422
    # Valid media still undergoes account verification / private ticket checks.
    # No actual upload is attempted by this test.


def test_server_rejects_mismatched_private_storage_origin(monkeypatch):
    from cloud import gateway, thumbnails
    from cloud.providers import bounded_file

    monkeypatch.setattr(gateway, "origin", lambda: "https://my-project.supabase.co")
    monkeypatch.setattr(
        gateway,
        "signed",
        lambda *_args, **_kwargs: (
            "https://attacker.invalid/storage/v1/object/sign/autoclip-media/file?token=x",
            "x",
        ),
    )
    with pytest.raises(RuntimeError, match="private storage URL"):
        thumbnails.trusted_url("not-a-real-object")

    class NoNetwork:
        def stream(self, *_args, **_kwargs):
            raise AssertionError("Should reject URL before any network request")

    for bad in (
        "http://higgsfield.ai/media",
        "https://higgsfield.ai.attacker.invalid/file",
        "https://127.0.0.1/admin",
        "https://higgsfield.ai:1234/file",
        "https://higgsfield.ai@127.0.0.1/file",
    ):
        with pytest.raises(ValueError, match="approved"):
            bounded_file(NoNetwork(), bad, None, 1024, provider=True)
