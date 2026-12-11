"""Acceptance tests for ordered takes, long-song sync and exact master export."""

from __future__ import annotations

import json
import math
import subprocess
from uuid import uuid4

import numpy as np
import pytest
from autoclip.pipeline.boundaries import refine
from autoclip.pipeline.transcript import Transcript, Word

from cloud import music_video as mv

STATS = {
    "brightness": 0.5,
    "contrast": 0.3,
    "saturation": 0.4,
    "highlights": 0,
    "shadows": 0,
}


def test_ordered_takes_are_grouped_numerically():
    names = ["10.mp4", "5-1.mp4", "2.mp4", "5.mp4", "5-2.mp4"]
    videos = [
        {"id": str(uuid4()), "name": name, "duration_seconds": 5, "stats": STATS, "role": "broll"}
        for name in names
    ]
    doc = mv.make_timeline(
        str(uuid4()), videos, 12, {"beat_times": list(range(1, 12))}, "pop", "natural", ordered=True
    )
    groups = [
        mv.clip_group(next(v["name"] for v in videos if v["id"] == s["source_id"]))
        for s in doc["shots"]
    ]
    assert groups == sorted(groups)
    assert set(groups) == {2, 5, 10}
    assert doc["shots"][0]["start"] == 0
    assert doc["shots"][-1]["end"] == 12
    assert mv.clip_group("Clip 5 - Take 2.mp4") == 5
    assert mv.clip_group("5/second-camera.mov") == 5
    with pytest.raises(ValueError, match="cover the whole song"):
        mv.make_timeline(str(uuid4()), videos, 16, {}, "pop", "natural", ordered=True)


def test_long_song_alignment_and_repeated_music_uncertainty():
    rng = np.random.default_rng(8721)
    song = rng.normal(0, 0.12, size=8000 * 135).astype(np.float32)
    offset = 112.375
    first = int(offset * 8000)
    camera = song[first : first + 8000 * 12] * 0.6
    answer = mv.source_sync(song, camera)
    assert answer["status"] == "matched"
    assert abs(answer["offset"] - offset) <= 0.02
    loop = song[: 8000 * 12]
    repeated = mv.source_sync(np.tile(loop, 4), loop)
    assert repeated["status"] == "manual"
    assert repeated["offset"] is None


def test_word_padding_never_truncates_final_selected_word():
    words = [
        Word(text="Opening.", start=0.5, end=0.9),
        Word(text="Whole", start=1.0, end=1.3),
        Word(text="sentence.", start=9.6, end=10.0),
        Word(text="Next.", start=10.1, end=10.6),
    ]
    transcript = Transcript(words=words)
    clip = refine(transcript, 1, 2, min_duration_s=8.0, max_duration_s=9.0)
    assert clip is not None
    assert clip.start_s <= 1.0
    assert clip.end_s >= 10.0 - 1e-7
    assert clip.duration_s <= 9.0 + 1e-7


def test_fractional_master_lossless_and_visible_title(tmp_path, monkeypatch):
    song = tmp_path / "master.wav"
    camera = tmp_path / "take.mp4"
    output = tmp_path / "export.mp4"
    mv._ff(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=3.417",
        "-ac",
        "2",
        "-c:a",
        "pcm_s24le",
        song,
    )
    mv._ff(
        "-f",
        "lavfi",
        "-i",
        "color=black:size=160x90:rate=30:duration=5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        camera,
    )
    duration = mv.media_duration(song)
    source = str(uuid4())
    doc = mv.make_timeline(
        str(uuid4()),
        [{"id": source, "duration_seconds": 5, "role": "broll", "stats": STATS}],
        duration,
        {"beat_times": [0.49, 1.03, 1.52, 2.03, 2.56]},
        "pop",
        "natural",
        density=1.5,
    )
    doc["titles"] = [
        {
            "id": str(uuid4()),
            "text": "DIRECTED BY",
            "start": 0.8,
            "end": 2.0,
            "font": "DejaVu Sans",
            "effect": "none",
            "size": 170,
            "color": "#ffffff",
            "background": "#000000",
            "opacity": 1,
            "background_opacity": 0,
            "x": 50,
            "y": 50,
        }
    ]
    monkeypatch.setitem(mv.OUTPUTS, "1080p", {**mv.OUTPUTS["1080p"], "long_edge": 320})
    result = mv.render_music_video(
        song,
        {source: camera},
        doc,
        output,
        resolution="1080p",
        aspect="16:9",
        codec="h264",
        format_name="mp4",
    )
    assert result["audio_fidelity"] == "lossless_alac"
    assert result["title_count"] == 1
    assert mv.audio_fingerprint(song) == mv.audio_fingerprint(output)
    assert mv.audio_stream(output)["codec_name"] == "alac"
    assert mv.audio_stream(output)["sample_rate"] == "48000"
    assert mv.audio_stream(output)["channels"] == 2
    video = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-show_streams",
                "-of",
                "json",
                str(output),
            ]
        )
    )["streams"][0]
    fps = float(video["r_frame_rate"].split("/")[0]) / float(video["r_frame_rate"].split("/")[1])
    assert int(video["nb_read_packets"]) == math.ceil(duration * fps - 1e-7)

    def brightness(at):
        frame = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(at),
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-",
            ]
        )
        return np.count_nonzero(np.frombuffer(frame, dtype=np.uint8) > 200)

    assert brightness(1.2) > brightness(0.2) + 20
