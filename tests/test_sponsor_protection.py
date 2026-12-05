"""Sponsor read guards through podcast rendering, generated highlights, and manual trims."""

import asyncio
import subprocess
import time
import wave

import numpy as np
import pytest
from autoclip.api import clips as clip_api
from autoclip.api import podcasts, studio
from autoclip.db import store
from autoclip.db.models import Clip, Job, new_id
from autoclip.pipeline import highlights, podcast, sponsorship
from autoclip.pipeline.ffmpeg import ffmpeg_path
from autoclip.pipeline.runner import PipelineRunner
from autoclip.pipeline.transcript import Segment, Transcript, Word
from fastapi import FastAPI
from fastapi.testclient import TestClient


def wait_for(f, done):
    for _ in range(120):
        response = f()
        if done(response):
            return response
        time.sleep(0.15)
    pytest.fail("Timed out waiting for " + str(response))


def test_reviewed_sponsor_read_survives_episode_and_short(initialised_db, tmp_path, monkeypatch):
    # Disclosure and CTA are separated by a long intentional pause (or product shot).
    rate = 16_000
    t = np.arange(rate * 8) / rate
    signal = np.sin(2 * np.pi * 380 * t) * 0.4
    keep = ((t >= 1) & (t < 1.5)) | ((t >= 3.1) & (t < 3.6)) | ((t >= 5.4) & (t < 5.9))
    recording = tmp_path / "host.wav"
    with wave.open(str(recording), "wb") as fp:
        fp.setparams((1, 2, rate, 0, "NONE", ""))
        fp.writeframes(np.asarray(signal * keep * 32767, dtype="<i2").tobytes())
    cues = Transcript(
        segments=[
            Segment("This episode is sponsored by Test Co.", 3.1, 3.6),
            Segment("Use our code.", 5.4, 5.9),
        ]
    )
    monkeypatch.setattr("autoclip.pipeline.transcribe.transcribe", lambda *args, **kwargs: cues)
    app = FastAPI()
    for router in (studio.router, podcasts.router, clip_api.router):
        app.include_router(router)
    with TestClient(app) as client:
        pid = client.post("/api/studio/profiles", json={"name": "Sponsor QA"}).json()["id"]
        base = f"/api/studio/profiles/{pid}/podcasts"
        sid = client.post(base, json={"title": "Episode"}).json()["id"]
        episode = f"{base}/{sid}"
        with recording.open("rb") as raw:
            track = client.post(episode + "/tracks", files={"file": ("host.wav", raw)}).json()[
                "tracks"
            ][0]["id"]
        sponsor = episode + "/sponsors/" + track
        assert client.get(sponsor + "/recording").content[:4] == b"RIFF"
        assert client.post(sponsor + "/scan").status_code == 202
        report = wait_for(
            lambda: client.get(sponsor).json(), lambda s: s["scan"]["status"] == "done"
        )
        assert report["scan"]["suggestions"] == [
            {"cue": "This episode is sponsored by Test Co.", "start": 3.1, "end": None}
        ]
        body = {
            "main": track,
            "title": "Episode",
            "tracks": [{"id": track, "role": "shared"}],
            "padding": 0,
            "min_silence": 0.3,
        }
        assert client.post(episode + "/render", json=body).status_code == 422
        invalid = {
            "revision": report["revision"],
            "ranges": [{"label": "Product", "start": 3.1, "end": 30}],
        }
        assert client.put(sponsor, json=invalid).status_code == 422
        protected = {**invalid, "ranges": [{"label": "Test Co", "start": 3.0, "end": 6.0}]}
        assert client.put(sponsor, json=protected).status_code == 200
        assert client.put(sponsor, json=protected).status_code == 409
        res = client.post(episode + "/render", json=body)
        assert res.status_code == 202, res.text
        state = wait_for(
            lambda: client.get(episode).json(), lambda s: s["status"] in {"done", "failed"}
        )
        assert state["status"] == "done", state
        out = state["result"]
        assert out["duration"] == pytest.approx(3.5, abs=0.05)
        source = store.get_source(out["source_id"])
        (read,) = sponsorship.read_ranges(source.id)
        assert read["end"] - read["start"] == pytest.approx(3)
        assert read["start"] == pytest.approx(0.5, abs=0.05)
        raw = subprocess.check_output(
            [
                ffmpeg_path(),
                "-v",
                "error",
                "-i",
                source.path,
                "-f",
                "f32le",
                "-ac",
                "1",
                "-ar",
                str(rate),
                "pipe:1",
            ]
        )
        audio = np.frombuffer(raw, dtype="<f4")

        def rms(a, b):
            vals = audio[int((read["start"] + a) * rate) : int((read["start"] + b) * rate)]
            return np.mean(vals**2) ** 0.5

        assert rms(0.18, 0.43) > 0.12 and rms(1, 1.7) < 0.005 and rms(2.5, 2.8) > 0.12

        job = store.create_job(Job(id=new_id(), source_id=source.id))
        transcript = Transcript(
            words=[Word("host", 0.09, 0.4), Word("sponsor", 0.7, 0.8), Word("code", 3, 3.3)]
        )

        async def candidate(*args, **kwargs):
            return [Clip(new_id(), job.id, 0, 1.6)]

        monkeypatch.setattr(highlights, "detect", candidate)
        runner = PipelineRunner(job, source)
        (clip,) = asyncio.run(runner._stage_highlights(transcript, []))
        assert clip.end_s == pytest.approx(read["end"])
        assert (clip.start_word, clip.end_word) == (0, 2)
        res = client.patch("/api/clips/" + clip.id, json={"end_s": 2})
        assert res.status_code == 422 and "protected" in res.text
        assert store.get_clip(clip.id).end_s == clip.end_s


def test_silent_sponsor_keeps_primary_only_even_with_rotation():
    cam = {"id": "primary", "duration": 6, "role": "off", "width": 120, "start": 0, "rate": 1}
    other = {**cam, "id": "secondary"}
    mic = {**cam, "width": 0, "id": "mic", "role": "shared"}
    settings = {
        "sponsor_ranges": [{"label": "Sponsor", "start": 1.99, "end": 4.02}],
        "remove_silence": True,
        "padding": 0,
        "threshold_db": -40,
        "min_silence": 0.5,
        "rotate_shared": True,
        "angle_seconds": 2,
    }
    shots = podcast.decisions([cam, other, mic], cam, {"mic": np.zeros(300)}, settings)
    assert shots == [(59, 121, "primary")]
    mapped = sponsorship.map_ranges(settings["sponsor_ranges"], shots, 30)[0]
    assert mapped["start"] == 0 and mapped["end"] == pytest.approx(62 / 30)


def test_touching_reads_length_cap_and_cue_end():
    ranges = [
        {"label": "First", "start": 10.0, "end": 15.0},
        {"label": "Next", "start": 15.0, "end": 18.0},
    ]
    transcript = Transcript(words=[Word(str(i), i, i + 0.7) for i in range(40)])
    clips = [
        Clip(new_id(), "job", 2.0, 10.0),
        Clip(new_id(), "job", 11.0, 12.0),
        Clip(new_id(), "job", 10.5, 14.5),
        Clip(new_id(), "job", 13.0, 16.0),
        Clip(new_id(), "job", 20.0, 25.0),
    ]
    safe = sponsorship.protect_clips(clips, ranges, transcript, 6.0)
    assert [(c.start_s, c.end_s) for c in safe] == [(2, 10), (10, 15), (20, 25)]
    assert [c.rank for c in safe] == [1, 2, 3]
    assert (safe[1].start_word, safe[1].end_word) == (10, 14)
    results = sponsorship.suggest(
        [
            Segment("A word from our sponsor.", 12, 15),
            Segment("Back to the show.", 27, 30),
            Segment("Thanks to today's sponsor.", 70, 73),
        ],
        90,
    )
    assert [(r["start"], r["end"]) for r in results] == [(12, 27), (70, None)]


def test_scan_silent_camera_uses_selected_microphone_and_offset(
    initialised_db, tmp_path, monkeypatch
):
    video = tmp_path / "primary.mp4"
    mic = tmp_path / "voice.wav"
    subprocess.run(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=96x64:r=30:d=3",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=340:duration=1",
            str(mic),
        ],
        check=True,
    )

    def speech(path, *args, **kwargs):
        # Recording starts 1s late. The aligned scan includes the silent leading second.
        pcm = np.frombuffer(
            subprocess.check_output(
                [
                    ffmpeg_path(),
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-ar",
                    "8000",
                    "-ac",
                    "1",
                    "-f",
                    "f32le",
                    "pipe:1",
                ]
            ),
            dtype="<f4",
        )
        assert len(pcm) == pytest.approx(24_000, abs=2)
        assert np.max(np.abs(pcm[:6000])) < 0.001 < np.max(np.abs(pcm[10_000:13_000]))
        return Transcript(
            segments=[Segment("Sponsored", 1.2, 1.4), Segment("by Example.", 1.4, 1.6)]
        )

    monkeypatch.setattr("autoclip.pipeline.transcribe.transcribe", speech)
    app = FastAPI()
    app.include_router(studio.router)
    app.include_router(podcasts.router)
    with TestClient(app) as client:
        pid = client.post("/api/studio/profiles", json={"name": "Silent camera QA"}).json()["id"]
        base = f"/api/studio/profiles/{pid}/podcasts"
        episode = base + "/" + client.post(base, json={"title": "Late mic"}).json()["id"]
        for media in (video, mic):
            with media.open("rb") as file:
                tt = client.post(episode + "/tracks", files={"file": (media.name, file)}).json()[
                    "tracks"
                ]
        cam, voice = (r["id"] for r in tt)
        sponsor = episode + "/sponsors/" + cam
        mix = [
            {"id": cam, "role": "off", "offset": 0},
            {"id": voice, "role": "shared", "offset": 1},
        ]
        assert client.post(sponsor + "/scan", json={"tracks": mix}).status_code == 202
        report = wait_for(
            lambda: client.get(sponsor).json(), lambda s: s["scan"]["status"] != "scanning"
        )
        assert report["scan"]["status"] == "done", report
        assert report["scan"]["suggestions"][0]["start"] == 1.2
        assert (
            report["scan"]["review_audio"] and client.get(sponsor + "/dialogue").status_code == 200
        )
        assert (
            client.put(
                sponsor, json={"revision": report["revision"], "ranges": [], "dismissed": [1.2]}
            ).status_code
            == 200
        )


def test_portrait_sponsor_export_keeps_both_edge_labels(tmp_path):
    from autoclip.db.models import Source
    from autoclip.pipeline import captions, export

    video = tmp_path / "edge-labels.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=gray:s=320x180:r=30:d=1,drawbox=0:0:36:180:color=red:t=fill,"
            "drawbox=284:0:36:180:color=blue:t=fill",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )
    source = Source(id="v", path=str(video), type="upload", width=320, height=180, has_audio=False)
    clip = Clip(new_id(), "job", 0, 1)
    crop = sponsorship.framed_read(source, clip, [{"start": 0.2, "end": 0.8}])
    assert crop.segments[0].fit
    assert sponsorship.framed_read(source, clip, [{"start": 1, "end": 2}]) is None
    request = export.ExportRequest(
        video,
        tmp_path / "portrait.mp4",
        0,
        1,
        crop,
        [],
        captions.get_style("none"),
        has_audio=False,
    )
    graph = export.build_video_filtergraph(request, subtitle_name=None)
    raw = subprocess.check_output(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-i",
            str(video),
            "-filter_complex",
            graph,
            "-map",
            "[vout]",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    frame = np.frombuffer(raw, dtype="uint8").reshape(1920, 1080, 3)
    assert frame[960, 50, 0] > 180 and frame[960, 50, 2] < 60
    assert frame[960, 1030, 2] > 180 and frame[960, 1030, 0] < 60


def test_read_in_partial_final_frame_is_kept():
    cam = {"id": "cam", "duration": 1.017, "role": "shared", "width": 100, "start": 0, "rate": 1}
    ranges = [{"label": "End card", "start": 1.001, "end": 1.017}]
    shots = podcast.decisions(
        [cam],
        cam,
        {"cam": np.zeros(51)},
        {
            "remove_silence": True,
            "threshold_db": -40,
            "min_silence": 0.1,
            "padding": 0,
            "sponsor_ranges": ranges,
        },
    )
    assert shots == [(30, 31, "cam")]
    assert sponsorship.map_ranges(ranges, shots, 30)[0]["end"] == pytest.approx(1 / 30)


def test_multiple_cues_inside_one_whisper_segment():
    text = "Hello. This episode is sponsored by Acme. Check it out. Now back to the show."
    words = [Word(t, i, i + 0.5) for i, t in enumerate(text.split())]
    cues = sponsorship.transcript_cues(Transcript(words=words, segments=[Segment(text, 0, 15)]), 15)
    assert len(cues) == 1 and cues[0]["start"] == 1 and cues[0]["end"] == 10
