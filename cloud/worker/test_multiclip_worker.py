"""Reproduce the paid multi-highlight defect with real FFmpeg and the clipping pipeline.

Only the external Supabase object transport is intercepted. Every highlight is
selected, reframed and encoded by the real production engine.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

spec = importlib.util.spec_from_file_location(
    "multiclip_worker", Path(__file__).with_name("handler.py")
)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def test_multiple_real_highlights_are_rendered_uploaded_and_reported(tmp_path, monkeypatch):
    from autoclip import config
    from autoclip.pipeline.ffmpeg import ffmpeg_path, ffprobe_path

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Real FFmpeg is necessary for the rendering regression test.")

    # Force short test cuts; this adjusts only the *test's* selection settings.
    settings = config.Settings

    def short_highlights():
        instance = settings()
        instance.clips.min_duration_s = 3.0
        instance.clips.max_duration_s = 4.0
        return instance

    monkeypatch.setattr(config, "Settings", short_highlights)
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path / "workspace"))
    monkeypatch.setenv("SUPABASE_URL", "https://tests.supabase.co")
    video = tmp_path / "real-source.mp4"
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
            "testsrc2=size=128x72:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=417:sample_rate=44100",
            "-t",
            "12",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(video),
        ],
        check=True,
        timeout=60,
    )

    monkeypatch.setattr(worker, "download", lambda url, dest: shutil.copyfile(video, dest))
    uploaded: dict[str, bytes] = {}

    def store(url, content, **_kwargs):
        name = url.split("/autoclip-media/", 1)[1].split("?", 1)[0]
        uploaded[name] = content.read()
        return httpx.Response(200, request=httpx.Request("PUT", url))

    monkeypatch.setattr(worker.httpx, "put", store)
    owner, job = uuid4(), uuid4()
    first = f"{owner}/outputs/{job}.mp4"
    extras = [
        {
            "path": f"{owner}/outputs/{job}-{rank}.mp4",
            "upload_url": f"https://tests.supabase.co/storage/v1/object/upload/sign/"
            f"autoclip-media/{owner}/outputs/{job}-{rank}.mp4?token=private",
        }
        for rank in (2, 3)
    ]
    payload = {
        "job_id": str(job),
        "operation": "clip",
        "source_url": f"https://tests.supabase.co/"
        f"storage/v1/object/sign/autoclip-media/{owner}/uploads/source.mp4?token=private",
        "max_source_seconds": 15,
        "aspect": "9:16",
        "max_clips": 3,
        "output_path": first,
        "output_url": f"https://tests.supabase.co/storage/v1/object/upload/sign/"
        f"autoclip-media/{first}?token=private",
        "clip_outputs": extras,
        "sponsor_ranges": [],
    }
    work = tmp_path / "render"
    work.mkdir()
    receipt = worker.process(payload, work)

    assert receipt["clip_count"] >= 2, "Multi-clip projects must generate more than one clip"
    assert receipt["clip_count"] <= 3
    assert len(receipt["clips"]) == receipt["clip_count"]
    for rank, entry in enumerate(receipt["clips"], start=1):
        expected = first if rank == 1 else extras[rank - 2]["path"]
        assert entry["path"] == expected
        assert entry["end_seconds"] > entry["start_seconds"]
        assert expected in uploaded, "Every reported clip must be uploaded"
        output = tmp_path / f"check-{rank}.mp4"
        output.write_bytes(uploaded[expected])
        duration = subprocess.check_output(
            [
                ffprobe_path(),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(output),
            ],
            timeout=30,
        )
        assert float(duration) > 2.0
