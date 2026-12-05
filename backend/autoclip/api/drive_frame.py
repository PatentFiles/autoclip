"""Extract a small poster with FFmpeg/PyAV using only the Drive ranges it reads."""

from __future__ import annotations

import io
import re
import time

import av
import httpx
from fastapi import HTTPException
from PIL import Image

from . import google_media

BLOCK_BYTES = 1024 * 1024
MAX_BYTES = 24 * BLOCK_BYTES
MAX_REQUESTS = 30
MAX_SECONDS = 25
MAX_PIXELS = 48_000_000
MAX_EDGE = 480


class DriveRanges(io.RawIOBase):
    """Seekable AVIO input: MOV files commonly store their index at the end."""

    def __init__(self, http, file_id, metadata):
        super().__init__()
        self.http = http
        self.url = f"{google_media.API}/drive/v3/files/{file_id}"
        self.size = int(metadata["size"]) if metadata.get("size") else None
        self.offset = 0
        self.blocks: dict[int, bytes] = {}
        self.received = 0
        self.requests = 0
        self.deadline = time.monotonic() + MAX_SECONDS

    def check_deadline(self):
        if time.monotonic() >= self.deadline:
            raise HTTPException(504, "Timed out reading a Drive video preview.")

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.offset

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_END:
            if self.size is None:
                self._block(0)
            offset += self.size
        elif whence == io.SEEK_CUR:
            offset += self.offset
        elif whence != io.SEEK_SET:
            raise OSError("Unsupported seek mode.")
        if offset < 0:
            raise OSError("Cannot seek before the video.")
        self.offset = offset
        return self.offset

    def read(self, size=-1):
        self.check_deadline()
        if size == 0 or (self.size is not None and self.offset >= self.size):
            return b""
        start = (self.offset // BLOCK_BYTES) * BLOCK_BYTES
        block = self._block(start)
        pos = self.offset - start
        data = block[pos:] if size < 0 else block[pos : pos + size]
        self.offset += len(data)
        return data

    def _block(self, start):
        if start in self.blocks:
            return self.blocks[start]
        self.check_deadline()
        self.requests += 1
        if self.requests > MAX_REQUESTS or self.received >= MAX_BYTES:
            raise HTTPException(422, "This video needs more data to make a preview.")
        end = start + BLOCK_BYTES - 1
        if self.size is not None:
            end = min(end, self.size - 1)
        with self.http.stream(
            "GET",
            self.url,
            params={"alt": "media", "supportsAllDrives": "true"},
            headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"},
            follow_redirects=False,
            timeout=min(8, max(0.1, self.deadline - time.monotonic())),
        ) as response:
            if response.status_code not in (200, 206):
                code = response.status_code
                raise HTTPException(
                    code if 400 <= code < 500 else 502, "Drive could not read this video."
                )
            if response.status_code == 206:
                match = re.fullmatch(
                    r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
                )
                if not match:
                    raise HTTPException(502, "Drive returned an invalid video range.")
                first, last, total = map(int, match.groups())
                if first != start or last != min(end, total - 1) or last < first:
                    raise HTTPException(502, "Drive returned an unexpected video range.")
                self.size = total
                maximum = last - first + 1
            else:
                # An upstream may ignore Range for a small file. Accept it once,
                # bounded by the same budget, and index its blocks locally.
                if start:
                    raise HTTPException(422, "Drive could not seek in this video.")
                maximum = int(response.headers.get("Content-Length", self.size or MAX_BYTES))
            if maximum > MAX_BYTES - self.received:
                raise HTTPException(422, "This video needs more data to make a preview.")
            data = bytearray()
            for chunk in response.iter_bytes(64 * 1024):
                self.check_deadline()
                if len(data) + len(chunk) > maximum:
                    raise HTTPException(502, "Drive returned too much preview data.")
                data.extend(chunk)
            if not data or (response.status_code == 206 and len(data) != maximum):
                raise HTTPException(502, "Drive returned incomplete preview data.")
            self.received += len(data)
            if response.status_code == 200:
                self.size = len(data)
            for i in range(0, len(data), BLOCK_BYTES):
                self.blocks[start + i] = bytes(data[i : i + BLOCK_BYTES])
            return self.blocks[start]


def _poster(frame):
    scale = min(1.0, MAX_EDGE / max(frame.width, frame.height))
    image = frame.reformat(
        width=max(1, round(frame.width * scale)),
        height=max(1, round(frame.height * scale)),
        format="rgb24",
    ).to_image()
    # Phone cameras frequently use landscape pixel arrays with a display matrix.
    rotation = getattr(frame, "rotation", 0) % 360
    if rotation in (90, 180, 270):
        image = image.transpose(
            {
                90: Image.Transpose.ROTATE_90,
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_270,
            }[rotation]
        )
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=83)
    return output.getvalue()


def extract_drive_frame(http, file_id, metadata) -> bytes:
    """Read a representative frame without passing credentials or URLs to FFmpeg."""
    if not google_media.DRIVE_ID.fullmatch(file_id) or not metadata.get("mimeType", "").startswith(
        "video/"
    ):
        raise HTTPException(422, "A Drive video is required for this preview.")
    try:
        with (
            DriveRanges(http, file_id, metadata) as src,
            av.open(
                src,
                mode="r",
                options={
                    "protocol_whitelist": "pipe",
                    "format_whitelist": "mov,matroska,webm,avi,flv,mpeg,mpegts,asf,ogg",
                },
            ) as container,
        ):
            stream = container.streams.best("video")
            if stream is None or not 0 < stream.width * stream.height <= MAX_PIXELS:
                raise HTTPException(422, "This video cannot be previewed.")
            stream.codec_context.thread_count = 1
            stream.codec_context.options = {
                **stream.codec_context.options,
                "max_pixels": str(MAX_PIXELS),
            }
            # Stay close to the opening so a short clip is previewable even without a duration.
            duration = float(container.duration or 0) / av.time_base
            target = min(1.2, duration / 5) if duration else 0.5
            start = float((stream.start_time or 0) * (stream.time_base or 0))
            chosen = None
            for index, frame in enumerate(container.decode(stream)):
                src.check_deadline()
                if not 0 < frame.width * frame.height <= MAX_PIXELS:
                    raise HTTPException(422, "This video cannot be previewed.")
                chosen = frame
                if frame.time is None or frame.time >= start + target or index >= 95:
                    break
            if chosen is not None:
                return _poster(chosen)
    except httpx.RequestError as exc:
        raise HTTPException(503, "Google Drive could not be reached for a preview.") from exc
    except (av.error.FFmpegError, OSError, ValueError, OverflowError) as exc:
        raise HTTPException(422, "A preview could not be decoded from this Drive video.") from exc
    raise HTTPException(422, "This video contains no decodable frame.")
