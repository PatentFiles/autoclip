import hashlib
import subprocess
import time
from pathlib import Path

import av
import numpy as np
import pytest
from autoclip.api import restyle as routes
from autoclip.db import store
from autoclip.db.models import Source
from autoclip.pipeline import local_cover, restyle
from autoclip.pipeline.ffmpeg import ffmpeg_path, probe
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image


@pytest.fixture
def media(tmp_path, initialised_db):
    target = tmp_path / "source.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=12:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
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
    store.create_source(
        Source(
            "fixture",
            "upload",
            str(target),
            "Studio fixture",
            duration_s=2,
            width=128,
            height=96,
            fps=12,
        )
    )
    return target


def tracks(path):
    with av.open(str(path)) as movie:
        pts = [float(f.pts * f.time_base) for f in movie.decode(video=0)]
    with av.open(str(path)) as movie:
        audio = hashlib.sha256()
        for packet in movie.demux(audio=0):
            audio.update(bytes(packet))
    return pts, audio.digest()


def app():
    result = FastAPI()
    from autoclip.api import clips, publishing

    result.include_router(routes.router)
    result.include_router(clips.router)
    result.include_router(publishing.router)
    return TestClient(result)


def wait(client, key, kind):
    for _ in range(200):
        row = next(
            r for r in client.get("/api/restyle/renders?kind=" + kind).json() if r["id"] == key
        )
        if row["state"] not in {"running", "queued"}:
            assert row["state"] == "done", row
            return row
        time.sleep(0.1)
    pytest.fail("Render did not finish")


def test_video_and_thumbnail_through_api(media, tmp_path):
    client = app()
    before = client.get("/api/restyle/source/fixture/frame?second=.2").content
    changed = client.get("/api/restyle/source/fixture/frame?second=.2&preset=paper").content
    assert before.startswith(b"\xff\xd8") and changed != before
    assert client.get("/api/restyle/source/fixture/scenes").json()[0]["start"] == 0
    for kind, preset in [("video", "paper"), ("thumbnail", "clay")]:
        created = client.post(
            "/api/restyle/renders",
            json={"source_id": "fixture", "kind": kind, "preset": preset, "headline": "Scene one"},
        )
        assert created.status_code == 202, created.text
        key = created.json()["id"]
        wait(client, key, kind)
        endpoint = f"/api/restyle/renders/{key}"
        response = client.get(endpoint + "/file?download=true")
        assert (
            response.status_code == 200 and "attachment" in response.headers["content-disposition"]
        )
        target = tmp_path / ("out.jpg" if kind == "thumbnail" else "out.mp4")
        target.write_bytes(response.content)
        if kind == "video":
            original, audio = tracks(media)
            actual, actual_audio = tracks(target)
            assert actual == pytest.approx(original, abs=0.0001)
            assert actual_audio == audio
            for _ in range(2):
                saved = client.post(endpoint + "/vault")
                assert saved.status_code == 200, saved.text
            assert Path(store.get_export(key).path).is_file()
            clip_url = "/api/clips/" + key
            clip = client.get(clip_url).json()
            assert clip["caption_style"] == clip["exports"][0]["style"] == "none"
            assert clip["ratio"] == clip["exports"][0]["ratio"] == "source"
            assert client.get(clip_url + "/words").json() == []
            trimmed = client.patch(clip_url, json={"start_s": 0.25, "end_s": 1.5})
            assert trimmed.status_code == 200, trimmed.text
            rerender = client.post(clip_url + "/export", json={"ratio": "source", "style": "none"})
            assert rerender.status_code == 201, rerender.text
            latest = rerender.json()["id"]
            info = probe(Path(store.get_export(latest).path))
            assert (info.width, info.height) == (128, 96)
            assert info.duration_s == pytest.approx(1.25, abs=0.05)
            queued = client.post("/api/publishing-draft/add", json={"exports": {key: latest}})
            assert queued.status_code == 200 and queued.json()["exports"][key] == latest
            assert client.get(f"/api/restyle/source/{key}/cuts").json()[0]["id"] == key
        else:
            assert Image.open(target).size == (128, 96)


def test_neural_temporal_guidance_uses_real_flow_and_resets_on_cut(monkeypatch):
    calls = []

    def fake_anchor(frame, model, prompt, **opts):
        calls.append((model, prompt, opts))
        return Image.fromarray(255 - np.asarray(frame))

    monkeypatch.setattr(local_cover, "generate", fake_anchor)
    style = restyle.GuidedStyle("sunny", "fixture.safetensors")
    first = np.zeros((48, 64, 3), np.uint8)
    first[10:30, 15:35] = 120
    second = np.roll(first, 2, axis=1)
    a = style(first, 0)
    b = style(second, 0.12)
    assert a.shape == b.shape and len(calls) == 1
    assert np.any(b != restyle.style_frame(second, "sunny"))
    style(np.full_like(second, 235), 0.25)
    assert len(calls) == 2 and calls[0][2]["seed"] == calls[1][2]["seed"]


def test_distinct_effects_and_trim(media, tmp_path):
    frame = restyle.frame_at(media, 0.5)
    outputs = {restyle.style_frame(frame, key).tobytes() for key in restyle.PRESETS}
    assert len(outputs) == len(restyle.PRESETS)
    target = tmp_path / "trim.mp4"
    restyle.render_video(media, target, 0.5, 1.5, 2, "clay", None, lambda _: None, lambda: False)
    assert abs(probe(target).duration_s - 1) < 0.03
    assert len(tracks(target)[0]) == 12
    assert (
        app()
        .post("/api/restyle/renders", json={"source_id": "fixture", "preset": "unknown"})
        .status_code
        == 422
    )


def test_variable_rate_silent_source_and_in_frame_trim(tmp_path):
    source = tmp_path / "vfr.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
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
            "-c:v",
            "libx264",
            str(source),
        ],
        check=True,
    )
    output = tmp_path / "vfr-trim.mp4"
    start, end = 0.32, 1.65
    restyle.render_video(
        source,
        output,
        start,
        end,
        probe(source).duration_s,
        "paper",
        None,
        lambda _: None,
        lambda: False,
    )
    with av.open(str(source)) as src, av.open(str(output)) as result:
        times = [float(f.pts * f.time_base) for f in src.decode(video=0)]
        actual = [float(f.pts * f.time_base) for f in result.decode(video=0)]
        assert actual == pytest.approx(
            [0] + [t - start for t in times if start < t < end], abs=0.0001
        )
        assert len(result.streams.audio) == 0
    assert probe(output).duration_s == pytest.approx(end - start, abs=0.002)


@pytest.mark.parametrize("fail", [False, True])
def test_comfy_checkpoint_self_test_on_http_loopback(monkeypatch, fail):
    """Real local HTTP transport and returned image bytes, without fetching diffusion weights."""
    import io
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []
    png = io.BytesIO()
    Image.new("RGB", (256, 256), "red").save(png, "PNG")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data):
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(200)
            self.send_header(
                "Content-Type", "image/png" if isinstance(data, bytes) else "application/json"
            )
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            seen.append(self.path)
            if self.path.startswith("/object_info/"):
                self.reply(
                    {
                        "CheckpointLoaderSimple": {
                            "input": {"required": {"ckpt_name": [["local.safetensors"]]}}
                        }
                    }
                )
            elif self.path == "/history/render":
                if fail:
                    self.reply(
                        {
                            "render": {
                                "status": {
                                    "status_str": "error",
                                    "messages": [
                                        [
                                            "execution_error",
                                            {
                                                ("exception_message"): (
                                                    "fixture checkpoint incompatible"
                                                )
                                            },
                                        ]
                                    ],
                                }
                            }
                        }
                    )
                else:
                    self.reply(
                        {
                            "render": {
                                "outputs": {
                                    "8": {
                                        "images": [
                                            {
                                                "filename": "result.png",
                                                "subfolder": "",
                                                "type": "temp",
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    )
            elif self.path.startswith("/view?"):
                self.reply(png.getvalue())
            else:
                self.send_error(404)

        def do_POST(self):
            seen.append(self.path)
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/upload/image":
                assert "multipart/form-data" in self.headers["Content-Type"] and b"image/png" in raw
                assert b'name="subfolder"' in raw and b"autoclip" in raw
                self.reply({"subfolder": "autoclip", "name": "input.png", "type": "temp"})
            elif self.path == "/prompt":
                graph = json.loads(raw)["prompt"]
                assert graph["2"]["inputs"]["image"] == "autoclip/input.png [temp]"
                assert graph["1"]["inputs"]["ckpt_name"] == "local.safetensors"
                assert (
                    graph["6"]["inputs"]["steps"] == 4
                    and graph["8"]["class_type"] == "PreviewImage"
                )
                self.reply({"prompt_id": "render"})
            else:
                self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(local_cover, "ADDRESSES", (f"http://127.0.0.1:{srv.server_port}",))
        client = app()
        assert client.get("/api/restyle/models").json()["models"] == ["local.safetensors"]
        reply = client.post("/api/restyle/models/test", json={"model": "local.safetensors"})
        if fail:
            assert (
                reply.status_code == 422
                and "fixture checkpoint incompatible" in reply.json()["detail"]
            )
        else:
            assert reply.status_code == 200 and reply.json()["verified"]
            assert any(path.startswith("/view?") for path in seen)
        assert {"/upload/image", "/prompt", "/history/render"} <= set(seen)
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join()


def test_delayed_video_remains_synced_with_original_audio(tmp_path):
    media = tmp_path / "audio-first.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-itsoffset",
            "0.5",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x128:rate=10:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=425:duration=1.5",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(media),
        ],
        check=True,
    )
    output = tmp_path / "audio-first-restyled.mp4"
    duration = probe(media).duration_s
    original, audio = tracks(media)
    assert original[0] == pytest.approx(0.5, abs=0.002)
    restyle.render_video(
        media, output, 0, duration, duration, "suburban", None, lambda _: None, lambda: False
    )
    actual, restyled_audio = tracks(output)
    assert actual == pytest.approx(original, abs=0.002)
    assert restyled_audio == audio
