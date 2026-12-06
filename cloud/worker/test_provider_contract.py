"""Real control-plane/worker translations, with object storage and GPU compute offline."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from autoclip.pipeline.ffmpeg import ffmpeg_path, probe

from cloud import core, gateway, providers

# The GPU container exposes these files as siblings in /opt/autoclip.
spec = importlib.util.spec_from_file_location("wire_worker", Path(__file__).with_name("handler.py"))
handler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handler)


@pytest.mark.parametrize(
    "capability", ["runpod-clip", "runpod-podcast", "runpod-scene", "runpod-video", "youtube"]
)
def test_real_order_signed_packet_media_and_receipt(tmp_path, monkeypatch, capability):
    import subprocess

    online = capability == "youtube"
    kind = "runpod-clip" if online else capability
    source_needed = kind != "runpod-video"
    uid, jid = uuid4(), uuid4()
    project = "https://wire.supabase.co"
    endpoint = "verified-worker"
    monkeypatch.setenv("SUPABASE_URL", project)
    monkeypatch.setenv("SUPABASE_SERVER_KEY", "unit-test-server-key")
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path / "studio"))
    monkeypatch.setenv(core.CAPS[kind].model_env, endpoint)
    monkeypatch.setenv("CREDITS_" + kind.upper().replace("-", "_"), "2")
    seed = tmp_path / "seed.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x96:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=485:sample_rate=48000",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(seed),
        ],
        check=True,
    )
    source_path = f"{uid}/uploads/{uuid4()}.mp4"
    output_path = f"{uid}/outputs/{jid}.mp4"
    store, receipts = {}, {}
    if source_needed and not online:
        store[source_path] = seed.read_bytes()
    seconds = 3 if kind in ("runpod-video", "runpod-scene") else 4
    body = core.Order(
        request_id=uuid4(),
        capability=kind,
        funding="company",
        seconds=seconds,
        prompt="x" * 6000 if kind in ("runpod-video", "runpod-scene") else "",
        source_path=source_path if source_needed and not online else None,
        youtube_video_id="abcdefghijk" if online else None,
        aspect="16:9",
        sponsor_ranges=[{"start": 0.2, "end": 2, "label": "Guest"}]
        if kind not in ("runpod-video", "runpod-scene")
        else [],
    )
    assert core.quote(body) == (6 if kind in ("runpod-video", "runpod-scene") else 2)
    job = {"id": jid, "user_id": uid, "capability": kind, "payload": body.model_dump(mode="json")}

    def transport(req):
        path = req.url.path
        if req.url.host == "wire.supabase.co":
            prefix = "/storage/v1/object/"
            assert path.startswith(prefix)
            parts = path[len(prefix) :].split("autoclip-media/", 1)
            branch, name = parts
            if req.method == "POST":
                assert req.headers["apikey"] == "unit-test-server-key"
                if branch == "sign/":
                    assert (
                        name == source_path
                        and name in store
                        and json.loads(req.content)["expiresIn"] == 7200
                    )
                    return httpx.Response(
                        200, json={"signedURL": path[len("/storage/v1") :] + "?token=READ"}
                    )
                assert branch == "upload/sign/" and name == output_path
                return httpx.Response(
                    200, json={"url": path[len("/storage/v1") :] + "?token=WRITE"}
                )
            assert "apikey" not in req.headers and "authorization" not in req.headers
            if req.method == "GET":
                assert (
                    branch == "sign/" and req.url.params["token"] == "READ" and name == source_path
                )
                return httpx.Response(
                    200, content=store[name], headers={"content-type": "video/mp4"}
                )
            assert (
                req.method == "PUT"
                and branch == "upload/sign/"
                and req.url.params["token"] == "WRITE"
            )
            assert name == output_path and req.headers["content-type"] == "video/mp4"
            store[name] = req.read()
            assert len(store[name]) == int(req.headers["content-length"])
            return httpx.Response(200, json={"Key": name})
        assert (
            req.url.host == "api.runpod.ai" and req.headers["authorization"] == "Bearer simulated"
        )
        if req.method == "POST":
            assert path == "/v2/" + endpoint + "/run"
            packet = json.loads(req.content)
            payload = packet["input"]
            assert str(jid) == payload["job_id"] and output_path == payload["output_path"]
            assert not any("key" in k.lower() for k in payload)
            assert packet["policy"]["executionTimeout"] == 1000 * payload["max_runtime_seconds"]
            receipts.update(packet=payload)
            return httpx.Response(200, json={"id": "receipt-1", "status": "IN_QUEUE"})
        assert path == "/v2/" + endpoint + "/status/receipt-1"
        return httpx.Response(200, json={"status": "COMPLETED", "output": receipts["output"]})

    with httpx.Client(transport=httpx.MockTransport(transport)) as network:
        monkeypatch.setattr(gateway.httpx, "post", network.post)
        monkeypatch.setattr(handler.httpx, "put", network.put)
        monkeypatch.setattr(handler.httpx, "stream", network.stream)
        receipt, _ = providers.submit(network, job, "simulated")
        assert receipt == "receipt-1"
        payload = receipts["packet"]

        def generated(folder, out, prompt, sec, aspect, source=None):
            assert len(prompt) == 6000 and sec == 3 and aspect == "16:9"
            if source:
                assert probe(source).duration_s >= sec
            subprocess.run(
                [
                    ffmpeg_path(),
                    "-v",
                    "error",
                    "-i",
                    str(source or seed),
                    "-t",
                    str(sec),
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    str(out),
                ],
                check=True,
            )
            return out

        monkeypatch.setitem(
            sys.modules, "wan", SimpleNamespace(generate_text=generated, generate_scene=generated)
        )

        def online_source(vid, wd, limit):
            assert online and vid == "abcdefghijk" and limit == 4
            output = wd / "online.mp4"
            shutil.copyfile(seed, output)
            return output

        monkeypatch.setattr(handler, "youtube", online_source)
        folder = tmp_path / "render"
        folder.mkdir()
        receipts["output"] = handler.process(payload, folder)
        result = providers.poll(network, {**job, "provider_id": receipt}, "simulated")
        assert result["path"] == output_path and store[output_path].startswith(b"\x00\x00")
        if kind in ("runpod-clip", "runpod-podcast"):
            assert result["source_seconds"] == pytest.approx(probe(seed).duration_s, abs=0.08)
        if kind in ("runpod-video", "runpod-scene"):
            assert result["duration"] == pytest.approx(3, abs=0.08)
            assert result["kind"] == "video"
        finished = tmp_path / "verify.mp4"
        finished.write_bytes(store[output_path])
        measured = probe(finished)
        if kind in ("runpod-video", "runpod-scene"):
            assert measured.duration_s == pytest.approx(3, abs=0.08)
        else:
            assert 1.8 <= measured.duration_s <= 4.2
        receipts["output"] = {"path": source_path}
        with pytest.raises(providers.Rejected):
            providers.poll(network, {**job, "provider_id": receipt}, "simulated")
