"""Select bounded, non-overlapping visual moments on the source timeline.

Decode small frames at two samples per second. Only per-sample measurements
survive the scan, so long sources need no frame cache or GPU model.
"""

from __future__ import annotations

import inspect
import math
import subprocess
import tempfile
import wave
from bisect import bisect_left
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import cv2
import numpy as np
from scenedetect import AdaptiveDetector, FrameTimecode

from ..config import ClipSettings
from ..db.models import Clip, Source, new_id
from . import ffmpeg
from .transcript import Transcript

RATE, WIDTH, HEIGHT = 2, 160, 90


def _measure(
    source: Source,
    wav: Path | None,
    progress: Callable[[float], None],
    check_cancelled: Callable[[], None],
) -> tuple[np.ndarray, list[float]]:
    detector = AdaptiveDetector(
        adaptive_threshold=3.0, min_scene_len=2, window_width=2, min_content_val=15.0
    )
    # PySceneDetect 0.6 accepts an integer frame index; 0.7 uses FrameTimecode.
    uses_timecodes = "timecode" in inspect.signature(detector.process_frame).parameters
    args = [
        ffmpeg.ffmpeg_path(),
        "-nostdin",
        "-v",
        "error",
        "-i",
        source.path,
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        f"fps={RATE},scale={WIDTH}:{HEIGHT}:flags=area",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    cuts: list[float] = []
    rows: list[tuple[float, float, float, float]] = []
    previous = None
    frame_size = WIDTH * HEIGHT * 3
    with (
        wave.open(str(wav), "rb") if wav else nullcontext() as samples,
        tempfile.TemporaryFile() as errors,
    ):
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors)
        try:
            assert proc.stdout is not None
            while True:
                check_cancelled()
                raw = proc.stdout.read(frame_size)
                if not raw:
                    break
                if len(raw) != frame_size:
                    raise RuntimeError("The video decoder returned an incomplete frame.")
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)
                index = len(rows)
                timecode = FrameTimecode(index, fps=float(RATE)) if uses_timecodes else index
                for cut in detector.process_frame(timecode, frame):
                    cuts.append(cut.get_seconds() if uses_timecodes else cut / RATE)
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                motion = float(cv2.absdiff(grey, previous).mean()) if previous is not None else 0.0
                contrast, brightness = float(grey.std()), float(grey.mean())
                usable = min(1.0, brightness / 22.0, (255.0 - brightness) / 22.0)
                sound = 0.0
                if samples:
                    pcm = np.frombuffer(
                        samples.readframes(samples.getframerate() // RATE), dtype="<i2"
                    )
                    if pcm.size:
                        sound = float(np.sqrt(np.mean(np.square(pcm.astype(np.float32) / 32768.0))))
                rows.append((motion, contrast, usable, sound))
                previous = grey
                if index % (RATE * 5) == 0:
                    progress(min(0.95, index / RATE / max(source.duration_s, 0.01)))
            if proc.wait():
                errors.seek(0)
                raise RuntimeError(
                    "Could not read video frames. " + errors.read(1500).decode(errors="replace")
                )
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if proc.stdout:
                proc.stdout.close()
    if not rows:
        # Very short videos can fall entirely between fps samples. Check that
        # the source really contains a decodable frame before accepting it.
        result = subprocess.run(
            [
                ffmpeg.ffmpeg_path(),
                "-nostdin",
                "-v",
                "error",
                "-i",
                source.path,
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=1:1",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
        )
        if not result.stdout:
            raise ValueError("The source has no decodable video frames.")
        rows.append((0.0, 0.0, 1.0, 0.0))
    return np.array(rows), sorted(set(cuts))


def detect(
    source: Source,
    settings: ClipSettings,
    transcript: Transcript,
    job_id: str,
    *,
    wav: Path | None,
    progress: Callable[[float], None],
    check_cancelled: Callable[[], None],
) -> list[Clip]:
    if not source.has_video:
        raise ValueError(
            "Visual highlights need a video track. Choose dialogue highlights for audio files."
        )
    measured, cuts = _measure(source, wav, progress, check_cancelled)
    motion, contrast, usable, sound = measured.T

    # Robust scaling keeps a single flash or loud transient from setting the
    # scale for an entire episode. Fixed floors keep sensor noise insignificant.
    def scaled(values: np.ndarray, floor: float) -> np.ndarray:
        return np.clip(values / max(floor, float(np.percentile(values, 90))), 0.0, 1.0)

    energy = usable * (
        0.55 * scaled(motion, 12) + 0.30 * scaled(contrast, 40) + 0.15 * scaled(sound, 0.06)
    )
    accents: list[float] = []
    music = settings.highlight_mode == "music"
    duration = source.duration_s
    if music and wav and duration <= 360.1:
        # The song clipper is not a dialogue transcription task. Rank
        # movement and sound together; move boundaries onto measured musical
        # accents when a reliable pulse exists. Never invent lyric timing.
        from scipy.signal import resample_poly

        from cloud.rhythm import analyze_beat

        with wave.open(str(wav), "rb") as track:
            rate = track.getframerate()
            raw = np.frombuffer(track.readframes(min(track.getnframes(), rate * 361)), dtype="<i2")
        if raw.size >= rate:
            pcm = raw.astype(np.float32) / 32768
            divisor = math.gcd(rate, 8000)
            timing = analyze_beat(resample_poly(pcm, 8000 // divisor, rate // divisor))
            if timing["reliable"]:
                accents = timing["beat_times"]
        energy = usable * (
            0.35 * scaled(motion, 12) + 0.20 * scaled(contrast, 40) + 0.45 * scaled(sound, 0.06)
        )
    prefix = np.concatenate(([0.0], np.cumsum(energy)))
    lower = min(duration, settings.min_duration_s)
    upper = min(duration, settings.max_duration_s)
    target = min(upper, max(lower, lower * 1.5))
    # Candidate starts cover unbroken takes as well as actual shot boundaries.
    step = max(0.5, lower / 2)
    starts = {round(i * step, 4) for i in range(math.ceil(duration / step))}
    starts.update(cuts)
    # Avoid an unbounded candidate search over every sample. Snap the existing
    # candidates to nearby musical transients, and include sparse accents.
    if accents:
        starts.update(accents[::8])
    starts.add(max(0.0, duration - target))
    candidates = []
    for start in sorted(starts):
        if accents:
            i = bisect_left(accents, start)
            close = [a for a in accents[max(0, i - 1) : i + 1] if abs(a - start) <= 0.25]
            if close:
                start = min(close, key=lambda a: abs(a - start))
        if start > duration - lower + 1e-5:
            continue
        end = min(duration, start + target)
        near = bisect_left(cuts, end)
        choices = [
            c
            for c in cuts[max(0, near - 1) : near + 1]
            if lower <= c - start <= upper and abs(c - end) <= target * 0.3
        ]
        if choices:
            end = min(choices, key=lambda c: abs(c - end))
        if accents:
            i = bisect_left(accents, end)
            close = [
                a
                for a in accents[max(0, i - 1) : i + 1]
                if lower <= a - start <= upper and abs(a - end) <= 0.3
            ]
            if close:
                end = min(close, key=lambda a: abs(a - end))
        left = min(len(energy) - 1, int(start * RATE))
        right = min(len(energy), max(left + 1, math.ceil(end * RATE)))
        edit_count = bisect_left(cuts, end) - bisect_left(cuts, start + 0.001)
        score = (prefix[right] - prefix[left]) / (right - left) + 0.08 * min(1.0, edit_count / 3)
        candidates.append((float(score), start, end, edit_count))
    selected: list[Clip] = []
    for score, start, end, count in sorted(candidates, key=lambda c: (-c[0], c[1])):
        if any(start < clip.end_s and end > clip.start_s for clip in selected):
            continue
        first, last = transcript.indices_in_range(start, end)
        seconds = int(start)
        selected.append(
            Clip(
                id=new_id(),
                job_id=job_id,
                rank=len(selected) + 1,
                start_s=start,
                end_s=end,
                start_word=first,
                end_word=last - 1,
                title=f"{source.title or 'Visual highlight'} · {seconds // 60}:{seconds % 60:02d}",
                score=min(100, round(score * 100)),
                reason=(
                    "Music promo selected using visual quality, audio energy "
                    "and nearby measured accents."
                    if music
                    else f"Visual selection using motion, contrast and {count} scene changes"
                    + (", with audio energy." if wav else ".")
                ),
            )
        )
        if len(selected) >= settings.max_clips:
            break
    progress(1.0)
    return selected
