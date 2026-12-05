import json
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from autoclip.api import music_videos as api
from autoclip.db import store
from autoclip.db.models import Source
from autoclip.pipeline import ffmpeg, music_diffusion, music_edit
from fastapi import HTTPException


@pytest.fixture()
def song(initialised_db, tmp_path):
    import wave

    rate = 22050
    duration = 8.71
    t = np.arange(round(rate * duration)) / rate
    # Percussive 120 BPM test song plus a pitched melody, generated from scratch.
    sound = np.sin(2 * np.pi * 234 * t) * 0.12 + np.cos(2 * np.pi * 85 * t) * 0.5 * np.exp(
        -(t % 0.5) * 35
    )
    path = tmp_path / "stage mix (April's edit).wav"
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, rate, len(t), "NONE", "not compressed"))
        f.writeframes((sound * 32000).astype("<i2").tobytes())
    store.create_source(
        Source("song", "upload", str(path), title="Stage mix", duration_s=duration, has_video=False)
    )
    return path


def new_song(engine="wan21_t2v_1_3b"):
    return api.create(
        "default",
        api.Concept(
            source_id="song",
            title="Performance",
            idea="A drummer in a warehouse.\nAt dawn the door opens.\nAt night the band plays.",
            style="clay",
            engine=engine,
        ),
    )


def wait(key):
    for _ in range(500):
        item = api.project("default", key)
        if item["state"] not in {"running", "queued"}:
            return item
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for music generation")


def stub_movie(path, frames, color):
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:size=128x96:rate=24",
            "-frames:v",
            str(frames),
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )


def test_plan_local_cloud_requires_consent_and_resumes(song, monkeypatch):
    # No cloud service or checkpoint is needed to prepare and revise the storyboard.
    from autoclip.api import studio

    cfg = new_song("higgsfield-kling-flash")
    assert cfg["bpm"] is not None and 100 < cfg["bpm"] < 135
    assert len(cfg["shots"]) >= 2 and cfg["shots"][0]["start"] == 0
    assert any("At dawn" in s["prompt"] for s in cfg["shots"]) and any(
        "At night" in s["prompt"] for s in cfg["shots"]
    )
    assert cfg["shots"][-1]["end"] == pytest.approx(cfg["duration"]) and cfg[
        "duration"
    ] == pytest.approx(8.71, abs=0.002)
    for a, b in zip(cfg["shots"], cfg["shots"][1:], strict=False):
        assert a["end"] == b["start"]
    assert cfg["remaining_shots"] == len(cfg["shots"])
    assert cfg["cloud_billable_seconds"] >= cfg["duration"]
    other = studio.create_profile(studio.Identity(name="Second"))["id"]
    with pytest.raises(HTTPException, match="profile"):
        api.project(other, cfg["id"])
    with pytest.raises(HTTPException, match="Confirm"):
        api.render("default", cfg["id"], api.Render(revision=cfg["revision"]))
    import autoclip.api.cinema as cinema

    monkeypatch.setattr(cinema, "require_engine", lambda *args: None)
    calls = []

    def provider(path, item, shot, progress, cancelled, receipt):
        calls.append((shot["id"], receipt))
        if len(calls) == 2:
            raise ValueError("provider disconnected")
        stub_movie(path, shot["frames"], "red" if shot["index"] == 1 else "blue")
        progress(0.9)

    monkeypatch.setattr(api, "generate", provider)
    key = cfg["id"]
    api.render("default", key, api.Render(revision=cfg["revision"], cloud_confirmed=True))
    first = wait(key)
    assert first["state"] == "failed" and first["shots"][0]["state"] == "done"
    api.render("default", key, api.Render(revision=first["revision"], cloud_confirmed=True))
    final = wait(key)
    assert final["state"] == "done", final
    assert calls[0][0] == "shot-0001" and [s for s, _ in calls].count("shot-0001") == 1
    assert calls[1] == calls[2]  # Paid retries send the same persistent receipt path.
    assert final["remaining_shots"] == 0 and final["progress"] == 100
    d = api.directory("default", key)
    out = api.master(d, final)
    info = ffmpeg.probe(out)
    assert info.has_audio and info.has_video and (info.width, info.height) == (1280, 720)
    assert abs(info.duration_s - final["duration"]) <= 1 / 24 + 0.002

    def audio(p):
        return np.frombuffer(
            subprocess.check_output(
                [
                    ffmpeg.ffmpeg_path(),
                    "-v",
                    "error",
                    "-i",
                    str(p),
                    "-map",
                    "0:a:0",
                    "-ac",
                    "1",
                    "-ar",
                    "22050",
                    "-f",
                    "s16le",
                    "pipe:1",
                ]
            ),
            dtype="<i2",
        )

    before, after = audio(song), audio(out)
    n = min(len(before), len(after))
    assert n > len(before) - 500 and np.corrcoef(before[:n], after[:n])[0, 1] > 0.99
    vault = api.vault("default", key)
    assert store.get_export(vault["export_id"]).path == str(out)
    assert api.vault("default", key) == vault
    with pytest.raises(HTTPException, match="changed"):
        api.patch("default", key, api.Edits(revision=1, title="stale"))
    edited = api.patch(
        "default",
        key,
        api.Edits(
            revision=final["revision"],
            shots=[api.ShotEdit(id="shot-0001", prompt="Paper puppets dancing.")],
        ),
    )
    assert edited["remaining_shots"] == 1 and out.is_file()
    changed = api.patch(
        "default", key, api.Edits(revision=edited["revision"], engine="wan22_ti2v_5b")
    )
    assert (
        changed["remaining_shots"] == len(changed["shots"])
        and changed["shots"][0]["prompt"] == "Paper puppets dancing."
    )


@pytest.mark.parametrize("engine", list(music_diffusion.ENGINES))
def test_native_graph_roundtrip(engine, tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.parse import urlsplit

    native, vae, latent, fps, _ = music_diffusion.ENGINES[engine]
    nodes = {
        node: {"input": {"required": {}}}
        for node in (
            "KSampler",
            "UNETLoader",
            "CLIPLoader",
            "VAELoader",
            "CLIPTextEncode",
            "ModelSamplingSD3",
            "VAEDecode",
            "SaveWEBM",
            latent,
        )
    }
    for node, key, value in [
        ("UNETLoader", "unet_name", native),
        ("CLIPLoader", "clip_name", music_diffusion.ENCODER),
        ("VAELoader", "vae_name", vae),
    ]:
        nodes[node]["input"]["required"][key] = [["Wan/" + value]]
    sample = tmp_path / "actual.webm"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=24",
            "-t",
            "0.56",
            "-c:v",
            "libvpx-vp9",
            "-threads",
            "1",
            str(sample),
        ],
        check=True,
    )
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/object_info":
                return self.reply(200, nodes)
            if url.path == "/history/id":
                return self.reply(
                    200,
                    {
                        "id": {
                            "outputs": {
                                "10": {
                                    "images": [
                                        {
                                            "filename": "out.webm",
                                            "subfolder": "tmp",
                                            "type": "output",
                                        }
                                    ]
                                }
                            }
                        }
                    },
                )
            if url.path == "/view":
                return self.reply(200, sample.read_bytes())
            self.reply(404, {})

        def do_POST(self):
            if self.path != "/prompt":
                return self.reply(404, {})
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.reply(200, {"prompt_id": "id"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(music_diffusion, "ADDRESSES", (f"http://127.0.0.1:{srv.server_port}",))
        assert music_diffusion.probe_engine(engine)["ready"]
        out = tmp_path / "graded.mp4"
        music_diffusion.generate_shot(
            out,
            prompt="A clay drummer plays in a miniature room",
            model=engine,
            duration=0.5,
            width=832,
            height=480,
            seed=8,
            progress=lambda x: None,
            cancelled=lambda: False,
        )
        # The complete storyboard conformer can take the untouched WebM and
        # make its final frame-accurate MP4 in a single encode.
        native_file = tmp_path / "untouched.webm"
        music_diffusion.generate_shot(
            native_file,
            prompt="A clay drummer",
            model=engine,
            duration=0.5,
            width=832,
            height=480,
            seed=8,
            progress=lambda x: None,
            cancelled=lambda: False,
        )
        assert native_file.read_bytes() == sample.read_bytes()
        g = seen[0]["prompt"]
        assert g["1"]["inputs"]["unet_name"] == "Wan/" + native and g["6"]["class_type"] == latent
        assert g["6"]["inputs"]["length"] % 4 == 1
        assert g["4"]["inputs"]["text"].startswith("A clay") and ffmpeg.probe(
            out
        ).duration_s == pytest.approx(0.5, abs=0.001)
        if engine == "wan22_ti2v_5b":
            assert g["6"]["inputs"]["vae"] == ["3", 0]
    finally:
        srv.shutdown()
        thread.join()
        srv.server_close()


def test_paid_single_shot_then_free_local_assembly(song, monkeypatch):
    import autoclip.api.cinema as cinema

    cfg = new_song("higgsfield-kling-flash")
    key = cfg["id"]
    attempts = []
    monkeypatch.setattr(cinema, "require_engine", lambda kind, model: None)

    def render(out, item, shot, progress, cancelled, receipt):
        attempts.append(shot["id"])
        stub_movie(out, shot["frames"], "green")

    monkeypatch.setattr(api, "generate", render)
    with pytest.raises(HTTPException, match="Confirm"):
        api.render(
            "default", key, api.Render(revision=cfg["revision"], shot_id=cfg["shots"][0]["id"])
        )
    for shot in cfg["shots"]:
        body = api.Render(revision=cfg["revision"], shot_id=shot["id"], cloud_confirmed=True)
        api.render("default", key, body)
        cfg = wait(key)
        assert (
            cfg["state"] == "draft"
            and Path(api.shot_file("default", key, shot["id"]).path).is_file()
        )
        assert attempts.count(shot["id"]) == 1
        # Requesting that same preview again incurs no request, even without confirmation.
        api.render("default", key, api.Render(revision=cfg["revision"], shot_id=shot["id"]))
        assert attempts.count(shot["id"]) == 1
    assert cfg["remaining_shots"] == 0 and cfg["cloud_billable_seconds"] == 0

    def unavailable(*args):
        raise AssertionError("Offline assembly must never check a GPU or paid service")

    monkeypatch.setattr(cinema, "require_engine", unavailable)
    monkeypatch.setattr(api, "generate", unavailable)
    api.render("default", key, api.Render(revision=cfg["revision"]))
    assert wait(key)["state"] == "done"


def test_original_aac_packets_and_fractional_tail(song, tmp_path):
    source = tmp_path / "master.m4a"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-i",
            str(song),
            "-t",
            "1.27",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
    )
    duration, _, shots = music_edit.storyboard(source, "Dancers step into daylight.", "paper", 22)
    assert abs(duration - 1.27) < 0.002 and len(shots) == 1
    (tmp_path / "shots").mkdir()
    s = shots[0]
    s["asset"] = "source.mp4"
    stub_movie(tmp_path / "shots" / s["asset"], s["frames"], "purple")
    final = tmp_path / "final.mp4"
    music_edit.assemble(tmp_path, source, shots, duration, final)

    def packet_hashes(path):
        data = subprocess.check_output(
            [
                ffmpeg.ffprobe_path(),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_packets",
                "-show_entries",
                "packet=data_hash",
                "-show_data_hash",
                "sha256",
                "-of",
                "json",
                str(path),
            ]
        )
        return [v["data_hash"] for v in json.loads(data)["packets"]]

    assert packet_hashes(source) == packet_hashes(final)
