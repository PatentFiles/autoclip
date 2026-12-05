import io

import httpx
import pytest
from autoclip.api import drive_previews
from fastapi import HTTPException
from PIL import Image


def preview_bytes(color):
    out = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(out, format="PNG")
    return out.getvalue()


def test_private_preview_authorized_cache_by_account_and_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    fetches = []
    version = ["3"]
    status = [200]

    def serve(req):
        assert req.headers["Authorization"] == "Bearer test-token"
        if req.url.host == "www.googleapis.com":
            return httpx.Response(
                status[0],
                json={
                    "mimeType": "video/quicktime",
                    "version": version[0],
                    "thumbnailLink": "https://lh3.googleusercontent.com/thumb",
                },
            )
        fetches.append(req.url.host)
        return httpx.Response(200, content=preview_bytes("navy"))

    with httpx.Client(
        transport=httpx.MockTransport(serve), headers={"Authorization": "Bearer test-token"}
    ) as http:
        actual = drive_previews.get(http, "artist-a-account", "id")
        with Image.open(io.BytesIO(actual)) as im:
            assert im.format == "JPEG" and im.size == (512, 384)
        assert drive_previews.get(http, "artist-a-account", "id") == actual
        assert fetches == ["lh3.googleusercontent.com"]
        version[0] = "4"
        drive_previews.get(http, "artist-a-account", "id")
        drive_previews.get(http, "artist-b-account", "id")
        assert len(fetches) == 3
        assert len(list(tmp_path.rglob("*.jpg"))) == 2
        status[0] = 404
        with pytest.raises(HTTPException) as error:
            drive_previews.get(http, "artist-a-account", "id")
        assert error.value.status_code == 404
    drive_previews.forget_account("artist-a-account")
    assert len(list(tmp_path.rglob("*.jpg"))) == 1


def test_unsafe_redirect_or_nonimage_uses_frame(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    fallback = []
    jpeg = drive_previews._jpeg(preview_bytes("purple"))

    def frame(http, key, metadata):
        fallback.append(key)
        return jpeg

    monkeypatch.setattr(drive_previews, "extract_drive_frame", frame)
    calls = []

    def serve(req):
        calls.append(req.url.host)
        if req.url.host == "www.googleapis.com":
            return httpx.Response(
                200,
                json={
                    "mimeType": "video/mp4",
                    "version": "1",
                    "thumbnailLink": "https://lh3.googleusercontent.com/"
                    + req.url.path.rsplit("/", 1)[-1],
                },
            )
        assert req.url.host == "lh3.googleusercontent.com"
        if req.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://untrusted.example/file"})
        return httpx.Response(200, content=b"<html>unavailable</html>")

    with httpx.Client(
        transport=httpx.MockTransport(serve), headers={"Authorization": "Bearer token"}
    ) as http:
        for key in ["redirect", "broken"]:
            assert drive_previews.get(http, "account", key) == jpeg
        assert fallback == ["redirect", "broken"]
        assert "untrusted.example" not in calls


def test_trash_and_download_restriction(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))

    def serve(req):
        return httpx.Response(
            200,
            json={
                "mimeType": "video/mp4",
                "trashed": req.url.path.endswith("/trash"),
                "capabilities": {"canDownload": False},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(serve)) as http:
        for key, expected in [("trash", 404), ("restricted", 403), ("invalid/path", 422)]:
            with pytest.raises(HTTPException) as error:
                drive_previews.get(http, "account", key)
            assert error.value.status_code == expected
