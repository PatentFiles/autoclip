"""CPU workers use only a scoped HTTPS token and signed media tickets."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from cloud import compute, cpu_worker, gateway
from cloud.app import app

TOKEN = "accpu_" + "isolated-worker-test-credential-" * 2


def worker_env():
    return {
        "AUTOCLIP_API_ORIGIN": "https://api.example.test",
        "SUPABASE_URL": "https://project.supabase.co",
        "AUTOCLIP_CPU_WORKER_TOKEN": TOKEN,
    }


def enable(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_EDITING_BACKEND", "cpu")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_ENABLED", "1")
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_TOKEN", TOKEN)


def test_worker_starts_without_database_or_account_credentials():
    config = cpu_worker.configuration(worker_env())
    assert config.api_origin == "https://api.example.test"
    assert TOKEN not in repr(config)
    for key in cpu_worker.FORBIDDEN_SECRETS:
        with pytest.raises(RuntimeError) as exc:
            cpu_worker.configuration({**worker_env(), key: "never-print-this-secret"})
        assert key in str(exc.value)
        assert "never-print-this-secret" not in str(exc.value)
    with pytest.raises(RuntimeError):
        cpu_worker.configuration({**worker_env(), "AUTOCLIP_API_ORIGIN": "http://api.example.test"})
    with pytest.raises(RuntimeError):
        cpu_worker.configuration({**worker_env(), "SUPABASE_URL": "https://x.test/private/path"})
    with pytest.raises(RuntimeError):
        cpu_worker.configuration({**worker_env(), "AUTOCLIP_CPU_WORKER_TOKEN": "too-short"})


def test_cpu_tick_uses_only_internal_routes_and_never_sends_token_to_renderer(monkeypatch):
    jid = str(uuid4())
    seen = []
    rendered = []
    manifest = {"job_id": jid, "operation": "podcast", "hardware": "gpu"}

    def reply(request):
        assert request.url.host == "api.example.test"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        body = json.loads(request.content)
        assert TOKEN not in request.content.decode()
        seen.append((request.url.path, body))
        if request.url.path.endswith("/claim"):
            return httpx.Response(
                200,
                json={
                    "job_id": jid,
                    "lease_token": "l" * 43,
                    "lease_seconds": 300,
                    "input": manifest,
                },
            )
        return httpx.Response(200, json={"status": "completed"})

    def render(event):
        assert event["input"]["hardware"] == "cpu"
        assert TOKEN not in json.dumps(event)
        rendered.append(event)
        return {"path": "owner/outputs/" + jid + ".mp4"}

    monkeypatch.setattr(cpu_worker, "handler", render)
    config = cpu_worker.configuration(worker_env())
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        assert cpu_worker.tick(client, config)
        with pytest.raises(ValueError):
            cpu_worker.request(client, config, "/v1/account")
    assert len(rendered) == 1
    assert [path for path, _ in seen] == [
        "/internal/compute/claim",
        f"/internal/compute/jobs/{jid}/complete",
    ]


def test_cpu_token_is_not_an_account_or_desktop_credential(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setattr(
        gateway, "identity", lambda _token: pytest.fail("CPU token reached account authentication")
    )
    client = TestClient(app)
    for value in ("owner-jwt", "acdevice_" + "x" * 43, "wrong" * 10):
        assert (
            client.post(
                "/internal/compute/ping", headers={"Authorization": "Bearer " + value}
            ).status_code
            == 401
        )
    headers = {"Authorization": "Bearer " + TOKEN}
    assert client.post("/internal/compute/ping", headers=headers).json() == {
        "ready": True,
        "backend": "cpu",
    }
    assert client.get("/v1/account", headers=headers).status_code == 401
    assert client.post(f"/v1/compute/devices/{uuid4()}/ping", headers=headers).status_code == 401
    monkeypatch.setenv("AUTOCLIP_CPU_WORKER_TOKEN", "accpu_" + "new-key-material-" * 4)
    assert client.post("/internal/compute/ping", headers=headers).status_code == 401


def test_internal_worker_claim_and_settlement_are_limited_to_cloud_cpu_jobs(
    pg, tenants, monkeypatch
):
    from cloud.tests.test_cpu_compute import enqueue, receipt, register, setup

    owner, _, client = setup(tenants, monkeypatch)
    enable(monkeypatch)
    device_id, device_token = register(client)
    local = enqueue(client, device_id)
    local_lease = compute.claim(uid=owner, device_id=device_id)
    cloud = enqueue(client)
    headers = {"Authorization": "Bearer " + TOKEN}
    assert (
        client.post(
            "/internal/compute/claim", headers={"Authorization": "Bearer " + device_token}
        ).status_code
        == 401
    )
    claimed = client.post("/internal/compute/claim", headers=headers)
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()
    assert lease["job_id"] == cloud["id"]
    for suffix in ("heartbeat", "complete", "fail"):
        body = {"lease_token": local_lease["lease_token"]}
        if suffix == "complete":
            body["result"] = receipt(owner, local["id"])
        rejected = client.post(
            f"/internal/compute/jobs/{local['id']}/{suffix}", headers=headers, json=body
        )
        assert rejected.status_code == 404, rejected.text
    done = receipt(owner, cloud["id"])
    body = {"lease_token": lease["lease_token"], "result": done}
    endpoint = f"/internal/compute/jobs/{cloud['id']}/complete"
    assert client.post(endpoint, headers=headers, json=body).status_code == 409
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (done["path"],),
        )
    completed = client.post(endpoint, headers=headers, json=body)
    assert completed.status_code == 200, completed.text
    assert completed.json()["charged_credits"] == cloud["reserved_credits"]
    assert client.post(endpoint, headers=headers, json=body).json() == completed.json()
    compute.finish(
        local["id"],
        local_lease["lease_token"],
        error="Finish isolated test.",
        uid=owner,
        device_id=device_id,
    )
