"""Local, frame-derived artwork and watermark assets. User text never enters a filtergraph."""

from __future__ import annotations

import math
import os
import tempfile
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

FONTS = Path(__file__).resolve().parents[1] / "assets" / "fonts"


def watermark_png(path: Path, text: str, width: int, height: int) -> None:
    """Rasterize untrusted Unicode once. FFmpeg only sees the PNG input path."""
    surface = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(surface)
    size = round(min(width, height) * 0.043)
    margin = round(min(width, height) * 0.047)
    while True:
        font = ImageFont.truetype(str(FONTS / "Inter-Variable.ttf"), size)
        if draw.textlength(text, font=font) <= width - 2 * margin or size <= 8:
            break
        size -= 1
    draw.text(
        (margin, margin),
        text,
        font=font,
        fill=(255, 255, 255, 215),
        stroke_width=max(1, size // 20),
        stroke_fill=(0, 0, 0, 172),
        anchor="lt",
    )
    surface.save(path, format="PNG")


def ranked_frames(path: Path) -> list[dict]:
    """Prefer clear, well-exposed, visually distinct frames across the rendered export."""
    video = cv2.VideoCapture(str(path))
    try:
        count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = video.get(cv2.CAP_PROP_FPS)
        if count < 1 or not math.isfinite(fps) or fps <= 0:
            raise ValueError("The exported video has no readable frames.")
        frames = []
        # Some OpenCV wheels omit the legacy cascade API or bundled XML data.
        # Faces are only a ranking bonus; frame quality and diversity still
        # produce useful cover suggestions when that optional detector is absent.
        classifier = getattr(cv2, "CascadeClassifier", None)
        cascades = getattr(getattr(cv2, "data", None), "haarcascades", None)
        detector = (
            classifier(str(Path(cascades) / "haarcascade_frontalface_default.xml"))
            if callable(classifier) and cascades
            else None
        )
        for index in np.unique(np.linspace(0, count - 1, min(count, 24)).astype(int)):
            video.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, frame = video.read()
            if not ok:
                continue
            w, h = frame.shape[1], frame.shape[0]
            scale = min(1, 320 / max(w, h))
            preview = cv2.resize(
                frame,
                (max(1, round(w * scale)), max(1, round(h * scale))),
                interpolation=cv2.INTER_AREA,
            )
            gray = cv2.cvtColor(preview, cv2.COLOR_BGR2GRAY)
            signature = cv2.resize(gray, (12, 12)).astype(float)
            detail = min(1, math.log1p(cv2.Laplacian(gray, cv2.CV_64F).var()) / 7)
            exposure = 1 - abs(float(gray.mean()) - 125) / 135
            contrast = min(1, gray.std() / 55)
            faces = (
                detector.detectMultiScale(gray, 1.18, 4)
                if detector is not None and not detector.empty()
                else ()
            )
            score = 0.32 * detail + 0.32 * exposure + 0.18 * contrast + 0.18 * bool(len(faces))
            frames.append((score, int(index), signature))
        selected = []
        for _, index, signature in sorted(frames, key=lambda item: item[0], reverse=True):
            if any(
                abs(index - other) < max(1, count / 18) or np.mean(abs(signature - old)) < 7
                for other, old in selected
            ):
                continue
            selected.append((index, signature))
            if len(selected) == 4:
                break
        if not selected:
            raise ValueError("Could not decode any thumbnail frames.")
        return [{"frame": n, "seconds": round(n / fps, 2)} for n, _ in selected]
    finally:
        video.release()


def read_frame(path: Path, index: int) -> Image.Image:
    video = cv2.VideoCapture(str(path))
    try:
        if not 0 <= index < int(video.get(cv2.CAP_PROP_FRAME_COUNT)):
            raise ValueError("This frame is outside the selected export.")
        video.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, frame = video.read()
        if not ok:
            raise ValueError("Could not decode the selected frame.")
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    finally:
        video.release()


def title_card(frame: Image.Image, headline: str) -> Image.Image:
    """Fit the complete headline to a lower-third gradient in the export's own aspect."""
    image = frame.convert("RGB").copy()
    if not headline:
        return image
    w, h = image.size
    pad = round(min(w, h) * 0.055)
    draw = ImageDraw.Draw(image, "RGBA")
    words = headline.split()
    for size in range(max(12, round(min(w, h) * 0.10)), 5, -1):
        font = ImageFont.truetype(str(FONTS / "Anton-Regular.ttf"), size)
        lines = [""]
        for word in words:
            candidate = (lines[-1] + " " + word).strip()
            if lines[-1] and draw.textlength(candidate, font=font) > w - 2 * pad:
                lines.append(word)
            else:
                lines[-1] = candidate
        line_height = math.ceil(size * 1.25)
        if (
            max(draw.textlength(line, font=font) for line in lines) <= w - 2 * pad
            and len(lines) * line_height < h * 0.45
        ):
            break
    top = h - pad - len(lines) * line_height
    gradient_start = max(0, top - 2 * pad)
    for y in range(gradient_start, h):
        alpha = int(200 * (y - gradient_start) / max(1, h - gradient_start))
        draw.line((0, y, w, y), fill=(0, 0, 0, alpha))
    for idx, line in enumerate(lines):
        draw.text(
            (pad, top + idx * line_height),
            line,
            font=font,
            fill="white",
            anchor="lt",
            stroke_width=max(1, size // 32),
            stroke_fill=(0, 0, 0, 190),
        )
    return image


def jpeg_bytes(image: Image.Image) -> bytes:
    """The Data API accepts JPEGs up to 2 MB, including high-entropy frames."""
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((2160, 2160), Image.Resampling.LANCZOS)
    for quality in (90, 82, 74, 62, 50):
        buf = BytesIO()
        image.save(buf, format="JPEG", quality=quality, optimize=True)
        if buf.tell() < 2_000_000:
            return buf.getvalue()
    image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def atomic_write(path: Path, data: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".cover-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
