"""Exercise the native video graph and its desktop route with an isolated Comfy HTTP peer."""

import hashlib
import json
import subprocess
import threading
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import av
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from autoclip.api import restyle
from autoclip.db import store
from autoclip.db.models import Source
from autoclip.pipeline import cinema_motion as motion
from autoclip.pipeline.ffmpeg import ffmpeg_path, probe


def source(tmp_path, duration=1.375):
    target = tmp_path / "capture.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=128x96:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=417:sample_rate=48000:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        check=True,
    )
    return target


def audio_digest(path):
    with av.open(str(path)) as media:
        return hashlib.sha256(b"".join(bytes(p) for p in media.demux(audio=0))).hexdigest()


@pytest.fixture
def comfy(tmp_path, monkeypatch):
    info = {n: {} for n in motion.BASE_NODES}
    for n, k, options in (
        ("UNETLoader", "unet_name", [f"VACE/{motion.MODELS['wan-vace-1.3b']}"]),
        ("CLIPLoader", "clip_name", [motion.TEXT_WEIGHTS[0]]),
        ("VAELoader", "vae_name", [motion.VAE]),
    ):
        info[n] = {"input": {"required": {k: [options]}}}

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, payload, kind="application/json"):
            data = json.dumps(payload).encode() if kind == "application/json" else payload
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlparse(self.path)
            if path.path.startswith("/object_info"):
                if path.path.endswith("UNETLoader"):
                    self.reply({"UNETLoader": info["UNETLoader"]})
                else:
                    self.reply(info)
            elif path.path.startswith("/history/"):
                graph = self.server.graph
                count = graph["7"]["inputs"]["length"]
                if self.server.fail:
                    self.reply(
                        {
                            "remote": {
                                "status": {
                                    "status_str": "error",
                                    "messages": [
                                        [
                                            "execution_error",
                                            {"exception_message": "CUDA memory exhausted"},
                                        ]
                                    ],
                                }
                            }
                        }
                    )
                    return
                self.reply(
                    {
                        "remote": {
                            "outputs": {
                                "11": {
                                    "images": [
                                        {
                                            "filename": str(i) + ".png",
                                            "subfolder": "tmp",
                                            "type": "temp",
                                        }
                                        for i in range(count)
                                    ]
                                }
                            }
                        }
                    }
                )
            elif path.path == "/view":
                i = int(parse_qs(path.query)["filename"][0].split(".")[0])
                dims = self.server.graph["7"]["inputs"]
                out = BytesIO()
                Image.new("RGB", (dims["width"], dims["height"]), (200, i * 6 % 255, 31)).save(
                    out, "PNG"
                )
                self.reply(out.getvalue(), "image/png")
            else:
                self.send_error(404)

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/upload/image":
                msg = BytesParser(policy=policy.default).parsebytes(
                    ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + data
                )
                parts = {
                    p.get_param("name", header="content-disposition"): p for p in msg.iter_parts()
                }
                f = parts["image"]
                name = f.get_filename()
                (tmp_path / name).write_bytes(f.get_payload(decode=True))
                self.server.uploads.append(tmp_path / name)
                self.reply(
                    {
                        "name": name,
                        "subfolder": parts["subfolder"].get_content(),
                        "type": parts["type"].get_content(),
                    }
                )
            elif self.path == "/prompt":
                self.server.graph = json.loads(data)["prompt"]
                self.reply({"prompt_id": "remote"})
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    server.graph = {}
    server.fail = False
    server.uploads = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(motion, "ADDRESSES", [f"http://127.0.0.1:{server.server_port}"])
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_full_motion_scene_through_local_http(comfy, initialised_db, tmp_path, monkeypatch):
    from autoclip.api import cinema

    movie = source(tmp_path)
    data = probe(movie)
    store.create_source(
        Source(
            "scene",
            "upload",
            str(movie),
            "Original",
            duration_s=data.duration_s,
            width=128,
            height=96,
        )
    )
    checks = []
    monkeypatch.setattr(
        cinema, "require_engine", lambda purpose, model: checks.append((purpose, model))
    )
    app = FastAPI()
    app.include_router(restyle.router)
    client = TestClient(app)
    assert len(client.get("/api/restyle/motion-presets").json()) == 6
    assert motion.probe_engine("wan-vace-1.3b")["ready"]
    assert not motion.probe_engine("wan-vace-14b")["ready"]
    opts = {
        "kind": "video",
        "source_id": "scene",
        "engine": "motion",
        "model": "wan-vace-1.3b",
        "preset": "clay",
        "seed": 14,
        "prompt": "bright green stage",
    }
    created = client.post("/api/restyle/renders", json=opts)
    assert created.status_code == 202, created.text
    key = created.json()["id"]
    for _ in range(150):
        item = next(r for r in client.get("/api/restyle/renders").json() if r["id"] == key)
        if item["state"] not in ("running", "queued"):
            break
        time.sleep(0.10)
    assert item["state"] == "done", item
    assert item["seed"] == 14 and checks == [("motion", "wan-vace-1.3b")]
    assert len(comfy.uploads) == 1 and not probe(comfy.uploads[0]).has_audio
    graph = comfy.graph
    assert (
        graph["7"]["inputs"]["control_video"] == ["14", 0] and graph["14"]["class_type"] == "Canny"
    )
    assert graph["8"]["inputs"]["denoise"] == 1 and "control_masks" not in graph["7"]["inputs"]
    assert (
        "plasticine" in graph["4"]["inputs"]["text"]
        and "green stage" in graph["4"]["inputs"]["text"]
    )
    response = client.get(f"/api/restyle/renders/{key}/file")
    assert response.status_code == 200
    generated = tmp_path / "actual.mp4"
    generated.write_bytes(response.content)
    assert probe(generated).duration_s == pytest.approx(data.duration_s, abs=0.025)
    assert audio_digest(movie) == audio_digest(generated)
    with av.open(str(generated)) as media:
        frames = list(media.decode(video=0))
        color = frames[0].to_image().getpixel((50, 40))
        assert color[0] > 180 and color[2] < 50 and len(frames) == 22
    saved = client.post(f"/api/restyle/renders/{key}/vault")
    assert saved.status_code == 200, saved.text
    assert (
        "Claymation" in store.get_clip(key).title
        and store.get_clip_edit(key).caption_style == "none"
    )


def test_remote_model_failure_and_cloud_consent(comfy, initialised_db, tmp_path, monkeypatch):
    movie = source(tmp_path)
    data = probe(movie)
    store.create_source(
        Source(
            "scene",
            "upload",
            str(movie),
            "Original",
            duration_s=data.duration_s,
            width=128,
            height=96,
        )
    )
    app = FastAPI()
    app.include_router(restyle.router)
    client = TestClient(app)
    response = client.post(
        "/api/restyle/renders",
        json={
            "kind": "video",
            "source_id": "scene",
            "engine": "motion",
            "model": "higgsfield-kling-flash",
            "preset": "paper",
        },
    )
    assert response.status_code == 422 and "Confirm" in response.json()["detail"]
    assert not comfy.uploads
    comfy.fail = True
    with pytest.raises(ValueError, match="CUDA memory"):
        motion.generate_shot(
            tmp_path / "failed.mp4",
            prompt="animated",
            model="wan-vace-1.3b",
            duration=0.45,
            width=128,
            height=96,
            seed=3,
        )
    assert (
        not (tmp_path / "failed.mp4").exists() and "control_video" not in comfy.graph["7"]["inputs"]
    )


def test_continuous_shot_windows_and_cut_resets(tmp_path, monkeypatch):
    src = source(tmp_path, 11)
    # Simulate a detected camera change at 7.1s. The last short window remains on
    # the source clock and references from the first camera never leak to the second.
    cuts = [(0.25, 3.675, 0), (3.675, 7.10, 0), (7.10, 10.88, 1)]
    monkeypatch.setattr(motion, "_timeline", lambda *args: cuts)
    calls = []

    def generated(out, **opts):
        calls.append((opts["start"], opts["duration"], opts["seed"], bool(opts["reference"])))
        if opts["reference"]:
            assert Image.open(opts["reference"]).size == (128, 96)
        subprocess.run(
            [
                ffmpeg_path(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=red:size=128x96:rate=16",
                "-t",
                str(opts["duration"]),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(out),
            ],
            check=True,
        )

    monkeypatch.setattr(motion, "generate_shot", generated)
    out = tmp_path / "assembly.mp4"
    motion.render_scene(
        src,
        out,
        start=0.25,
        end=10.88,
        model="wan-vace-1.3b",
        seed=4,
        prompt="clay",
        progress=lambda _: None,
        cancelled=lambda: False,
    )
    assert [(call[2], call[3]) for call in calls] == [(4, False), (4, True), (5, False)]
    assert probe(out).duration_s == pytest.approx(10.63, abs=0.1) and probe(out).has_audio


def test_silent_vfr_guide_and_cut_on_audio_clock(comfy, tmp_path):
    """A cut between source frames uses the picture on screen at that time."""
    import numpy as np
    from autoclip.pipeline.restyle import frame_at

    src = tmp_path / "vfr.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=20:duration=2",
            "-vf",
            "select='lt(t,1)+not(mod(n,4))'",
            "-fps_mode",
            "vfr",
            "-an",
            "-c:v",
            "libx264",
            str(src),
        ],
        check=True,
    )
    start, end = 0.333, 1.687
    result = tmp_path / "silent.mp4"
    motion.render_scene(
        src,
        result,
        start=start,
        end=end,
        prompt="paper",
        model="wan-vace-1.3b",
        seed=42,
        progress=lambda _: None,
        cancelled=lambda: False,
    )
    info = probe(result)
    assert not info.has_audio and info.duration_s == pytest.approx(end - start, abs=0.004)
    assert len(comfy.uploads) == 1
    with av.open(str(comfy.uploads[0])) as uploaded:
        guidance = list(uploaded.decode(video=0))
    for index in (0, 4, 12, 19):
        expected = frame_at(src, start + index / 16).astype("float32")
        actual = guidance[index].to_ndarray(format="bgr24").astype("float32")
        assert np.mean(abs(actual - expected)) < 8
    assert motion._dimensions(src, "720p") == motion._dimensions(src, "480p")


def test_paid_source_resume_reuses_job_and_receipt(initialised_db, tmp_path, monkeypatch):
    from autoclip.api import cinema
    from autoclip.pipeline import cinema_cloud

    src = source(tmp_path)
    d = probe(src)
    store.create_source(
        Source(
            "vid", "upload", str(src), "Paid test", duration_s=d.duration_s, width=128, height=96
        )
    )
    checked = []
    dirs = []
    monkeypatch.setattr(cinema, "require_engine", lambda purpose, model: checked.append(model))

    def cloud(source_path, out, *, receipt_dir, **kwargs):
        assert (
            isinstance(kwargs["end"], float)
            and "clay" in kwargs["prompt"].lower()
            or "plasticine" in kwargs["prompt"].lower()
        )
        receipt = receipt_dir / "test-provider-receipt.txt"
        dirs.append(receipt_dir)
        if not receipt.exists():
            receipt.write_text("existing-provider-id")
            raise ValueError("Connection timed out. Resume to reconcile this receipt.")
        assert receipt.read_text() == "existing-provider-id"
        out.write_bytes(src.read_bytes())

    monkeypatch.setattr(cinema_cloud, "render_scene", cloud)
    app = FastAPI()
    app.include_router(restyle.router)
    client = TestClient(app)
    created = client.post(
        "/api/restyle/renders",
        json={
            "source_id": "vid",
            "engine": "motion",
            "model": "higgsfield-kling-flash",
            "cloud_confirmed": True,
            "preset": "clay",
        },
    )
    assert created.status_code == 202, created.text
    key = created.json()["id"]

    def finish():
        for _ in range(80):
            row = next(i for i in client.get("/api/restyle/renders").json() if i["id"] == key)
            if row["state"] not in ("queued", "running"):
                return row
            time.sleep(0.03)
        pytest.fail("No terminal render state.")

    assert finish()["state"] == "failed"
    assert client.post("/api/restyle/renders/" + key + "/resume", json={}).status_code == 422
    assert (
        client.post(
            "/api/restyle/renders/" + key + "/resume", json={"cloud_confirmed": True}
        ).status_code
        == 202
    )
    assert finish()["state"] == "done" and dirs[0] == dirs[1]
    assert (
        client.post(
            "/api/restyle/renders/" + key + "/resume", json={"cloud_confirmed": True}
        ).status_code
        == 409
    )
    assert len(dirs) == 2
