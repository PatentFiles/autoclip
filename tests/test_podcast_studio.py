"""Exercise the browser API and actual FFmpeg/OTIO render with isolated media."""

import subprocess
import time
import wave

import numpy as np
import opentimelineio as otio
import pytest
from autoclip.api import podcasts, studio
from autoclip.pipeline import podcast, podcast_sync
from autoclip.pipeline.ffmpeg import ffmpeg_path
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_offset_matches_unique_speech_and_rejects_ambiguous():
    rng = np.random.default_rng(99061)
    level = rng.random(1500)
    sub = level[153:1200] * 0.6
    offset, rate = podcast_sync.align(level, sub)
    assert offset == pytest.approx(3.06, abs=0.025)
    assert rate == 1
    with pytest.raises(ValueError, match="matched confidently"):
        podcast_sync.align(np.ones(1100), np.ones(1000))


def write_mic(path, begin, end):
    sample_rate = 16000
    t = np.arange(9 * sample_rate) / sample_rate
    # Different speakers isolated on separate tracks, separated by a long gap.
    signal = np.where((t > begin) & (t < end), 0.35 * np.sin(2 * np.pi * 350 * t), 0)
    with wave.open(str(path), "wb") as fp:
        fp.setparams((1, 2, sample_rate, 0, "NONE", ""))
        fp.writeframes(np.asarray(signal * 32767, dtype="<i2").tobytes())


def camera(path, color):
    subprocess.run(
        [
            ffmpeg_path(),
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:s=160x90:r=30:d=9",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def test_multicam_api_render_and_timeline(initialised_db, tmp_path):
    app = FastAPI()
    app.include_router(studio.router)
    app.include_router(podcasts.router)
    with TestClient(app) as client:
        pid = client.post("/api/studio/profiles", json={"name": "Session tests"}).json()["id"]
        other = client.post("/api/studio/profiles", json={"name": "Other profile"}).json()["id"]
        base = f"/api/studio/profiles/{pid}/podcasts"
        session = client.post(base, json={"title": "Two guests"}).json()["id"]
        path = base + "/" + session
        assert client.get(f"/api/studio/profiles/{other}/podcasts/{session}").status_code == 404
        for name, col in [("red.mp4", "red"), ("blue.mp4", "blue")]:
            camera(tmp_path / name, col)
        for name, start, end in [("host.wav", 0.5, 3), ("guest.wav", 5, 8.5)]:
            write_mic(tmp_path / name, start, end)
        tracks = []
        for name in ("red.mp4", "blue.mp4", "host.wav", "guest.wav"):
            with (tmp_path / name).open("rb") as fp:
                res = client.post(path + "/tracks", files={"file": (name, fp)})
            assert res.status_code == 201, res.text
            tracks = res.json()["tracks"]
        a, b, mic1, mic2 = (t["id"] for t in tracks)
        routes = [
            {"id": a, "role": "off", "offset": 0},
            {"id": b, "role": "off", "offset": 0},
            {"id": mic1, "role": a, "offset": 0},
            {"id": mic2, "role": b, "offset": 0},
        ]
        body = {"main": a, "title": "Cut two-camera episode", "tracks": routes}
        wrong = client.post(path + "/render", json={**body, "tracks": routes[:2]})
        assert wrong.status_code == 422, wrong.text
        res = client.post(path + "/render", json=body)
        assert res.status_code == 202, res.text
        for _ in range(400):
            state = client.get(path).json()
            if state["status"] in ("failed", "done"):
                break
            time.sleep(0.2)
        assert state["status"] == "done", state
        result = state["result"]
        assert result["angles"] == 2
        assert 5.5 < result["duration"] < 8.5
        assert result["removed"] > 1
        video = tmp_path / "preview.mp4"
        res = client.get(path + "/files/video?download=true")
        assert res.status_code == 200 and "attachment" in res.headers["content-disposition"]
        video.write_bytes(res.content)
        meta = podcast.media(video)
        assert meta["audio_count"] == 1 and meta["duration"] == pytest.approx(
            result["duration"], abs=0.10
        )
        for moment, channel in [(1.0, 0), (result["duration"] - 0.9, 2)]:
            raw = subprocess.check_output(
                [
                    ffmpeg_path(),
                    "-v",
                    "error",
                    "-ss",
                    str(moment),
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=1:1",
                    "-pix_fmt",
                    "rgb24",
                    "-f",
                    "rawvideo",
                    "pipe:1",
                ]
            )
            assert raw[channel] > 190 and raw[2 - channel] < 50
        tl = otio.adapters.read_from_string(
            client.get(path + "/files/timeline").text, adapter_name="otio_json"
        )
        assert len(tl.tracks) == 2 and tl.duration().to_seconds() == pytest.approx(
            result["duration"]
        )
        assert len(list(tl.tracks[0])) == result["shots"]
        local = podcasts._folder(pid, session)
        assert (local / "dialogue.flac").is_file()
        assert all(c.media_reference.target_url.startswith("file:") for c in tl.tracks[0])
        assert client.post(path + "/render", json=body).status_code == 409
        assert client.get(base).json()[0]["result"]["source_id"] == result["source_id"]


def test_shared_mix_keeps_entire_primary_camera_when_requested():
    main = {"id": "A", "duration": 4, "role": "off", "width": 160, "start": 0, "rate": 1}
    secondary = {**main, "id": "B"}
    mic = {**main, "id": "mic", "role": "shared", "width": 0}
    shots = podcast.decisions(
        [main, secondary, mic], main, {"mic": np.zeros(200)}, {"remove_silence": False}
    )
    assert shots == [(0, 120, "A")]


def test_three_angles_shared_mic_manual_and_sound_sync(tmp_path):
    """One recorder feeds two cameras; the third has no sound and starts late."""
    sr = 16000
    t = np.arange(sr * 9) / sr
    rng = np.random.default_rng(342)
    # Unique, irregular speech-like levels make a realistic sync signal.
    levels = np.repeat(rng.uniform(0.02, 0.5, 9 * 25), sr // 25)
    with wave.open(str(tmp_path / "mix.wav"), "wb") as fp:
        fp.setparams((1, 2, sr, 0, "NONE", ""))
        fp.writeframes(
            np.asarray(levels * np.sin(2 * np.pi * 257 * t) * 32767, dtype="<i2").tobytes()
        )
    tracks = []
    for i, (name, color, lead) in enumerate(
        [("A", "red", 0), ("B", "blue", 0.8), ("C", "lime", 2.2)]
    ):
        file = tmp_path / f"{name}.mp4"
        extra = ["-ss", str(lead), "-i", str(tmp_path / "mix.wav"), "-c:a", "aac"] if i < 2 else []
        subprocess.run(
            [
                ffmpeg_path(),
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color={color}:s=160x90:r=30:d={9 - lead}",
                *extra,
                "-c:v",
                "libx264",
                str(file),
            ],
            check=True,
        )
        tracks.append(
            {
                "id": name,
                "name": name,
                "path": str(file),
                **podcast.media(file),
                "role": "off",
                "stream": 0,
                "offset": [0, None, 2.2][i],
            }
        )
    mic = tmp_path / "mix.wav"
    tracks.append(
        {
            "id": "mix",
            "name": "Shared mic",
            "path": str(mic),
            **podcast.media(mic),
            "role": "shared",
            "stream": 0,
            "offset": None,
        }
    )
    settings = {
        "title": "Three angle mix",
        "main": "A",
        "remove_silence": False,
        "rotate_shared": True,
        "angle_seconds": 2,
    }
    result = podcast.render(tracks, settings, tmp_path, lambda *args: None)
    assert result["angles"] == 3
    offsets = {a["name"]: a["start"] for a in result["alignment"]}
    assert offsets["B"] == pytest.approx(0.8, abs=0.04)
    assert offsets["C"] == 2.2 and offsets["Shared mic"] == pytest.approx(0, abs=0.025)
    assert result["duration"] == pytest.approx(9, abs=0.05)
    final = tmp_path / "episode.mp4"
    for when, channel in [(1.0, 0), (3.0, 2), (5.0, 1), (7.0, 0)]:
        raw = subprocess.check_output(
            [
                ffmpeg_path(),
                "-v",
                "error",
                "-ss",
                str(when),
                "-i",
                str(final),
                "-frames:v",
                "1",
                "-vf",
                "scale=1:1",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
        )
        assert raw[channel] > 190
    timeline = otio.adapters.read_from_file(str(tmp_path / "episode.otio"))
    assert timeline.duration().to_seconds() == pytest.approx(9)
    assert [c.name for c in timeline.tracks[0]][:4] == ["A", "B", "C", "A"]
    assert timeline.tracks[0][2].source_range.start_time.to_seconds() == pytest.approx(1.8)
    # The same irregular waveform survives the encoded output right through cuts.
    rendered_levels = podcast_sync.envelope(final)
    source_levels = podcast_sync.envelope(mic)
    n = min(len(rendered_levels), len(source_levels)) - 3
    assert np.corrcoef(rendered_levels[:n], source_levels[:n])[0, 1] > 0.90


def test_audio_only_episode_renders_clean_m4a_and_audio_timeline(tmp_path):
    mic = tmp_path / "room.wav"
    write_mic(mic, 1, 4)
    track = {
        "id": "room",
        "name": mic.name,
        "path": str(mic),
        **podcast.media(mic),
        "role": "shared",
        "stream": 0,
        "offset": None,
    }
    settings = {
        "title": "Audio interview",
        "main": "room",
        "remove_silence": True,
        "threshold_db": -40,
        "min_silence": 0.7,
        "padding": 0.12,
    }
    result = podcast.render([track], settings, tmp_path, lambda *args: None)
    assert result["kind"] == "audio" and result["angles"] == 0
    audio = podcast.media(tmp_path / "episode.m4a")
    assert audio["width"] == 0 and audio["audio_count"] == 1
    assert 3 < audio["duration"] < 3.5
    timeline = otio.adapters.read_from_file(str(tmp_path / "episode.otio"))
    assert len(timeline.tracks) == 1 and timeline.tracks[0].kind == otio.schema.Track.Kind.Audio
    assert timeline.duration().to_seconds() == pytest.approx(result["duration"])
