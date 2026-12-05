"""Audio release regressions using real FFmpeg measurements and a throwaway database."""

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from autoclip.api import batches
from autoclip.app import create_app
from autoclip.config import ExportSettings
from autoclip.db import store
from autoclip.db.models import Clip, Export, Job, Source
from autoclip.pipeline import captions, export, ffmpeg, loudness
from autoclip.pipeline.reframe.croppath import centre_crop
from fastapi.testclient import TestClient

RATE = 48_000
TARGET = -16


def media(path, audio=None, duration=3):
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=160x90:r=15:d={duration}"]
    if audio:
        command += ["-f", "lavfi", "-i", audio, "-c:a", "aac", "-ar", str(RATE)]
    subprocess.run(
        [*command, "-t", str(duration), "-c:v", "libx264", "-y", str(path)],
        capture_output=True,
        check=True,
    )
    return path


def tone(gain, duration=3):
    return f"sine=f=440:r={RATE}:d={duration},volume={gain}dB"


def meter(path, start=0, duration=2.5):
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-ss",
            str(start),
            "-t",
            str(duration),
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data, _ = json.JSONDecoder().raw_decode(proc.stderr[proc.stderr.rindex("{") :])
    return float(data["input_i"]), float(data["input_tp"])


def assert_matched(path, start):
    integrated, peak = meter(path, start)
    assert integrated == pytest.approx(TARGET, abs=0.6)
    assert peak <= -1.0


def video_hash(path):
    proc = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "hash",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    root = tmp_path_factory.mktemp("audio-fixtures")
    return {
        "intro": media(root / "intro.mp4", tone(12)),
        "body": media(root / "body.mp4", tone(-21)),
        "silent": media(root / "silent.mp4", "anullsrc=r=48000:cl=stereo"),
        "no_audio": media(root / "video.mp4"),
    }


def test_measured_clip_uses_only_trimmed_audio(tmp_path, monkeypatch):
    # A 24 dB step would make measuring the full source produce the wrong clip gain.
    signal = "sine=f=440:r=48000:d=6,volume='if(lt(t,3),2,0.125)':eval=frame"
    source = media(tmp_path / "source.mp4", signal, 6)
    dest = tmp_path / "clip.mp4"
    monkeypatch.setitem(export.RATIOS, "16:9", (160, 90))
    request = export.ExportRequest(
        source,
        dest,
        3.0,
        6.0,
        centre_crop(160, 90, 3),
        [],
        captions.get_style("bold_pop"),
        ratio="16:9",
    )
    export.export_clip(
        request,
        work_dir=tmp_path / "work",
        settings=ExportSettings(
            two_pass_loudness=True, loudness_lufs=TARGET, prefer_hardware_encoder=False
        ),
    )
    assert_matched(dest, 0.1)
    assert ffmpeg.probe(dest).duration_s == pytest.approx(3, abs=0.1)


def test_batch_and_saved_intro_match_without_changing_masters(tmp_path, fixtures, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_NO_WORKER", "1")
    body = fixtures["body"]
    original = hashlib.sha256(body.read_bytes()).digest()
    with TestClient(create_app()) as client:
        assert client.get("/api/settings").json()["export"]["two_pass_loudness"] is False
        source = store.create_source(Source("s", "upload", str(body)))
        job = store.create_job(Job("j", source.id, status="done"))
        store.replace_clips(job.id, [Clip("c", job.id, 0, 3, title="Quiet song")])
        store.create_export(Export("master", "c", str(body)))
        archive = client.post("/api/batch-export", data={"export_ids": '["master"]'})
        assert archive.status_code == 200
        (tmp_path / "original.zip").write_bytes(archive.content)
        with zipfile.ZipFile(tmp_path / "original.zip") as z:
            assert hashlib.sha256(z.read(z.namelist()[0])).digest() == original
        # A pre-upgrade intro version has no explicit loudness metadata.
        legacy = tmp_path / "old-intro.mp4"
        batches.prepend(fixtures["intro"], body, legacy)
        store.create_export(
            Export("legacy", "c", str(legacy), base_export_id="master", intro_name="intro")
        )
        res = client.put(
            "/api/settings", json={"export": {"two_pass_loudness": True, "loudness_lufs": TARGET}}
        )
        assert res.status_code == 200 and res.json()["export"]["two_pass_loudness"]
        assert client.get("/api/settings").json()["export"]["loudness_lufs"] == TARGET
        res = client.post(
            "/api/intro-versions",
            data={"export_ids": '["master"]'},
            files={"intro": ("intro.mp4", fixtures["intro"].read_bytes(), "video/mp4")},
        )
        assert res.status_code == 200, res.text[:300]
        joined = Path(store.get_export(res.json()[0]["id"]).path)
        assert_matched(joined, 0.1)
        assert_matched(joined, 3.1)
        archive = client.post("/api/batch-export", data={"export_ids": '["master","legacy"]'})
        assert archive.status_code == 200, archive.text[:100] if not archive.is_success else ""
        (tmp_path / "matched.zip").write_bytes(archive.content)
        with zipfile.ZipFile(tmp_path / "matched.zip") as z:
            a, b = (Path(z.extract(name, tmp_path / "matched")) for name in z.namelist())
        assert video_hash(a) == video_hash(body)
        assert video_hash(b) == video_hash(legacy)
        assert_matched(a, 0.1)
        assert_matched(b, 0.1)
        assert_matched(b, 3.1)
    assert hashlib.sha256(body.read_bytes()).digest() == original


def test_silence_and_missing_audio(tmp_path, fixtures):
    for key in ("silent", "no_audio"):
        source = fixtures[key]
        out = tmp_path / (key + ".mp4")
        loudness.normalize_copy(source, out, TARGET)
        assert video_hash(source) == video_hash(out)
        if key == "silent":
            assert meter(out)[0] == float("-inf")
        else:
            assert not ffmpeg.probe(out).has_audio
        combined = tmp_path / (key + "-with-body.mp4")
        batches.prepend(source, fixtures["body"], combined, target_lufs=TARGET)
        assert meter(combined, 0.1)[0] == float("-inf")
        assert_matched(combined, 3.1)
