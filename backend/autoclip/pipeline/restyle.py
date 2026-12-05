"""Source-timed video and still rendering. No hosted inference or tokens required."""

from __future__ import annotations

import math
import subprocess
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np
from PIL import Image

from . import local_cover, media_art
from .ffmpeg import ffmpeg_path

# Palettes shape continuous H/S/V ramps rather than replacing all skin pixels
# with one color. Titles and furnishings therefore keep their source position.
PRESETS = {
    "original": ("Original frame", "", 256, 1, 0, 1),
    "paper": (
        "Cut-paper comedy",
        "South Park • cut paper, flat matte shapes and layered cardstock",
        5,
        1.12,
        0,
        2,
    ),
    "sunny": (
        "Sunny family sitcom",
        "The Simpsons • warm golden cel animation and black ink",
        7,
        1.38,
        4,
        2,
    ),
    "suburban": (
        "Suburban sitcom",
        "Family Guy • clean pastel cel shading and thin pen contours",
        10,
        0.83,
        0,
        1,
    ),
    "scifi": (
        "Sci-fi linework",
        "Rick and Morty • neon science fiction illustration with restless ink lines",
        9,
        1.44,
        -7,
        1,
    ),
    "skate": (
        "Coastal skate",
        "Rocket Power • sun-bleached orange and coastal teal graphic animation",
        6,
        1.22,
        8,
        2,
    ),
    "undersea": (
        "Undersea ink",
        "SpongeBob • saturated sea-green and coral inked animation",
        8,
        1.6,
        -12,
        2,
    ),
    "clay": (
        "Sculpted clay",
        (
            "Wallace and Gromit • tactile stop-motion plasticine, sculpted bevels "
            "and matte studio "
            "light"
        ),
        32,
        1.07,
        2,
        0,
    ),
}


def bgr_frame(frame):
    raw = frame.to_ndarray(format="bgr24")
    rotation = getattr(frame, "rotation", 0)
    if rotation in (90, -90, 180, -180):
        raw = np.rot90(raw, rotation // 90).copy()
    return raw


def style_frame(raw, key):
    if key == "original":
        return raw
    _, _, bands, saturation, hue, line = PRESETS[key]
    h, w = raw.shape[:2]
    scale = min(1.0, 960 / max(w, h))
    analysis = (
        cv2.resize(raw, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if scale < 1
        else raw
    )
    soften = cv2.bilateralFilter(analysis, 7, 55, 7)
    hsv = cv2.cvtColor(soften, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 0] = np.mod(hsv[:, :, 0] + hue, 180)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * saturation, 0, 255)
    value = hsv[:, :, 2] / 255
    hsv[:, :, 2] = np.rint(np.power(value, 0.90) * (bands - 1)) * 255 / (bands - 1)
    color = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    gray = cv2.cvtColor(soften, cv2.COLOR_BGR2GRAY)
    if key == "clay":
        relief = cv2.GaussianBlur(gray, (0, 0), 1.6).astype(np.float32)
        slope = cv2.Sobel(relief, cv2.CV_32F, 1, 0) + cv2.Sobel(relief, cv2.CV_32F, 0, 1)
        light = 1 + 0.25 * np.tanh(slope / 48)
        color = np.clip(color.astype(np.float32) * light[:, :, None] + 5, 0, 255).astype(np.uint8)
    else:
        edges = cv2.Canny(gray, 45 if key == "scifi" else 70, 140)
        if key == "paper":
            shadow = cv2.warpAffine(
                edges, np.float32([[1, 0, 3], [0, 1, 3]]), (edges.shape[1], edges.shape[0])
            )
            color[shadow > 0] = (color[shadow > 0] * 0.66).astype(np.uint8)
        if line > 1:
            edges = cv2.dilate(edges, np.ones((line, line), np.uint8))
        color[edges > 0] = (43, 24, 43) if key == "undersea" else (38, 31, 31)
        if key == "suburban":
            color = cv2.addWeighted(color, 0.90, np.full_like(color, (238, 243, 252)), 0.10, 0)
    return cv2.resize(color, (w, h), interpolation=cv2.INTER_LINEAR) if scale < 1 else color


def image_of(bgr):
    return Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))


class GuidedStyle:
    """Propagate neural detail with backwards optical flow, invalidating disocclusions."""

    def __init__(self, style, model, cancelled=None):
        self.style, self.model, self.cancelled = style, model, cancelled
        self.previous = self.residual = None
        self.anchor = -math.inf

    def __call__(self, raw, seconds):
        base = style_frame(raw, self.style)
        if not self.model:
            return base
        h, w = raw.shape[:2]
        ratio = min(1, 544 / max(w, h))
        small = cv2.resize(
            raw, (max(1, round(w * ratio)), max(1, round(h * ratio))), interpolation=cv2.INTER_AREA
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hist = cv2.calcHist([gray], [0], None, [32], [0, 256])
        cv2.normalize(hist, hist, alpha=1, norm_type=cv2.NORM_L1)
        cut = (
            self.previous is None
            or cv2.compareHist(hist, self.hist, cv2.HISTCMP_BHATTACHARYYA) > 0.45
        )
        if cut or seconds - self.anchor >= 1.5:
            prompt = (
                PRESETS[self.style][1]
                + ", maintain subject pose, placement, framing, costumes and objects"
            )
            rendered = local_cover.generate(
                image_of(base),
                self.model,
                prompt,
                seed=238177,
                denoise=0.46,
                cancelled=self.cancelled,
            )
            neural = cv2.cvtColor(np.asarray(rendered), cv2.COLOR_RGB2BGR)
            self.residual = cv2.resize(
                neural.astype(np.float32) - base, (gray.shape[1], gray.shape[0])
            )
            self.anchor = seconds
        else:
            flow = cv2.calcOpticalFlowFarneback(gray, self.previous, None, 0.5, 3, 15, 3, 5, 1.1, 0)
            yy, xx = np.indices(gray.shape, dtype=np.float32)
            mapx, mapy = xx + flow[:, :, 0], yy + flow[:, :, 1]
            previous = cv2.remap(self.previous, mapx, mapy, cv2.INTER_LINEAR)
            confidence = np.exp(-cv2.absdiff(gray, previous).astype(np.float32) / 36)
            self.residual = (
                cv2.remap(self.residual, mapx, mapy, cv2.INTER_LINEAR) * confidence[:, :, None]
            )
            detail = cv2.resize(self.residual, (w, h))
            neural = np.clip(base.astype(np.float32) + detail, 0, 255).astype(np.uint8)
        self.previous, self.hist = gray, hist
        return neural


def frames(path, start, end=None):
    """Respect decoded presentation timestamps, rotation metadata and variable fps."""
    with av.open(str(path)) as media:
        if not media.streams.video:
            raise ValueError("Choose a file that contains a video stream.")
        stream = media.streams.video[0]
        origin = float(media.start_time or 0) / av.time_base
        rate = stream.average_rate or stream.guessed_rate or Fraction(30, 1)
        if start > 0:
            media.seek(
                max(0, int((origin + start) / stream.time_base)), stream=stream, backward=True
            )
        previous = None
        for frame in media.decode(stream):
            if frame.pts is None:
                continue
            sec = float(frame.pts * frame.time_base) - origin
            # A cut inside a displayed VFR frame begins with that image. The
            # following frame keeps its original presentation time relative to the cut.
            if sec < start - 0.00001:
                previous = frame
                continue
            if previous is not None and sec > start + 0.00001:
                yield start, rate, bgr_frame(previous)
            previous = None
            if end is not None and sec >= end - 0.00001:
                break
            yield sec, rate, bgr_frame(frame)
        else:
            if previous is not None:
                yield start, rate, bgr_frame(previous)


def frame_at(path, second):
    seq = frames(path, second)
    try:
        return next(seq)[2]
    except StopIteration:
        seq.close()
        # Subsecond offsets after the last displayed frame still refer to that frame.
        seq = frames(path, max(0, second - 1))
        last = None
        for _, _, frame in seq:
            last = frame
        if last is None:
            raise ValueError("There is no frame at this time. Choose an earlier time.") from None
        return last
    finally:
        seq.close()


def render_image(source, output, second, preset, model, title):
    picture = image_of(GuidedStyle(preset, model)(frame_at(source, second), second))
    if title.strip():
        picture = media_art.title_card(picture, title.strip())
    output.write_bytes(media_art.jpeg_bytes(picture))


def render_video(source, output, start, end, duration, preset, model, report, cancelled):
    from tempfile import TemporaryDirectory

    style = GuidedStyle(preset, model, cancelled)
    with TemporaryDirectory(dir=output.parent) as temp:
        intermediate = Path(temp) / "frames.mp4"
        timeline = Fraction(1, 90000)
        stream = None
        first_offset = 0.0
        last = -1
        # Keep only one decoded frame and one neural-motion reference in memory.
        with av.open(str(intermediate), "w") as result:
            pending = None

            def packets(encoded):
                nonlocal pending
                # libx264 can emit packets later than the input frame. Durations
                # are set from adjacent presentation timestamps, including the
                # partial final frame of an arbitrary scene or variable-rate take.
                for packet in encoded:
                    if pending is not None:
                        delta = packet.pts * packet.time_base - pending.pts * pending.time_base
                        pending.duration = max(1, round(delta / pending.time_base))
                        result.mux(pending)
                    pending = packet

            for seconds, rate, raw in frames(source, start, end):
                if cancelled():
                    raise InterruptedError("Render cancelled.")
                if stream is None:
                    first_offset = max(0.0, seconds - start)
                    stream = result.add_stream("libx264", rate=rate)
                    stream.height, stream.width = raw.shape[:2]
                    stream.pix_fmt = (
                        "yuv420p" if not (stream.height % 2 or stream.width % 2) else "yuv444p"
                    )
                    stream.time_base = stream.codec_context.time_base = timeline
                    stream.options = {"preset": "veryfast", "crf": "17", "bf": "0"}
                frame = av.VideoFrame.from_ndarray(style(raw, seconds), format="bgr24")
                frame.pts = max(last + 1, round((seconds - start) / timeline))
                frame.time_base = timeline
                last = frame.pts
                packets(stream.encode(frame))
                report(0.95 * (seconds - start) / (end - start))
            if stream is None:
                raise ValueError("The selected range contains no video frames.")
            packets(stream.encode())
            if pending is not None:
                pending.duration = max(1, round((end - start) / pending.time_base) - pending.pts)
                result.mux(pending)
        if cancelled():
            raise InterruptedError("Render cancelled.")
        # Full movies keep all original compatible audio packets. A trim uses
        # sample-accurate seeking/AAC encoding so it cannot include audio from
        # the preceding scene just because an audio packet crossed its boundary.
        with av.open(str(source)) as original:
            streams = list(original.streams.audio)
            safe = all(
                s.codec_context.name in {"aac", "mp3", "alac", "ac3", "eac3"} for s in streams
            )
        whole = start == 0 and end >= duration - 0.00001
        args = [ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y"]
        # A silent video-only intermediate gets a new input origin during
        # remux. Restore any source lead-in where audio preceded the first image.
        if first_offset:
            args += ["-itsoffset", str(first_offset)]
        args += ["-i", str(intermediate)]
        if start:
            args += ["-ss", str(start)]
        args += [
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            "copy",
            "-c:a",
            "copy" if whole and safe else "aac",
            "-map_metadata",
            "-1",
        ]
        if not whole:
            args += ["-t", str(end - start)]
        args += ["-movflags", "+faststart", str(output)]
        result = subprocess.run(args, capture_output=True)
        if result.returncode:
            raise ValueError(
                "Audio/video mux failed: " + result.stderr.decode(errors="replace")[-500:]
            )


def scenes(path, duration):
    from scenedetect import SceneManager, open_video
    from scenedetect.detectors import ContentDetector

    video = open_video(str(path))
    manager = SceneManager()
    manager.add_detector(ContentDetector(min_scene_len=max(1, round(0.4 * video.frame_rate))))
    manager.detect_scenes(
        video=video, frame_skip=max(0, int(video.frame_rate // 12) - 1), show_progress=False
    )
    detected = manager.get_scene_list(start_in_scene=True)
    return [
        {"start": round(a.get_seconds(), 4), "end": min(duration, round(b.get_seconds(), 4))}
        for a, b in detected
    ] or [{"start": 0, "end": duration}]
