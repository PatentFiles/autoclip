"""Exercise the shipping worker with real FFmpeg media and in-memory storage transport."""

import importlib.util
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

spec = importlib.util.spec_from_file_location("worker", Path(__file__).with_name("handler.py"))
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


@pytest.mark.parametrize("op", ["podcast", "clip"])
def test_source_to_output(tmp_path, monkeypatch, op):
    from autoclip.pipeline.ffmpeg import ffmpeg_path, ffprobe_path

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Worker binary tools not on PATH")
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("SUPABASE_URL", "https://test.supabase.co")
    seed = tmp_path / "seed.mp4"
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=16",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:r=48000",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(seed),
        ],
        check=True,
    )
    monkeypatch.setattr(worker, "download", lambda url, dest: shutil.copyfile(seed, dest))
    receipt = {}

    def upload(url, content, **kwargs):
        receipt["content"] = content.read()
        return httpx.Response(200, request=httpx.Request("PUT", url))

    monkeypatch.setattr(worker.httpx, "put", upload)
    i = str(uuid4())
    owner = str(uuid4())
    path = f"{owner}/outputs/{i}.mp4"
    payload = {
        "job_id": i,
        "operation": op,
        "max_source_seconds": 6,
        "source_url": f"https://test.supabase.co/storage/v1/object/sign/autoclip-media/{owner}/uploads/a.mp4?token=private",
        "output_url": f"https://test.supabase.co/storage/v1/object/upload/sign/autoclip-media/{path}?token=private",
        "output_path": path,
        "aspect": "9:16",
        "sponsor_ranges": [{"start": 0.2, "end": 1.7, "label": "Partner"}],
    }
    root = tmp_path / "task"
    root.mkdir()
    receipt_info = worker.process(payload, root)
    assert receipt_info["path"] == path
    assert receipt_info["source_seconds"] == pytest.approx(3, abs=0.08)
    rendered = tmp_path / "verify.mp4"
    rendered.write_bytes(receipt["content"])
    probe = subprocess.check_output(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(rendered),
        ]
    )
    assert float(probe) >= 1.5


def test_invalid_storage_scope(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    for url in [
        "https://other.invalid/storage/v1/object/sign/autoclip-media/u/i?x=y",
        "https://example.supabase.co/storage/v1/object/sign/other/u/i?x=y",
    ]:
        with pytest.raises(ValueError):
            worker.storage_url(url, "GET")
