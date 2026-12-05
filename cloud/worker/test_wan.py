"""Exercise the GPU boundary and timing with small real media and no paid resources."""

import importlib.util
import socket
import subprocess
from contextlib import nullcontext
from pathlib import Path

import httpx
import numpy as np
import pytest
from autoclip.pipeline.ffmpeg import ffmpeg_path, probe

spec = importlib.util.spec_from_file_location(
    "test_gpu_adapter", Path(__file__).with_name("wan.py")
)
wan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wan)


def still(path, seconds, width=160, height=96):
    wan.ff(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c=red:s={width}x{height}:r=24:d={seconds}",
            "-c:v",
            "libx264",
            path,
        ]
    )


def test_verified_volume_and_isolated_comfy_process(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    model = wan.model_id(False)
    monkeypatch.setitem(wan.cinema_models.MODELS, model, ())
    monkeypatch.setenv("WAN_MODELS_DIR", str(models))
    with pytest.raises(ValueError, match="prepare-models"):
        wan.ready_volume(models, model)
    wan.prepare(models, model)
    wan.ready_volume(models, model)
    comfy = tmp_path / "upstream"
    comfy.mkdir()
    # A lightweight private HTTP fixture exercises the real child process startup
    # including sanitised environment, dedicated loopback port and shutdown.
    (comfy / "main.py").write_text(
        """import json,sys,os
from http.server import BaseHTTPRequestHandler,HTTPServer
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  self.send_response(200);self.end_headers()
  self.wfile.write(json.dumps({"devices":[{"type":"cuda","vram_total":10000}],"secret":os.getenv("WORKER_TEST_SECRET","")}).encode())
HTTPServer(("127.0.0.1",int(sys.argv[sys.argv.index("--port")+1])),H).serve_forever()
""",
        encoding="utf8",
    )
    monkeypatch.setenv("WAN_COMFY_HOME", str(comfy))
    monkeypatch.setenv("WORKER_TEST_SECRET", "must not reach sidecar")
    old = wan.music_diffusion.ADDRESSES
    with wan.comfy(tmp_path, model):
        address = wan.music_diffusion.ADDRESSES[0]
        with httpx.Client(trust_env=False) as client:
            assert client.get(address + "/system_stats").json()["secret"] == ""
        assert (address,) == wan.cinema_motion.ADDRESSES
    assert old == wan.music_diffusion.ADDRESSES and not list(tmp_path.glob("wan-comfy-*"))
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", int(address.rsplit(":", 1)[1]))) != 0


def test_text_assembly_calls_real_wan_graph_builder(tmp_path, monkeypatch):
    monkeypatch.setattr(wan, "comfy", lambda *_: nullcontext())
    lengths = []

    def sampler(out, **cfg):
        assert cfg["model"] == "wan21_t2v_1_3b"
        workflow = wan.music_diffusion.graph(
            cfg["model"],
            {"diffusion": "unet", "encoder": "encoder", "vae": "vae"},
            cfg["prompt"],
            cfg["seed"],
            cfg["width"],
            cfg["height"],
            cfg["duration"],
        )
        assert (
            workflow["8"]["inputs"]["denoise"] == 1
            and workflow["6"]["inputs"]["height"] > workflow["6"]["inputs"]["width"]
        )
        lengths.append(cfg["duration"])
        still(out, cfg["duration"])

    monkeypatch.setattr(wan.music_diffusion, "generate_shot", sampler)
    monkeypatch.setenv("WAN_TEXT_MODEL", "wan21_t2v_1_3b")
    target = tmp_path / "final.mp4"
    assert (
        wan.generate_text(tmp_path, target, "A clay singer under a streetlight", 7, "9:16")
        == target
    )
    assert lengths == [3.5, 3.5] and wan.frame_count(target) == 168
    assert probe(target).height == 1280 and not probe(target).has_audio


def test_scene_uses_quoted_prefix_and_original_audio(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    wan.ff(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x96:r=24:d=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=470:sample_rate=48000:duration=6",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            source,
        ]
    )
    target = tmp_path / "out.mp4"
    monkeypatch.setattr(wan, "comfy", lambda *_: nullcontext())

    def sampler(guide, out, **cfg):
        assert abs(probe(guide).duration_s - 2) < 0.05
        assert cfg["end"] == 2 and cfg["start"] == 0 and wan.frame_count(guide) == 48
        graph = wan.cinema_motion.workflow(
            {"diffusion": "model", "text": "enc", "vae": "vae"},
            cfg["prompt"],
            480,
            480,
            33,
            7,
            control="guide.mp4",
        )
        assert any(n["class_type"] == "WanVaceToVideo" for n in graph.values())
        assert any(n["class_type"] == "Canny" for n in graph.values())
        still(out, 2)

    monkeypatch.setattr(wan.cinema_motion, "render_scene", sampler)
    assert wan.generate_scene(tmp_path, target, "Paper cut performance", 2, "1:1", source) == target
    assert wan.frame_count(target) == 48 and probe(target).width == probe(target).height

    def waveform(path):
        buf = subprocess.check_output(
            [
                ffmpeg_path(),
                "-v",
                "error",
                "-i",
                str(path),
                "-t",
                "1.8",
                "-map",
                "0:a:0",
                "-ar",
                "48000",
                "-ac",
                "1",
                "-f",
                "f32le",
                "pipe:1",
            ]
        )
        return np.frombuffer(buf, np.float32)

    assert np.corrcoef(waveform(target), waveform(source))[0, 1] > 0.98
    with pytest.raises(ValueError, match="full number of seconds"):
        wan.generate_scene(tmp_path, target, "test", 8, "16:9", source)
    with pytest.raises(ValueError, match="20 seconds"):
        wan.generate_text(tmp_path, target, "test", 21, "16:9")
