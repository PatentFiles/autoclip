"""Use actual FFmpeg to exercise the cloud handoff without signed network requests."""

import json
import shutil
import subprocess

import pytest

from cloud.worker.production import finish


def test_brands_real_video_and_honors_exact_size(tmp_path):
    for name, hz, seconds in [("intro", 400, 0.5), ("music", 220, 0.8), ("outro", 520, 0.5)]:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={hz}:duration={seconds}",
                str(tmp_path / (name + ".wav")),
            ],
            check=True,
        )
    body = tmp_path / "finished.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=192x108:r=30:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=750:duration=2",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(body),
        ],
        check=True,
    )
    used = []

    def get(name, dst, limit):
        asset = tmp_path / (name + ".wav")
        assert limit == asset.stat().st_size
        shutil.copyfile(asset, dst)
        used.append(name)

    def manifest():
        return {
            **{
                k: {"url": k, "size_bytes": (tmp_path / (k + ".wav")).stat().st_size}
                for k in ("intro", "music", "outro")
            },
            "gain_db": -25,
        }

    branded = finish(body, tmp_path, manifest(), get)
    assert branded.is_file() and set(used) == {"intro", "outro", "music"}
    d = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(branded)]
        )
    )
    assert float(d["format"]["duration"]) == pytest.approx(3, abs=0.06)
    assert {s["codec_type"] for s in d["streams"]} == {"audio", "video"}
    assert finish(body, tmp_path, None, get) == body
    item = manifest()
    item["intro"]["size_bytes"] = 129 << 20
    with pytest.raises(ValueError, match="limit"):
        finish(body, tmp_path, item, get)


def test_rejects_overlong_bookend_and_plaintext(tmp_path):
    tone = tmp_path / "long.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono",
            "-t",
            "61",
            str(tone),
        ],
        check=True,
    )

    def get(url, dst, size):
        shutil.copyfile(tone, dst)

    with pytest.raises(ValueError, match="60 seconds"):
        finish(
            tmp_path / "body.mp4",
            tmp_path,
            {"outro": {"size_bytes": tone.stat().st_size, "url": "url"}},
            get,
        )
    # An untrusted playlist must never be interpreted as a recording.
    bad = tmp_path / "nested.m3u8"
    bad.write_text("#EXTM3U\n#EXTINF:1,\nhttps://example.invalid/secret.mp3\n")
    with pytest.raises(subprocess.CalledProcessError):
        finish(
            tmp_path / "body.mp4",
            tmp_path,
            {"intro": {"size_bytes": bad.stat().st_size, "url": "url"}},
            lambda u, dst, n: shutil.copyfile(bad, dst),
        )
