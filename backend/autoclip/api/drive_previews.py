"""Produce private, account-scoped previews for videos in the Drive library."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from .. import paths
from . import google_media
from .drive_frame import extract_drive_frame

log = logging.getLogger(__name__)
# A fixed number of locks coalesces duplicate requests without retaining file IDs.
_LOCKS = tuple(threading.Lock() for _ in range(64))
_MAX_DOWNLOAD = 4 * 1024 * 1024
_GOOGLE_IMAGE_HOST = re.compile(r"lh[0-9]+\.(googleusercontent|google)\.com")
_GOOGLE_FILE_HOSTS = {
    "drive.google.com",
    "docs.google.com",
    "drive.usercontent.google.com",
    "www.googleapis.com",
    "content.googleapis.com",
}
_FIELDS = (
    "id,name,mimeType,size,modifiedTime,version,trashed,thumbnailLink,"
    "videoMediaMetadata(durationMillis),capabilities(canDownload)"
)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _cache_dir(account: str) -> Path:
    return paths.root() / "cache" / "drive-previews" / _digest(account)


def forget_account(account: str) -> None:
    shutil.rmtree(_cache_dir(account), ignore_errors=True)


def _google_image_url(url: str) -> bool:
    """Only send the Google credential to recognized Google Drive image endpoints."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return bool(
            parsed.scheme == "https"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and (host in _GOOGLE_FILE_HOSTS or _GOOGLE_IMAGE_HOST.fullmatch(host))
        )
    except ValueError:
        return False


def _jpeg(data: bytes) -> bytes | None:
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
            if image.width * image.height > 12_000_000:
                return None
            frame = ImageOps.exif_transpose(image)
            frame.thumbnail((512, 384), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            frame.convert("RGB").save(out, format="JPEG", quality=86)
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError, UnidentifiedImageError):
        return None


def _native_preview(http: httpx.Client, url: str) -> bytes | None:
    for _ in range(4):
        if not _google_image_url(url):
            return None
        try:
            # Validate every redirect before using this credentialed client on its target.
            with http.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    location = response.headers.get("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                if not response.is_success:
                    return None
                data = bytearray()
                for part in response.iter_bytes(64 * 1024):
                    if len(data) + len(part) > _MAX_DOWNLOAD:
                        return None
                    data.extend(part)
                return _jpeg(bytes(data))
        except httpx.RequestError:
            # A thumbnail host can be unavailable while the Drive API still works.
            return None
    return None


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
        os.replace(tmp, path)
        # Keep one revision per file. Atomic replacement also works with multiple processes.
        for previous in path.parent.glob(path.name.split(".")[0] + ".*.jpg"):
            if previous != path:
                previous.unlink(missing_ok=True)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def get(http: httpx.Client, account: str, file_id: str) -> bytes:
    if not google_media.DRIVE_ID.fullmatch(file_id):
        raise HTTPException(422, "Invalid Drive file ID.")
    try:
        response = http.get(
            f"{google_media.API}/drive/v3/files/{file_id}",
            params={"fields": _FIELDS, "supportsAllDrives": "true"},
        )
    except httpx.RequestError as exc:
        raise HTTPException(503, "Google Drive could not be reached for the preview.") from exc
    google_media._check(response)
    meta = response.json()
    if meta.get("trashed") or not meta.get("mimeType", "").startswith("video/"):
        raise HTTPException(404, "This Drive video is unavailable.")

    # Confirm current permission and revision with Google before serving cached pixels.
    revision = str(meta.get("version") or meta.get("modifiedTime") or "")
    key = _digest(file_id)
    path = _cache_dir(account) / (key + "." + _digest(revision)[:20] + ".jpg")
    with _LOCKS[int(key[:8], 16) % len(_LOCKS)]:
        if revision:
            try:
                return path.read_bytes()
            except OSError:
                pass
        data = _native_preview(http, meta["thumbnailLink"]) if meta.get("thumbnailLink") else None
        if not data:
            if meta.get("capabilities", {}).get("canDownload") is False:
                raise HTTPException(
                    403, "Drive has not supplied a preview for this restricted video."
                )
            data = extract_drive_frame(http, file_id, meta)
        if revision:
            try:
                _save(path, data)
            except OSError:
                log.warning("The Drive preview cache could not be written.")
        return data
