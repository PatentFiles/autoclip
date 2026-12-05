"""Exercise the local thumbnail fallback against a genuine tail-indexed phone-style MOV."""

import io
import re
import subprocess

import httpx
import pytest
from autoclip.api import drive_frame
from autoclip.pipeline.ffmpeg import ffmpeg_path
from fastapi import HTTPException
from PIL import Image


def test_tail_indexed_rotated_mov(monkeypatch, tmp_path):
    source = tmp_path / "landscape.mov"
    phone = tmp_path / "phone.mov"
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=8",
            "-c:v",
            "mjpeg",
            "-q:v",
            "3",
            str(source),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-display_rotation",
            "90",
            "-i",
            str(source),
            "-map",
            "0:v",
            "-c",
            "copy",
            str(phone),
        ],
        check=True,
    )
    raw = phone.read_bytes()
    assert raw.rfind(b"moov") > raw.index(b"mdat")
    blocks = []
    monkeypatch.setattr(drive_frame, "BLOCK_BYTES", 96 * 1024)

    def drive(request):
        assert request.url.host == "www.googleapis.com"
        assert request.url.params["alt"] == "media"
        assert request.headers["Authorization"] == "Bearer fixture"
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["Range"])
        start, end = map(int, match.groups())
        blocks.append((start, end))
        return httpx.Response(
            206,
            content=raw[start : end + 1],
            headers={"Content-Range": f"bytes {start}-{end}/{len(raw)}"},
        )

    with httpx.Client(
        transport=httpx.MockTransport(drive), headers={"Authorization": "Bearer fixture"}
    ) as http:
        jpeg = drive_frame.extract_drive_frame(
            http, "sample", {"mimeType": "video/quicktime", "size": str(len(raw))}
        )
    with Image.open(io.BytesIO(jpeg)) as result:
        assert result.format == "JPEG"
        assert result.height > result.width
        assert max(result.size) <= drive_frame.MAX_EDGE
        assert len(result.getcolors(1_000_000)) > 30
    assert any(end == len(raw) - 1 for _, end in blocks)
    assert sum(end + 1 - start for start, end in blocks) < len(raw)


def test_provider_access_failure_is_preserved():
    with (
        httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(403))) as http,
        pytest.raises(HTTPException) as error,
    ):
        drive_frame.extract_drive_frame(http, "revoked", {"mimeType": "video/mp4", "size": "100"})
    assert error.value.status_code == 403


def test_oversize_server_ignoring_range_is_bounded():
    def respond(request):
        return httpx.Response(200, headers={"Content-Length": str(drive_frame.MAX_BYTES + 1)})

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as http,
        pytest.raises(HTTPException) as error,
    ):
        drive_frame.extract_drive_frame(http, "large", {"mimeType": "video/mp4"})
    assert error.value.status_code == 422
