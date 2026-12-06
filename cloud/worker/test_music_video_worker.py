"""Real music-video RunPod handler: FFmpeg renders actual files and source audio.

Only external signed Storage GET/PUT transport is simulated. The worker
produces a real H.264 MP4, verifies duration and returns a checked receipt.
"""

from __future__ import annotations

import importlib.util
import math
import shutil
import subprocess
import sys
import wave
from array import array
from pathlib import Path
from uuid import uuid4

import pytest

from cloud import music_video as engine

MODULE = Path(__file__).with_name("handler.py")
spec = importlib.util.spec_from_file_location("music_worker_handler", MODULE)
handler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handler)


def create_media(tmp_path):
    song = tmp_path / "song.wav"
    with wave.open(str(song), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(
            array(
                "h", (int(11000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(8000 * 4))
            ).tobytes()
        )
    colors = []
    for color in ("red", "blue"):
        file = tmp_path / (color + ".mp4")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=160x90:r=15",
                "-t",
                "5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(file),
            ],
            check=True,
            timeout=30,
        )
        colors.append(file)
    return song, colors


def test_handler_process_generates_real_music_edit(tmp_path, monkeypatch):
    song, colors = create_media(tmp_path)
    owner, job, song_id, first, second = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    def path(identifier, ext):
        return f"{owner}/uploads/{identifier}.{ext}"

    assets = [
        {"id": str(song_id), "media_type": "audio", "path": path(song_id, "wav")},
        {"id": str(first), "media_type": "video", "path": path(first, "mp4")},
        {"id": str(second), "media_type": "video", "path": path(second, "mp4")},
    ]
    actual = {assets[0]["path"]: song, assets[1]["path"]: colors[0], assets[2]["path"]: colors[1]}
    for item in assets:
        item["source_url"] = (
            f"https://tests.supabase.co/storage/v1/object/sign/autoclip-media/{item['path']}?token=private"
        )
    grade = engine.adaptive_grade(
        {"brightness": 0.41, "contrast": 0.39, "saturation": 0.3, "highlights": 0, "shadows": 0},
        "vibrant",
    )
    shots = [
        {
            "id": str(uuid4()),
            "source_id": str(first),
            "start": 0,
            "end": 2,
            "source_start": 0,
            "transition": "cut",
            "transition_seconds": 0,
            "grade": grade,
        },
        {
            "id": str(uuid4()),
            "source_id": str(second),
            "start": 2,
            "end": 4,
            "source_start": 0,
            "transition": "dissolve",
            "transition_seconds": 0.4,
            "grade": grade,
        },
    ]
    document = {
        "version": 2,
        "type": "music_video",
        "song_id": str(song_id),
        "duration": 4,
        "style": "cinematic",
        "look": "vibrant",
        "shots": shots,
        "captions": [{"id": str(uuid4()), "start": 1, "end": 2, "text": "Hear the song"}],
        "captions_enabled": True,
    }
    manifest = {
        "assets": assets,
        "timeline": document,
        "resolution": "1080p",
        "aspect": "16:9",
        "codec": "h264",
        "format": "mp4",
    }
    output = f"{owner}/outputs/{job}.mp4"
    payload = {
        "operation": "music-video",
        "job_id": str(job),
        "output_path": output,
        "output_url": f"https://tests.supabase.co/storage/v1/object/upload/sign/autoclip-media/{output}?token=private",
        "output_format": "mp4",
        "music": manifest,
        "max_source_seconds": 5,
    }
    monkeypatch.setenv("SUPABASE_URL", "https://tests.supabase.co")
    monkeypatch.setitem(
        engine.OUTPUTS,
        "1080p",
        {
            **engine.OUTPUTS["1080p"],
            "long_edge": 320,
        },
    )
    monkeypatch.setitem(sys.modules, "music_video", engine)
    captured = {}

    def from_storage(url, destination, *_args, **_kwargs):
        object_path = url.split("autoclip-media/", 1)[1].split("?", 1)[0]
        shutil.copyfile(actual[object_path], destination)

    def to_storage(url, file, path):
        assert "token=private" in url
        captured[path] = Path(file).read_bytes()
        return {"path": path}

    monkeypatch.setattr(handler, "download", from_storage)
    monkeypatch.setattr(handler, "upload_result", to_storage)
    work = tmp_path / "workspace"
    work.mkdir()
    done = handler.process(payload, work)
    assert done["path"] == output
    assert done["kind"] == "video"
    assert done["shots"] == 2
    assert done["captions_status"] == "generated"
    assert 3.8 < done["duration"] < 4.2
    artifact = tmp_path / "verified.mp4"
    artifact.write_bytes(captured[output])
    assert artifact.stat().st_size > 1000
    streams = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(artifact),
        ],
        timeout=20,
    )
    assert b"video" in streams and b"audio" in streams
    with pytest.raises(ValueError, match="Unowned"):
        handler.process(
            {
                **payload,
                "music": {
                    **manifest,
                    "assets": [
                        {**assets[0], "path": f"{uuid4()}/uploads/{song_id}.wav"},
                        *assets[1:],
                    ],
                },
            },
            work,
        )


def test_paid_receipt_rejects_fake_success():
    doc = {
        "duration": 4,
        "shots": [{"id": str(uuid4())}],
        "captions_enabled": True,
        "captions": [{"start": 1, "end": 2, "text": "Verse"}],
    }
    manifest = {
        "timeline": doc,
        "resolution": "4k",
        "aspect": "9:16",
        "codec": "hevc",
        "format": "mp4",
    }
    actual = {
        "kind": "video",
        "duration": 4,
        "source_seconds": 4,
        "resolution": "4k",
        "aspect": "9:16",
        "codec": "hevc",
        "format": "mp4",
        "shots": 1,
        "captions_status": "generated",
    }
    assert engine.check_worker_receipt({"payload": {"music": manifest}}, actual)["duration"] == 4
    with pytest.raises(ValueError):
        engine.check_worker_receipt(
            {"payload": {"music": manifest}}, {**actual, "resolution": "1080p"}
        )
    with pytest.raises(ValueError):
        engine.check_worker_receipt(
            {"payload": {"music": manifest}}, {**actual, "captions_status": "off"}
        )
