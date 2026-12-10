"""Security and packaging checks for account-linked desktop execution."""

from __future__ import annotations

import base64
import io
import json
import threading
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from autoclip import companion as native
from autoclip.app import create_app
from autoclip.pipeline import acceleration, highlights
from autoclip.pipeline.transcript import Transcript, Word
from autoclip.providers import DetectionConfig
from fastapi.testclient import TestClient


def public_values():
    return {
        "api_origin": "https://api.autoclip.test",
        "supabase_url": "https://qa.supabase.co",
        "publishable_key": "sb_publishable_test_only",
        "website_url": "https://autoclip.test",
    }


@pytest.mark.parametrize(
    "value",
    [
        "http://evil.test",
        "https://good.test/path",
        "https://good.test/?secret=x",
        "https://user:password@good.test",
        "file:///etc/passwd",
    ],
)
def test_public_origins_reject_remote_http_and_url_payload(value):
    with pytest.raises(ValueError):
        native.trusted_origin(value, allow_local=True)


@pytest.mark.parametrize("role", ["service_role", "authenticated", "postgres"])
def test_workspace_cannot_embed_privileged_legacy_key(tmp_path, monkeypatch, role):
    payload = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=")
    values = {**public_values(), "publishable_key": "header." + payload + ".signature"}
    file = tmp_path / "public.json"
    file.write_text(json.dumps(values))
    monkeypatch.setattr(native, "PUBLIC_CONFIG", file)
    for name in ("SUPABASE_PUBLISHABLE_KEY", "SUPABASE_URL", "AUTOCLIP_API_ORIGIN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="publishable"):
        native.public_config()


def test_companion_routes_reject_cross_origin_and_rebound_hosts(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_NO_WORKER", "1")
    monkeypatch.setattr(native.companion, "status", lambda: {"connected": False})
    with TestClient(create_app()) as client:
        assert client.get("/api/companion/status").status_code == 200
        assert (
            client.get("/api/companion/status", headers={"origin": "https://evil.test"}).status_code
            == 403
        )
        assert client.get("/api/companion/status", headers={"host": "evil.test"}).status_code == 403
        assert client.post("/api/companion/disconnect", data={"x": "1"}).status_code == 415
        response = client.post("/api/companion/connect", json={"access_token": "do-not-reflect-me"})
        assert response.status_code in {409, 503}  # Valid body, deliberately unconfigured server.
        response = client.post("/api/companion/connect", json={"access_token": "secret"})
        assert response.status_code == 422
        assert "secret" not in response.text


def test_device_ids_are_stable_per_account_and_revocation_can_replace():
    a, b = str(uuid4()), str(uuid4())
    first = native.device_identity("https://api.test", a)
    assert native.device_identity("https://api.test", a) == first
    assert native.device_identity("https://api.test", b) != first
    assert native.device_identity("https://api.test", a, renew=True) != first


def test_explicit_pairing_stores_only_device_scoped_token(monkeypatch):
    uid, did = str(uuid4()), str(uuid4())
    device_token = "acdevice_" + "x" * 43
    sent = []

    def transport(request):
        sent.append(request)
        if request.url.path == "/auth/v1/user":
            return httpx.Response(200, json={"id": uid})
        body = json.loads(request.content)
        assert body["rotate_token"] is True
        assert body["id"] == did
        return httpx.Response(200, json={"device_id": did, "worker_token": device_token})

    factory = httpx.Client
    monkeypatch.setattr(
        native.httpx,
        "Client",
        lambda **kwargs: factory(
            transport=httpx.MockTransport(transport),
            **kwargs,
        ),
    )
    monkeypatch.setattr(native, "public_config", public_values)
    monkeypatch.setattr(
        native, "hardware_report", lambda: {"cpu_available": True, "gpu_available": False}
    )
    monkeypatch.setattr(native, "device_identity", lambda *_args, **_kw: did)
    client = native.Companion()
    started = threading.Event()

    def idle():
        started.set()
        client._stop.wait(10)

    monkeypatch.setattr(client, "_run", idle)
    status = client.connect("user_access_token_not_retained", "cpu")
    assert started.wait(2)
    assert status["connected"] and status["user_id"] == uid
    assert client._worker_token == device_token
    assert "user_access_token_not_retained" not in str(client.__dict__)
    assert device_token not in json.dumps(status)
    client.disconnect()
    assert not client._worker_token
    assert len(sent) == 2


def test_stopped_companion_never_spawns_late_claim(monkeypatch):
    client = native.Companion()
    client._stop.set()
    monkeypatch.setattr(native.subprocess, "Popen", lambda *_a, **_k: pytest.fail("late child"))
    client._execute({"job_id": str(uuid4()), "input": {"operation": "clip"}})


def test_generation_manifest_rejected_before_native_process(monkeypatch):
    client = native.Companion()
    monkeypatch.setattr(
        native.subprocess, "Popen", lambda *_a, **_k: pytest.fail("generation child")
    )
    jid = str(uuid4())
    with pytest.raises(ValueError, match="Only editing"):
        client._execute({"job_id": jid, "input": {"job_id": jid, "operation": "generate-video"}})


def test_cpu_override_wins_even_when_gpu_is_verified(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_COMPUTE_HARDWARE", "cpu")
    monkeypatch.setattr(acceleration, "verified_encoder", lambda *_: "h264_nvenc")
    assert "libx264" in acceleration.video_encoder()
    assert "h264_nvenc" not in acceleration.video_encoder()
    monkeypatch.setenv("AUTOCLIP_COMPUTE_HARDWARE", "auto")
    assert "h264_nvenc" in acceleration.video_encoder()


def test_gpu_compiled_but_not_functional_uses_cpu(monkeypatch):
    monkeypatch.setattr(acceleration, "verified_encoder", lambda *_: None)
    assert "libx264" in acceleration.video_encoder(hardware="auto")


def test_transcript_selection_uses_complete_words_without_provider():
    words = [
        Word(text=("point." if i % 12 == 11 else "example"), start=i * 0.5, end=i * 0.5 + 0.4)
        for i in range(160)
    ]
    transcript = Transcript(words=words)
    clips = highlights.detect_transcript(
        transcript,
        DetectionConfig(min_duration_s=10, max_duration_s=30, max_clips=2),
        job_id="fixture",
    )
    assert 1 <= len(clips) <= 2
    for clip in clips:
        assert 10 <= clip.end_s - clip.start_s <= 30.1
        assert clip.start_s <= transcript.words[clip.start_word].start
        assert clip.end_s >= transcript.words[clip.end_word].end
        assert "dialogue" in clip.reason


def test_release_payload_contains_shared_worker_and_rejects_server_secret(tmp_path, monkeypatch):
    import importlib.util

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "autoclip_build_release", root / "packaging/build_release.py"
    )
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    # Keep the test focused on public configuration validation and worker assets.
    monkeypatch.setattr(
        release,
        "payload_files",
        lambda: iter(
            [
                root / "cloud/worker/handler.py",
                root / "cloud/music_video.py",
            ]
        ),
    )
    config = tmp_path / "workspace.json"
    config.write_text(json.dumps(public_values()))
    payload = release.build_payload(None, workspace_config=config)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert "cloud/worker/handler.py" in archive.namelist()
        assert "backend/autoclip/assets/workspace.json" in archive.namelist()
        assert "cloud/music/warm-pulse.mp3" in archive.namelist()
        assert not any(".env" in x for x in archive.namelist())
    config.write_text(json.dumps({**public_values(), "publishable_key": "sb_secret_never_ship"}))
    with pytest.raises(ValueError, match="publishable"):
        release.build_payload(None, workspace_config=config)
