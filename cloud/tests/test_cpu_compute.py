"""CPU launch and desktop leases: real HTTP/SQL ownership and credit accounting."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cloud import compute, gateway, store
from cloud.app import app, available
from cloud.core import Order, quote


def test_cpu_edits_do_not_require_runpod_but_keep_cost_gates(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_EDITING_BACKEND", "cpu")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_ENABLED", "1")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_TOKEN", "accpu_" + "test-only-token-material-" * 2)
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    monkeypatch.delenv("RUNPOD_CLIP_ENDPOINT", raising=False)
    monkeypatch.setenv("ENFORCE_UNIT_ECONOMICS", "1")
    monkeypatch.delenv("COST_USD_RUNPOD_CLIP", raising=False)
    assert not available("runpod-clip", "company")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", "0.001")
    assert available("runpod-clip", "company")
    assert not available("runpod-clip", "byok")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", "99")
    assert not available("runpod-clip", "company")


def test_generation_is_separately_disabled_and_local_edits_cost_zero(monkeypatch):
    monkeypatch.delenv("AUTOCLIP_ENABLE_GENERATION", raising=False)
    monkeypatch.setenv("HIGGSFIELD_KEY", "synthetic-provider-key")
    assert not available("higgsfield-video", "company")
    assert not available("higgsfield-video", "byok")
    task = Order(
        request_id=uuid4(),
        capability="runpod-clip",
        funding="company",
        seconds=60,
        youtube_video_id="abcdefghijk",
        compute_target="local",
        device_id=uuid4(),
    )
    assert quote(task, {"intro": {"path": "example"}}) == 0
    with pytest.raises(ValidationError):
        Order(
            request_id=uuid4(),
            capability="higgsfield-video",
            funding="company",
            prompt="test",
            compute_target="local",
            device_id=uuid4(),
        )
    with pytest.raises(HTTPException) as exc:
        compute.selection(None, uuid4(), "local", None)
    assert exc.value.status_code == 422


def test_isolated_media_subprocess_never_inherits_server_credentials(monkeypatch):
    from cloud.worker import handler

    captured = {}

    class Child:
        def __init__(self, command, **kwargs):
            captured.update(kwargs["env"])
            (Path(command[-1]) / "result.json").write_text(json.dumps({"path": "test"}))

        def wait(self, **kwargs):
            return 0

    monkeypatch.setattr(handler.subprocess, "Popen", Child)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    for key in (
        "SUPABASE_SERVER_KEY",
        "DATABASE_URL",
        "CREDENTIAL_KEK",
        "STRIPE_API_KEY",
        "AUTOCLIP_CPU_WORKER_TOKEN",
    ):
        monkeypatch.setenv(key, "never-copy-into-media-parser")
    monkeypatch.setenv("AUTOCLIP_WORKER_DIALOGUE_MODE", "transcript")
    answer = handler.handler({"input": {"max_runtime_seconds": 10, "hardware": "cpu"}})
    assert answer == {"path": "test"}
    assert not any(v == "never-copy-into-media-parser" for v in captured.values())
    assert captured["SUPABASE_URL"] == "https://example.supabase.co"
    assert captured["AUTOCLIP_COMPUTE_HARDWARE"] == "cpu"
    assert captured["AUTOCLIP_WORKER_DIALOGUE_MODE"] == "transcript"


def setup(tenants, monkeypatch):
    owner, other = tenants
    monkeypatch.setenv("AUTOCLIP_EDITING_BACKEND", "cpu")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_ENABLED", "1")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_TOKEN", "accpu_" + "test-only-token-material-" * 2)
    monkeypatch.setenv("AUTOCLIP_ENABLE_GENERATION", "0")
    monkeypatch.setattr(
        gateway, "identity", lambda bearer: str(owner if bearer == "owner" else other)
    )
    monkeypatch.setattr(
        gateway,
        "signed",
        lambda path, **kw: (
            "https://test.supabase.co/storage/v1/object/"
            + ("upload/sign/" if kw.get("upload") else "sign/")
            + "autoclip-media/"
            + path
            + "?token=synthetic",
            "synthetic",
        ),
    )
    return owner, other, TestClient(app)


def register(client, bearer="owner"):
    device_id = uuid4()
    r = client.post(
        "/v1/compute/devices",
        headers={"Authorization": "Bearer " + bearer},
        json={
            "id": str(device_id),
            "name": "Test workstation",
            "platform": "Windows",
            "hardware": {"cpu_available": True},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["device_id"] == str(device_id)
    assert r.json()["worker_token"].startswith("acdevice_")
    return device_id, r.json()["worker_token"]


def enqueue(client, device_id=None):
    body = {
        "request_id": str(uuid4()),
        "capability": "runpod-clip",
        "funding": "company",
        "seconds": 60,
        "youtube_video_id": "abcdefghijk",
        "max_clips": 1,
        "compute_target": "local" if device_id else "cloud",
        "hardware": "cpu",
        "max_credits": 0 if device_id else 10,
    }
    if device_id:
        body["device_id"] = str(device_id)
    r = client.post("/v1/jobs", headers={"Authorization": "Bearer owner"}, json=body)
    assert r.status_code == 202, r.text
    return r.json()


def receipt(owner, jid):
    path = f"{owner}/outputs/{jid}.mp4"
    return {
        "path": path,
        "source_seconds": 60,
        "clip_count": 1,
        "clips": [{"path": path, "title": "A full thought", "start_seconds": 2, "end_seconds": 25}],
    }


def test_local_claim_is_owner_and_device_scoped_and_settles_without_credits(
    pg, tenants, monkeypatch
):
    owner, _, client = setup(tenants, monkeypatch)
    device_id, worker_token = register(client)
    task = enqueue(client, device_id)
    assert task["reserved_credits"] == 0
    route = f"/v1/compute/devices/{device_id}"
    worker_headers = {"Authorization": "Bearer " + worker_token}
    assert (
        client.post(route + "/claim", headers={"Authorization": "Bearer other"}).status_code == 401
    )
    claimed = client.post(route + "/claim", headers=worker_headers)
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()
    assert lease["job_id"] == task["id"]
    assert lease["input"]["operation"] == "clip"
    assert "SUPABASE_SERVER_KEY" not in json.dumps(lease)
    assert client.post(route + "/claim", headers=worker_headers).json() == {"job": None}
    endpoint = route + "/jobs/" + task["id"]
    bad = client.post(
        endpoint + "/heartbeat",
        headers=worker_headers,
        json={"lease_token": "x" * 43},
    )
    assert bad.status_code == 409
    assert (
        client.post(
            endpoint + "/heartbeat",
            headers=worker_headers,
            json={"lease_token": lease["lease_token"]},
        ).status_code
        == 200
    )
    result = receipt(owner, task["id"])
    data = {"lease_token": lease["lease_token"], "result": result}
    missing = client.post(endpoint + "/complete", headers=worker_headers, json=data)
    assert missing.status_code == 409
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (result["path"],),
        )
    completed = client.post(endpoint + "/complete", headers=worker_headers, json=data)
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert completed.json()["charged_credits"] == 0
    replay = client.post(endpoint + "/complete", headers=worker_headers, json=data)
    assert replay.json() == completed.json()
    with store.connection() as db:
        balance = store.account(db, owner)
    assert balance["credits_available"] == 20
    assert balance["credits_reserved"] == 0


def test_cpu_worker_claims_cloud_edits_without_runpod_and_validates_receipts(
    pg, tenants, monkeypatch
):
    owner, _, client = setup(tenants, monkeypatch)
    task = enqueue(client)
    lease = compute.claim()
    assert lease["job_id"] == task["id"]
    forged = receipt(uuid4(), task["id"])
    with pytest.raises(HTTPException) as exc:
        compute.finish(task["id"], lease["lease_token"], result=forged)
    assert exc.value.status_code == 422
    result = receipt(owner, task["id"])
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (result["path"],),
        )
    done = compute.finish(task["id"], lease["lease_token"], result=result)
    assert done["status"] == "completed"
    assert done["charged_credits"] == task["reserved_credits"] > 0


def test_revocation_and_expired_leases_cannot_complete_another_render(pg, tenants, monkeypatch):
    owner, _, client = setup(tenants, monkeypatch)
    device_id, worker_token = register(client)
    task = enqueue(client, device_id)
    lease = compute.claim(uid=owner, device_id=device_id)
    with store.connection() as db:
        db.execute(
            "update public.autoclip_jobs set compute_lease_until=now()-interval '1 minute' "
            "where id=%s",
            (task["id"],),
        )
    with pytest.raises(HTTPException) as exc:
        compute.finish(
            task["id"],
            lease["lease_token"],
            result=receipt(owner, task["id"]),
            uid=owner,
            device_id=device_id,
        )
    assert exc.value.status_code == 409
    compute.expire_leases(owner)
    with store.connection() as db:
        row = db.execute(
            "select status from public.autoclip_jobs where id=%s", (task["id"],)
        ).fetchone()
    assert row["status"] == "failed"
    assert compute.claim(uid=owner, device_id=device_id) is None  # no silent rerun
    assert (
        client.delete(
            f"/v1/compute/devices/{device_id}", headers={"Authorization": "Bearer owner"}
        ).status_code
        == 200
    )
    with pytest.raises(HTTPException) as exc:
        compute.claim(uid=owner, device_id=device_id)
    assert exc.value.status_code == 404


def test_device_registration_cannot_take_another_account_identifier(tenants, monkeypatch):
    _, _, client = setup(tenants, monkeypatch)
    identifier, worker_token = register(client)
    r = client.post(
        "/v1/compute/devices",
        headers={"Authorization": "Bearer other"},
        json={"id": str(identifier), "name": "Not mine", "platform": "Mac"},
    )
    assert r.status_code == 404
    found = client.get("/v1/compute", headers={"Authorization": "Bearer other"})
    assert found.status_code == 200
    assert found.json()["devices"] == []


def test_device_token_rotation_expiry_and_scope_are_enforced(tenants, monkeypatch):
    owner, _, client = setup(tenants, monkeypatch)
    identifier, token = register(client)
    headers = {"Authorization": "Bearer " + token}
    route = f"/v1/compute/devices/{identifier}"
    assert client.post(route + "/ping", headers=headers).status_code == 200
    foreign_id, _ = register(client, "other")
    assert (
        client.post(f"/v1/compute/devices/{foreign_id}/claim", headers=headers).status_code == 401
    )
    assert client.get("/v1/account", headers=headers).status_code == 401
    overview = client.get("/v1/compute", headers={"Authorization": "Bearer owner"})
    assert token not in overview.text
    rotated = client.post(
        "/v1/compute/devices",
        headers={"Authorization": "Bearer owner"},
        json={
            "id": str(identifier),
            "name": "Rotated",
            "platform": "Windows",
            "rotate_token": True,
            "hardware": {"cpu_available": True},
        },
    )
    assert rotated.status_code == 200, rotated.text
    assert client.post(route + "/ping", headers=headers).status_code == 401
    new_headers = {"Authorization": "Bearer " + rotated.json()["worker_token"]}
    assert client.post(route + "/ping", headers=new_headers).status_code == 200
    with store.connection() as db:
        db.execute(
            "update autoclip_private.compute_devices set "
            "worker_token_expires_at=now()-interval '1 second' "
            "where id=%s",
            (identifier,),
        )
    assert client.post(route + "/ping", headers=new_headers).status_code == 401


def test_desktop_receipts_allow_bounded_long_podcast_metadata():
    from cloud.security import MAX_JSON_BYTES, MAX_RENDER_RECEIPT_BYTES

    client = TestClient(app)
    route = f"/v1/compute/devices/{uuid4()}/jobs/{uuid4()}/complete"
    normal = client.post(
        route, json={"lease_token": "x" * 43, "result": {"captions": "a" * (MAX_JSON_BYTES + 20)}}
    )
    assert normal.status_code in {401, 403}  # passed size guard, still requires scoped credentials
    excessive = client.post(route, content=b"x" * (MAX_RENDER_RECEIPT_BYTES + 1))
    assert excessive.status_code == 413
