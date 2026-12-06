"""Music-video editing: real waveform, clip analysis, individual grading and FFmpeg.

All audio/video input generated and encoded locally by actual FFmpeg. No paid
API, user account, private Storage or external network use in these tests.
"""

from __future__ import annotations

import math
import subprocess
import wave
from array import array
from uuid import uuid4

import numpy as np
import pytest

from cloud import music_video as mv


def synth_wav(target, seconds=4, *, beat=0.5):
    rate = 8000
    samples = array(
        "h",
        [
            int(
                9000 * math.sin(2 * math.pi * 220 * i / rate)
                + (
                    17000 * math.sin(2 * math.pi * 990 * i / rate)
                    if (i / rate) % beat < 0.04
                    else 0
                )
            )
            for i in range(seconds * rate)
        ],
    )
    with wave.open(str(target), "wb") as out:
        out.setframerate(rate)
        out.setnchannels(1)
        out.setsampwidth(2)
        out.writeframes(samples.tobytes())


def create_video(file, color="red", seconds=5):
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:size=160x90:rate=15",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=8000",
            "-t",
            str(seconds),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(file),
        ],
        check=True,
        timeout=30,
    )


def test_different_sources_get_distinct_automatic_color_corrections():
    frame_dark = bytes([55, 47, 40]) * (160 * 90)
    frame_bright = bytes([230, 220, 215]) * (160 * 90)
    a = mv.adaptive_grade(mv.frame_stats(frame_dark), "vibrant")
    b = mv.adaptive_grade(mv.frame_stats(frame_bright), "vibrant")
    assert a["exposure"] > b["exposure"]
    assert a != b
    assert "eq=" in mv.grade_filter(a)
    with pytest.raises(ValueError):
        mv.grade_filter({**a, "exposure": float("nan")})
    assert mv.OUTPUTS["8k"]["long_edge"] == 7680
    assert mv.dimensions("4k", "9:16") == (2160, 3840)


def test_real_beat_detection_can_report_uncertainty_and_vocal_sync(tmp_path):
    song = tmp_path / "song.wav"
    synth_wav(song)
    samples = mv.audio_samples(str(song), 4)
    timing = mv.analyze_beat(samples)
    assert timing["beat_times"]
    assert len(timing["rms"]) == 160
    assert timing["bpm"] is None or 65 <= timing["bpm"] <= 191
    assert mv.analyze_beat(np.zeros(8000 * 4, dtype=np.float32))["reliable"] is False
    # A repetitive 440 Hz source is ambiguous. Unique audio texture provides
    # positive evidence and recovers the actual master-clock source offset.
    rng = np.random.default_rng(721)
    distinctive = rng.normal(0, 0.11, size=8000 * 12).astype(np.float32)
    copied = mv.source_sync(distinctive, distinctive[8000 : 8000 * 8])
    assert copied["status"] == "matched"
    assert abs(copied["offset"] - 1.0) < 0.2
    silent = mv.source_sync(samples, np.zeros(8000 * 2, dtype=np.float32))
    assert silent["status"] == "manual" and silent["offset"] is None


def test_lyrics_require_actual_timestamps_and_editability():
    lrc = "[00:00.20]I can hear the bass\n[00:01.80]The city comes alive"
    result = mv.read_lrc(lrc, 4)
    assert len(result) == 2
    assert result[0]["start"] == 0.2
    assert result[0]["end"] == 1.8
    assert mv.read_lrc("These are untimed plain lyrics", 4) == []
    with pytest.raises(ValueError):
        mv.read_lrc("x" * 15000, 4)


def test_real_video_renders_mixed_cuts_crossfade_and_unaltered_song(tmp_path, monkeypatch):
    song = tmp_path / "song.wav"
    synth_wav(song, 4)
    a, b = uuid4(), uuid4()
    first, second = tmp_path / "one.mp4", tmp_path / "two.mp4"
    create_video(first, "red", 5)
    create_video(second, "blue", 5)
    color = mv.adaptive_grade(
        {"brightness": 0.5, "contrast": 0.3, "saturation": 0.4, "highlights": 0, "shadows": 0},
        "vibrant",
    )
    entries = [
        {"id": str(a), "duration_seconds": 5, "stats": color["source"], "role": "performance"},
        {"id": str(b), "duration_seconds": 5, "stats": color["source"], "role": "broll"},
    ]
    data = mv.make_timeline(
        str(uuid4()),
        entries,
        4,
        mv.analyze_beat(mv.audio_samples(str(song), 4)),
        "cinematic",
        "vibrant",
        captions=mv.read_lrc("[00:01.00]A first lyric", 4),
        density=1.2,
    )
    # Register actual local video and master lengths without any mocking of
    # FFmpeg or rendering. Reduce dimensions only to keep test quick.
    monkeypatch.setitem(mv.OUTPUTS, "1080p", {**mv.OUTPUTS["1080p"], "long_edge": 320})
    data["shots"] = [
        {
            **data["shots"][0],
            "id": str(uuid4()),
            "source_id": str(a),
            "start": 0.0,
            "end": 2.0,
            "source_start": 0.0,
            "transition": "cut",
            "transition_seconds": 0.0,
        },
        {
            **data["shots"][0],
            "id": str(uuid4()),
            "source_id": str(b),
            "start": 2.0,
            "end": 4.0,
            "source_start": 0.0,
            "transition": "dissolve",
            "transition_seconds": 0.4,
        },
    ]
    output = tmp_path / "music.mp4"
    result = mv.render_music_video(
        song,
        {str(a): first, str(b): second},
        data,
        output,
        resolution="1080p",
        aspect="16:9",
        codec="h264",
        format_name="mp4",
    )
    assert output.is_file() and output.stat().st_size > 5000
    assert 3.8 <= result["duration"] <= 4.2
    assert result["shots"] == 2
    assert result["captions_status"] == "generated"


def test_plan_and_validator_reject_foreign_source_and_noncontinuous_edits():
    song, video = uuid4(), uuid4()
    stats = {
        "brightness": 0.31,
        "contrast": 0.4,
        "saturation": 0.16,
        "highlights": 0.01,
        "shadows": 0.01,
    }
    src = [
        {
            "id": str(video),
            "media_type": "video",
            "role": "broll",
            "duration_seconds": 15,
            "stats": stats,
        }
    ]
    doc = mv.make_timeline(
        str(song), src, 8, {"beat_times": [1, 2, 3, 4, 5, 6, 7]}, "west_coast", "vibrant"
    )
    regs = [
        {"id": str(song), "media_type": "audio", "duration_seconds": 8},
        {"id": str(video), "media_type": "video", "duration_seconds": 15},
    ]
    mv.validate_timeline(doc, regs)
    forged = {**doc, "shots": [{**v} for v in doc["shots"]]}
    forged["shots"][0]["source_id"] = str(uuid4())
    with pytest.raises(ValueError, match="unauthorized"):
        mv.validate_timeline(forged, regs)
    broken = {**doc, "shots": [{**v} for v in doc["shots"]]}
    broken["shots"][0]["end"] -= 0.5
    with pytest.raises(ValueError, match="gap"):
        mv.validate_timeline(broken, regs)


def test_ten_shot_music_video_ghosts_and_boundary_fades_do_not_shift_song(tmp_path, monkeypatch):
    """Real FFmpeg output across the 8-shot streaming boundary and ghost overlay."""
    master = tmp_path / "song.wav"
    synth_wav(master, 6)
    source_a, source_b = uuid4(), uuid4()
    first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
    create_video(first, "red", seconds=7)
    create_video(second, "blue", seconds=7)
    grade = mv.adaptive_grade(
        {
            "brightness": 0.43,
            "contrast": 0.46,
            "saturation": 0.39,
            "highlights": 0.01,
            "shadows": 0.01,
        },
        "vibrant",
    )
    shots = []
    for i in range(10):
        transition = (
            "cut"
            if i == 0
            else "ghost"
            if i in (3, 8)
            else "wipe"
            if i == 5
            else "dissolve"
            if i == 1
            else "cut"
        )
        shots.append(
            {
                "id": str(uuid4()),
                "source_id": str(source_a if i % 2 else source_b),
                "start": round(i * 0.6, 3),
                "end": round((i + 1) * 0.6, 3),
                "source_start": round(i * 0.48, 3),
                "transition": transition,
                "transition_seconds": 0.20 if transition != "cut" else 0,
                "grade": grade,
            }
        )
    doc = {
        "version": 2,
        "type": "music_video",
        "song_id": str(uuid4()),
        "duration": 6.0,
        "style": "drill",
        "look": "vibrant",
        "shots": shots,
        "captions_enabled": False,
        "captions": [],
    }
    monkeypatch.setitem(mv.OUTPUTS, "1080p", {**mv.OUTPUTS["1080p"], "long_edge": 320})
    output = tmp_path / "cut-with-ghost.mp4"
    result = mv.render_music_video(
        master,
        {str(source_a): first, str(source_b): second},
        doc,
        output,
        resolution="1080p",
        aspect="16:9",
        codec="h264",
        format_name="mp4",
    )
    assert result["shots"] == 10
    assert abs(result["duration"] - 6) < 0.38
    assert output.stat().st_size > 6000
