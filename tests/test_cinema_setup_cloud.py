from __future__ import annotations

import hashlib
import json
import subprocess
from threading import Event

import httpx
import pytest
from autoclip.api import cinema
from autoclip.pipeline import cinema_cloud as cloud
from autoclip.pipeline import cinema_models as weights
from autoclip.pipeline.ffmpeg import ffmpeg_path, probe
from fastapi import HTTPException


def ff(*args):
    return subprocess.run(
        [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        capture_output=True,
        check=True,
    )


def test_published_model_manifest_and_reference_status(monkeypatch):
    monkeypatch.setattr(cinema, "system_stats", lambda: None)
    monkeypatch.setattr(
        cinema,
        "local_hardware",
        lambda _: {
            "name": "GTX 1660 Ti",
            "vram_gb": 6,
            "ram_gb": 32,
            "type": "cuda",
            "comfy_device": False,
        },
    )
    monkeypatch.setattr(cloud, "credentials", lambda: None)
    status = cinema.make_status()
    assert len(status["engines"]) == 8
    assert not any(e["ready"] for e in status["engines"])
    assert status["hardware"]["vram_gb"] == 6
    vace = next(e for e in status["engines"] if e["kind"] == "motion" and e["id"] == "wan-vace-14b")
    assert vace["reference_vram_gb"] is None and vace["download_bytes"] > 40_000_000_000
    assert len(vace["assets"]) == 3 and all(
        "resolve/" in a["url"] and "/main/" not in a["url"] for a in vace["assets"]
    )
    assert any(e["below_reference"] for e in status["engines"] if not e["hosted"])
    with pytest.raises(HTTPException):
        weights.start("wan-vace-14b", "./models")


def test_resume_model_download_verifies_bytes(tmp_path):
    raw = b"model fixture bytes"
    asset = weights.Asset(
        "Model", "vae", "model.safetensors", len(raw), hashlib.sha256(raw).hexdigest()
    )
    root = tmp_path / "models"
    (root / "vae").mkdir(parents=True)
    part = root / "vae" / ".model.safetensors.autoclip-part"
    part.write_bytes(raw[:5])

    def get(req):
        assert req.headers["range"] == "bytes=5-"
        return httpx.Response(
            206, content=raw[5:], headers={"content-range": f"bytes 5-{len(raw) - 1}/{len(raw)}"}
        )

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        weights.install_one(asset, root, stop=Event(), progress=lambda n: None, client=client)
        assert (root / "vae" / asset.filename).read_bytes() == raw and not part.exists()
        weights.install_one(asset, root, stop=Event(), progress=lambda n: None, client=client)
        (root / "vae" / asset.filename).write_bytes(b"older private weights")
        with pytest.raises(ValueError, match="existing"):
            weights.install_one(asset, root, stop=Event(), progress=lambda n: None, client=client)


def test_cloud_lost_acknowledgement_cannot_charge_twice(tmp_path):
    seen = []

    def handle(request):
        seen.append(request)
        raise httpx.ReadTimeout("lost", request=request)

    args = {
        "key": "dummy:fixture",
        "mode": "text-to-video",
        "payload": {"prompt": "An animated drummer"},
        "prepared": None,
        "receipt": tmp_path / "request.json",
        "signature": "s",
        "dest": tmp_path / "v.mp4",
        "cancelled": lambda: False,
        "progress": lambda _: None,
    }
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(httpx.ReadTimeout):
            cloud.obtain(client, **args)
        with pytest.raises(RuntimeError, match="acknowledgement"):
            cloud.obtain(client, **args)
    assert len(seen) == 1


def test_cloud_video_workflows_preserve_music_and_reuse_receipt(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    drawn = tmp_path / "drawn.mp4"
    ff(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=160x96:r=24:d=4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=523:duration=4",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        source,
    )
    ff(
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=160x96:r=24:d=3",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        drawn,
    )
    submissions = []
    uploads = []
    calls = []
    real_client = httpx.Client

    def provider(req):
        calls.append((req.method, req.url.path))
        if req.url.host == "api.higgsfield.ai":
            assert req.headers["authorization"] == "Key dummy:fixture"
        else:
            assert "authorization" not in req.headers
        if req.url.path == "/files/generate-upload-url":
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://cdn.example/upload",
                    "public_url": "https://cdn.example/input",
                },
            )
        if req.url.path == "/upload":
            upload = tmp_path / f"upload{len(uploads)}.mp4"
            upload.write_bytes(req.read())
            uploads.append(probe(upload))
            return httpx.Response(200)
        if req.url.path.startswith("/kling-video/"):
            body = json.loads(req.read())
            submissions.append(body)
            assert body["resolution"] == "720p" and body["duration"] == 3
            return httpx.Response(200, json={"request_id": "r" + str(len(submissions))})
        if req.url.path.endswith("/status"):
            return httpx.Response(
                200, json={"status": "completed", "video": {"url": "https://cdn.example/drawn.mp4"}}
            )
        if req.url.path == "/drawn.mp4":
            return httpx.Response(200, content=drawn.read_bytes())
        raise AssertionError(req.url)

    monkeypatch.setattr(
        cloud.httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(provider), **kw),
    )
    monkeypatch.setattr(cloud, "credentials", lambda: "dummy:fixture")
    out = tmp_path / "scene.mp4"
    receipt_dir = tmp_path / "receipts"
    options = {
        "start": 0.5,
        "end": 2.25,
        "prompt": "Rebuild as paper cutout animation",
        "progress": lambda _: None,
        "cancelled": lambda: False,
        "receipt_dir": receipt_dir,
    }
    cloud.render_scene(source, out, **options)
    result = probe(out)
    assert result.has_audio and result.has_video and abs(result.duration_s - 1.75) < 0.06
    assert uploads and not uploads[0].has_audio and abs(uploads[0].duration_s - 3) < 0.06
    cloud.render_scene(source, out, **options)
    assert len(submissions) == 1 and len(uploads) == 1
    # Compare actual decoded audio waveforms after the cut, not just stream presence.
    import numpy as np

    def samples(path, start):
        return np.frombuffer(
            ff(
                "-ss",
                start,
                "-i",
                path,
                "-t",
                1,
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "f32le",
                "pipe:1",
            ).stdout,
            dtype="<f4",
        )

    assert np.corrcoef(samples(out, 0.2), samples(source, 0.7))[0, 1] > 0.9
    song = tmp_path / "shot.mp4"
    cloud.generate_shot(
        song,
        prompt="Realistic street performance",
        duration=1.25,
        width=160,
        height=96,
        receipt=tmp_path / "music.json",
        progress=lambda _: None,
        cancelled=lambda: False,
    )
    assert not probe(song).has_audio and abs(probe(song).duration_s - 1.25) < 0.05
    assert len(submissions) == 2 and "video_url" not in submissions[-1] and len(uploads) == 1


def test_credential_changes_stay_in_the_os_store(initialised_db, monkeypatch):
    stored = {}

    class Store:
        def set_password(self, service, key, value):
            stored[(service, key)] = value

        def get_password(self, service, key):
            return stored.get((service, key))

        def delete_password(self, service, key):
            stored.pop((service, key), None)

    monkeypatch.setattr(cinema.config, "_keyring", lambda: Store())
    cinema.clear()
    assert cinema.save_cloud(cinema.CloudKey(credentials="dummy:fixture")) == {"saved": True}
    assert cloud.credentials() == "dummy:fixture"
    assert cinema.remove_cloud() == {"saved": False}
    monkeypatch.setattr(cinema.config, "_keyring", lambda: None)
    with pytest.raises(HTTPException, match="credential store"):
        cinema.save_cloud(cinema.CloudKey(credentials="id:secret"))
    assert not cloud.credentials()


def test_model_download_api_rejects_cross_origin(initialised_db):
    from autoclip.app import create_app
    from fastapi.testclient import TestClient

    client = TestClient(create_app())
    res = client.put(
        "/api/cinema/higgsfield",
        json={"credentials": "dummy:fixture"},
        headers={"Origin": "https://unrelated.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert res.status_code == 403
