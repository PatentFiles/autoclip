"""Music-video planning, measured shot grading and bounded FFmpeg rendering.

A finished song is the master clock. Video edits are revisioned JSON: preview,
adjust and save without flattening the video before paid rendering. The worker
runs without customer database credentials and reads only signed owner paths.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import numpy as np

MAX_SONG_SECONDS = 360
MAX_INPUTS = 12
MAX_SHOTS = 160
MAX_CAPTIONS = 160
STYLES = {
    "cinematic": {"name": "Cinematic", "seconds": 4.6, "soft": 0.68, "grade": "filmic"},
    "drill": {"name": "Drill / Grime", "seconds": 1.15, "soft": 0.04, "grade": "punch"},
    "west_coast": {"name": "West Coast", "seconds": 2.5, "soft": 0.34, "grade": "golden"},
    "trap": {"name": "Trap / Hip-Hop", "seconds": 1.45, "soft": 0.12, "grade": "punch"},
    "rnb": {"name": "R&B / Soul", "seconds": 3.3, "soft": 0.70, "grade": "soft"},
    "afrobeats": {
        "name": "Afrobeats / Dancehall",
        "seconds": 2.0,
        "soft": 0.35,
        "grade": "vibrant",
    },
    "pop": {"name": "Pop", "seconds": 1.9, "soft": 0.35, "grade": "vibrant"},
    "rock": {"name": "Rock / Alternative", "seconds": 1.5, "soft": 0.12, "grade": "punch"},
    "edm": {"name": "EDM / Festival", "seconds": 1.05, "soft": 0.10, "grade": "vibrant"},
    "lofi": {"name": "Lo-fi / Vintage", "seconds": 4.1, "soft": 0.65, "grade": "vintage"},
    "documentary": {
        "name": "Documentary / Storytelling",
        "seconds": 5,
        "soft": 0.5,
        "grade": "natural",
    },
    "fashion": {"name": "Fashion / Editorial", "seconds": 2.7, "soft": 0.5, "grade": "filmic"},
    "psychedelic": {
        "name": "Psychedelic / Experimental",
        "seconds": 1.8,
        "soft": 0.55,
        "grade": "vibrant",
    },
    "performance": {
        "name": "Performance / Concert",
        "seconds": 3.3,
        "soft": 0.22,
        "grade": "natural",
    },
}
GRADES = {
    "natural": {"luma": 0.46, "contrast": 0.43, "sat": 0.32, "warm": 0},
    "filmic": {"luma": 0.42, "contrast": 0.55, "sat": 0.30, "warm": 0.04},
    "punch": {"luma": 0.46, "contrast": 0.60, "sat": 0.48, "warm": 0},
    "golden": {"luma": 0.50, "contrast": 0.43, "sat": 0.43, "warm": 0.06},
    "vibrant": {"luma": 0.50, "contrast": 0.51, "sat": 0.53, "warm": 0},
    "soft": {"luma": 0.49, "contrast": 0.32, "sat": 0.27, "warm": 0.02},
    "vintage": {"luma": 0.45, "contrast": 0.34, "sat": 0.23, "warm": 0.05},
    "cool": {"luma": 0.45, "contrast": 0.48, "sat": 0.36, "warm": -0.05},
    "noir": {"luma": 0.43, "contrast": 0.62, "sat": 0.02, "warm": 0},
}
OUTPUTS = {
    "1080p": {"long_edge": 1920, "scale": 1.0, "codecs": ("h264", "hevc", "vp9")},
    "1440p": {"long_edge": 2560, "scale": 1.5, "codecs": ("h264", "hevc", "vp9")},
    "4k": {"long_edge": 3840, "scale": 3.0, "codecs": ("h264", "hevc", "vp9")},
    "6k": {"long_edge": 6144, "scale": 5.0, "codecs": ("hevc",)},
    "8k": {"long_edge": 7680, "scale": 8.0, "codecs": ("hevc",)},
}
ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:5": (4, 5), "21:9": (21, 9)}
TRANSITIONS = {"cut", "dissolve", "fade_black", "ghost", "wipe"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".aiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}


def bounded_number(value, minimum, maximum, label):
    if isinstance(value, bool):
        raise ValueError(f"Invalid {label}.")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid {label}.") from exc
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"Invalid {label}.")
    return result


def dimensions(resolution, aspect):
    if resolution not in OUTPUTS or aspect not in ASPECTS:
        raise ValueError("Unsupported frame dimensions.")
    a, b = ASPECTS[aspect]
    scale = OUTPUTS[resolution]["long_edge"] / max(a, b)
    return round(a * scale / 2) * 2, round(b * scale / 2) * 2


def media_duration(path):
    try:
        raw = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        return bounded_number(raw.decode().strip(), 0.01, 21600, "media duration")
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise ValueError("Media file cannot be probed.") from exc


def audio_samples(path, seconds, sample_rate=8000):
    duration = min(MAX_SONG_SECONDS, bounded_number(seconds, 0.2, 21600, "source duration"))
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-v",
                "error",
                "-rw_timeout",
                "25000000",
                "-t",
                str(duration),
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-ac",
                "1",
                "-ar",
                str(sample_rate),
                "-f",
                "f32le",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=75,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot decode audio.") from exc
    samples = np.frombuffer(result.stdout, dtype="<f4")
    if not sample_rate // 2 <= samples.size <= MAX_SONG_SECONDS * sample_rate + 100:
        raise ValueError("Empty or excessive audio track.")
    return samples.copy()


def waveform(samples, count=160):
    chunks = np.array_split(samples, min(400, max(1, count)))
    return [
        round(float(np.sqrt(np.mean(chunk * chunk))), 4) if chunk.size else 0.0 for chunk in chunks
    ]


def analyze_beat(samples, rate=8000):
    hop = 256
    frames = samples.size // hop
    if frames < 28:
        raise ValueError("At least one second of music is required.")
    windows = np.abs(samples[: frames * hop].reshape(-1, hop))
    rms = np.sqrt(np.mean(windows * windows, axis=1) + 1e-9)
    novel = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    centered = novel - np.mean(novel)
    best_lag = None
    best_score = 0.0
    for bpm in range(65, 191):
        lag = round(60 * rate / (hop * bpm))
        if lag < 5 or lag >= len(centered) // 3:
            continue
        score = float(
            np.dot(centered[lag:], centered[:-lag])
            / (np.linalg.norm(centered[lag:]) * np.linalg.norm(centered[:-lag]) + 1e-9)
        )
        if score > best_score:
            best_lag, best_score = lag, score
    confident = best_lag is not None and best_score > 0.1 and np.percentile(novel, 70) > 1e-6
    distance = max(8, int((best_lag or 16) * 0.55))
    threshold = max(float(np.percentile(novel, 70)) * 2, float(np.percentile(novel, 82)))
    peaks = []
    for i in range(distance, frames - distance):
        region = novel[i - distance // 2 : i + distance // 2 + 1]
        if (
            novel[i] > threshold
            and novel[i] >= np.max(region)
            and (not peaks or i - peaks[-1] > distance)
        ):
            peaks.append(i)
    return {
        "bpm": round(60 * rate / (hop * best_lag), 2) if confident else None,
        "confidence": round(best_score, 3) if confident else 0.0,
        "reliable": bool(confident),
        "beat_times": [round(i * hop / rate, 3) for i in peaks[:1500]],
        "rms": waveform(samples),
        "energy": [round(float(np.mean(rms[i : i + 32])), 5) for i in range(0, frames, 32)],
    }


def source_sync(master, recording, rate=8000):
    from scipy.signal import correlate, correlation_lags

    if len(master) < rate * 2 or len(recording) < rate:
        return {"offset": None, "confidence": 0, "status": "manual"}
    step = max(1, rate // 100)
    a = master[: rate * 90]
    b = recording[: rate * 65]
    a = a[: len(a) // step * step].reshape(-1, step).mean(axis=1)
    b = b[: len(b) // step * step].reshape(-1, step).mean(axis=1)
    a, b = a - a.mean(), b - b.mean()
    if np.std(a) < 1e-4 or np.std(b) < 1e-4:
        return {"offset": None, "confidence": 0, "status": "manual"}
    corr = np.abs(correlate(a, b, mode="full", method="fft"))
    lags = correlation_lags(len(a), len(b), mode="full")
    best = int(np.argmax(corr))
    confidence = float(corr[best] / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))
    runner = corr.copy()
    runner[max(0, best - 50) : min(len(runner), best + 51)] = 0
    if confidence < 0.18 or float(np.max(runner) / (corr[best] + 1e-8)) > 0.93:
        return {"offset": None, "confidence": round(confidence, 3), "status": "manual"}
    return {
        "offset": round(float(lags[best]) / 100, 3),
        "confidence": round(confidence, 3),
        "status": "matched",
    }


def frame_stats(raw_rgb, width=160, height=90):
    import cv2

    if len(raw_rgb) != width * height * 3:
        raise ValueError("Missing sampled video frame.")
    pixels = np.frombuffer(raw_rgb, dtype=np.uint8).reshape(height, width, 3)
    hsv = cv2.cvtColor(pixels, cv2.COLOR_RGB2HSV)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    return {
        "brightness": round(float(gray.mean() / 255), 4),
        "contrast": round(float(gray.std() / 128), 4),
        "saturation": round(float(hsv[:, :, 1].mean() / 255), 4),
        "highlights": round(float(np.mean(gray > 246)), 4),
        "shadows": round(float(np.mean(gray < 12)), 4),
    }


def sample_video(url, seek=0.5):
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-rw_timeout",
                "25000000",
                "-ss",
                str(max(0, seek)),
                "-i",
                str(url),
                "-frames:v",
                "2",
                "-vf",
                "fps=3,scale=160:90",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=45,
        )
        pixels = 160 * 90 * 3
        stats = frame_stats(result.stdout[:pixels])
        if len(result.stdout) >= 2 * pixels:
            left = np.frombuffer(result.stdout[:pixels], dtype=np.uint8).astype(np.int16)
            right = np.frombuffer(result.stdout[pixels : 2 * pixels], dtype=np.uint8).astype(
                np.int16
            )
            stats["motion"] = round(float(np.mean(np.abs(left - right)) / 255), 4)
        else:
            stats["motion"] = 0
        return stats
    except (OSError, subprocess.SubprocessError, ValueError):
        return {
            "brightness": 0.46,
            "contrast": 0.43,
            "saturation": 0.32,
            "highlights": 0,
            "shadows": 0,
            "unmeasured": True,
        }


def adaptive_grade(stats, look, amount=1):
    if look not in GRADES:
        raise ValueError("Unknown color treatment.")
    amount = bounded_number(amount, 0, 2, "color strength")
    target = GRADES[look]
    bright = bounded_number(stats["brightness"], 0, 1, "source brightness")
    contrast = bounded_number(stats["contrast"], 0, 2, "source contrast")
    sat = bounded_number(stats["saturation"], 0, 1, "source saturation")
    highlights = bounded_number(stats.get("highlights", 0), 0, 1, "highlights")
    shadows = bounded_number(stats.get("shadows", 0), 0, 1, "shadows")
    exposure = max(-0.11, min(0.11, (target["luma"] - bright) * 0.45 * amount))
    if highlights > 0.08:
        exposure = min(0.0, exposure)
    if shadows > 0.35:
        exposure = min(0.03, exposure)
    saturation = max(0.65, min(1.45, 1 + (target["sat"] - sat) * 0.85 * amount))
    if sat < 0.04 and look != "noir":
        saturation = min(1.13, saturation)
    return {
        "exposure": round(exposure, 4),
        "contrast": round(
            max(0.85, min(1.19, 1 + (target["contrast"] - contrast) * 0.32 * amount)), 4
        ),
        "saturation": round(saturation, 4),
        "gamma": round(max(0.9, min(1.1, 1 + (target["luma"] - bright) * 0.11 * amount)), 4),
        "warmth": round(max(-0.09, min(0.09, target["warm"] * amount)), 4),
        "look": look,
        "source": stats,
    }


def grade_filter(g):
    values = [
        bounded_number(g.get("exposure", 0), -0.14, 0.14, "exposure"),
        bounded_number(g.get("contrast", 1), 0.75, 1.25, "contrast"),
        bounded_number(g.get("saturation", 1), 0.5, 1.6, "saturation"),
        bounded_number(g.get("gamma", 1), 0.85, 1.15, "gamma"),
        bounded_number(g.get("warmth", 0), -0.1, 0.1, "warmth"),
    ]
    brightness, contrast, saturation, gamma, warmth = values
    return (
        f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:"
        f"saturation={saturation:.4f}:gamma={gamma:.4f},"
        f"colorbalance=rs={warmth:.4f}:bs={-warmth:.4f}"
    )


def read_lrc(lyrics, song_seconds):
    if len(lyrics) > 14000:
        raise ValueError("Lyric text is too long.")
    seconds = bounded_number(song_seconds, 1, MAX_SONG_SECONDS, "song duration")
    rows = []
    for line in lyrics.splitlines():
        match = re.fullmatch(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.{1,250})", line.strip())
        if not match:
            continue
        minutes, sec = int(match[1]), int(match[2])
        start = minutes * 60 + sec + float("0." + (match[3] or "0"))
        text = match[4].strip()
        if sec < 60 and start < seconds and text and not any(ord(x) < 32 for x in text):
            rows.append((start, text))
    rows.sort()
    if len(rows) > MAX_CAPTIONS:
        raise ValueError("Too many timed lyric cues.")
    result = []
    for index, (start, text) in enumerate(rows):
        end = min(seconds, rows[index + 1][0] if index + 1 < len(rows) else start + 3)
        if end - start >= 0.12:
            result.append(
                {"id": str(uuid4()), "start": round(start, 3), "end": round(end, 3), "text": text}
            )
    return result


def make_timeline(song_id, videos, song_seconds, beats, style, look, *, captions=None, density=1.0):
    if style not in STYLES or look not in GRADES or not 1 <= len(videos) <= MAX_INPUTS:
        raise ValueError("Choose a supported style, grade and one to twelve videos.")
    duration = bounded_number(song_seconds, 1, MAX_SONG_SECONDS, "song duration")
    density = bounded_number(density, 0.6, 1.6, "edit density")
    beat_times = [
        v
        for v in beats.get("beat_times", [])
        if isinstance(v, (float, int)) and math.isfinite(v) and 0 < v < duration
    ]
    timing = STYLES[style]
    # Keep the full song covered without exceeding 160 editable cuts. A
    # missing/short source is never stretched beyond its real footage duration.
    maximum_take = max(float(v["duration_seconds"]) for v in videos)
    target = max(timing["seconds"] / density, duration / (MAX_SHOTS - 1))
    if maximum_take < min(duration, target) - 0.15:
        raise ValueError(
            "No source take is long enough for the selected edit pacing. "
            "Upload a longer performance take or choose a faster cutting style."
        )
    boundaries = [0.0]
    while boundaries[-1] < duration - 0.15 and len(boundaries) <= MAX_SHOTS:
        start = boundaries[-1]
        aim = min(duration, start + target)
        eligible = [
            t
            for t in beat_times
            if start + max(0.65, target / 2.8) <= t <= min(duration, aim + target * 0.25)
        ]
        cut = min(eligible, key=lambda t: abs(t - aim)) if eligible else aim
        cut = duration if duration - cut < 0.55 else cut
        cut = min(duration, start + 0.7) if cut - start < 0.5 else cut
        boundaries.append(round(cut, 3))
    if boundaries[-1] < duration:
        boundaries[-1] = duration
    shots = []
    use_counts = {str(v["id"]): 0 for v in videos}
    energy = beats.get("energy") or []
    peak_energy = max(energy, default=1) or 1
    energetic = style in ("drill", "trap", "rock", "edm", "pop", "afrobeats", "psychedelic")
    for idx, (start, end) in enumerate(zip(boundaries, boundaries[1:], strict=False)):
        # Match actual source motion with musical energy and the selected
        # videography language, while favoring the performing artist when
        # scratch-audio alignment is confident. Avoid round-robin random cuts.
        level = float(energy[min(len(energy) - 1, int(start))]) / peak_energy if energy else 0.45
        desired_motion = min(1, 0.16 + level * (0.8 if energetic else 0.4))

        span = end - start

        def precisely_matched(v, start=start, span=span):
            if v.get("role") != "performance" or v.get("sync_offset") is None:
                return False
            if float(v.get("sync_confidence") or 0) < 0.18:
                return False
            exact_source = start - float(v["sync_offset"])
            return exact_source >= 0 and exact_source + span <= float(v["duration_seconds"]) + 0.06

        def shot_score(v, desired_motion=desired_motion, level=level):
            motion = float(v.get("stats", {}).get("motion", 0.25))
            performance = v.get("role") == "performance"
            synced = precisely_matched(v)
            return (
                -0.38 * abs(motion - desired_motion)
                + (0.27 if performance else 0.05)
                + (0.32 if synced else 0)
                + (0.12 * level if energetic and not performance else 0)
                - 0.16 * use_counts[str(v["id"])]
            )

        # A short B-roll insert must not invalidate an entire music video
        # when a longer performance take exists. Select only footage long
        # enough for this specific cut, with no frozen-frame fabrication.
        eligible_sources = [v for v in videos if float(v["duration_seconds"]) >= span - 0.08]
        if not eligible_sources:
            raise ValueError("No footage can cover a required edit segment.")
        source = max(eligible_sources, key=shot_score)
        use_counts[str(source["id"])] += 1
        length = bounded_number(source["duration_seconds"], 0.2, 21600, "video duration")
        offset = source.get("sync_offset")
        synced = precisely_matched(source)
        if synced:
            take_start = max(0, start - float(offset))
        else:
            take_start = (idx * 6.17) % max(0.01, length - span)
        transition = "cut"
        if idx:
            if timing["soft"] > 0.55 and idx % 3:
                transition = "dissolve"
            elif timing["soft"] > 0.25 and idx % 4 == 0:
                transition = "ghost"
            elif timing["soft"] > 0.15 and idx % 5 == 0:
                transition = "fade_black"
        shots.append(
            {
                "id": str(uuid4()),
                "source_id": str(UUID(str(source["id"]))),
                "start": round(start, 3),
                "end": round(end, 3),
                "source_start": round(take_start, 3),
                "transition": transition,
                "transition_seconds": 0 if transition == "cut" else 0.25,
                "grade": adaptive_grade(source["stats"], look),
                "sync": (
                    "matched"
                    if synced
                    else "manual"
                    if source.get("role") == "performance"
                    else "broll"
                ),
            }
        )
    return {
        "version": 2,
        "type": "music_video",
        "song_id": str(UUID(song_id)),
        "duration": round(duration, 3),
        "style": style,
        "look": look,
        "beat_analysis": {
            k: beats.get(k) for k in ("bpm", "confidence", "reliable", "rms", "energy")
        },
        "shots": shots,
        "captions": captions or [],
        "captions_enabled": bool(captions),
    }


def validate_timeline(document, recordings):
    if (
        not isinstance(document, dict)
        or document.get("version") != 2
        or (document.get("type") != "music_video")
    ):
        raise ValueError("Unsupported music video timeline.")
    owned = {str(row["id"]): row for row in recordings}
    song = owned.get(document.get("song_id"))
    if not song or song["media_type"] != "audio":
        raise ValueError("Master song not found in project recordings.")
    duration = bounded_number(document.get("duration"), 1, MAX_SONG_SECONDS, "song length")
    if duration > float(song["duration_seconds"]) + 0.08:
        raise ValueError("Timeline exceeds uploaded master song.")
    shots = document.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS:
        raise ValueError("Music video needs one to 160 editable shots.")
    previous = 0.0
    clean = []
    for i, item in enumerate(shots):
        if not isinstance(item, dict):
            raise ValueError("Invalid timeline shot.")
        video = owned.get(item.get("source_id"))
        if not video or video["media_type"] != "video":
            raise ValueError("A shot references an unauthorized video source.")
        start = bounded_number(item.get("start"), 0, duration, "shot start")
        end = bounded_number(item.get("end"), start + 0.09, duration + 0.05, "shot end")
        source = bounded_number(item.get("source_start"), 0, 21600, "shot source start")
        if abs(start - previous) > 0.11:
            raise ValueError("The timeline contains a gap or overlapping edit.")
        if source + end - start > float(video["duration_seconds"]) + 0.20:
            raise ValueError("A shot exceeds the available recording.")
        transition = item.get("transition", "cut")
        if transition not in TRANSITIONS or (i == 0 and transition != "cut"):
            raise ValueError("Unsupported transition or first-shot fade.")
        overlap = bounded_number(item.get("transition_seconds", 0), 0, 0.8, "transition duration")
        if transition == "cut":
            overlap = 0
        elif overlap >= min(end - start, shots[i - 1]["end"] - shots[i - 1]["start"]):
            raise ValueError("The transition is longer than an adjoining shot.")
        grade = item.get("grade")
        if not isinstance(grade, dict):
            raise ValueError("A shot needs explicit per-shot color settings.")
        grade_filter(grade)
        UUID(str(item.get("id")))
        clean.append(
            {
                **item,
                "start": round(start, 3),
                "end": round(end, 3),
                "source_start": round(source, 3),
                "transition_seconds": round(overlap, 3),
            }
        )
        previous = end
    if abs(previous - duration) > 0.11:
        raise ValueError("Final shot does not reach the end of the song.")
    captions = document.get("captions", [])
    if not isinstance(captions, list) or len(captions) > MAX_CAPTIONS:
        raise ValueError("Too many captions.")
    for item in captions:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("text"), str)
            or len(item["text"]) > 250
        ):
            raise ValueError("Invalid lyric cue.")
        first = bounded_number(item.get("start"), 0, duration, "caption start")
        bounded_number(item.get("end"), first + 0.01, duration + 0.02, "caption end")
    return {**document, "shots": clean}


def _ff(*args, timeout=240):
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", *map(str, args)],
            capture_output=True,
            check=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            "Media encoder failed; verify codec, capacity and available disk."
        ) from exc


def transition_graph(left, right, kind, seconds, clock, output, fps=30):
    """FFmpeg filtergraph with true simultaneous alpha ghosting.

    Unlike a standard dissolve, ghosting keeps both source images visible
    through a distinct luminance-emphasized double-exposure interval.
    Sources are normalized to equal fps/dimensions before mixing.
    """
    if kind not in TRANSITIONS:
        raise ValueError("Unsupported music video transition.")
    if kind == "cut" or seconds < 0.08:
        return f"{left}{right}concat=n=2:v=1:a=0{output}"
    if kind == "ghost":
        expression = "clip(A*(1-P)+B*P+0.20*sin(P*PI)*(A+B)/2,0,255)"
        transition = f"custom:expr='{expression}'"
    else:
        transition = {
            "dissolve": "fade",
            "fade_black": "fadeblack",
            "wipe": "wipeleft",
        }[kind]
    # Recent FFmpeg versions reject an unknown frame-rate after concat or
    # Matroska decoding. Reassert CFR on each side of every transition,
    # including transitions that follow a hard cut in a mixed edit.
    tag = output.strip("[]")
    normalized_left, normalized_right = f"[{tag}_left]", f"[{tag}_right]"
    normalize = (
        f"{left}fps={fps},settb=AVTB{normalized_left};"
        f"{right}fps={fps},settb=AVTB{normalized_right};"
    )
    return (
        normalize + f"{normalized_left}{normalized_right}xfade=transition={transition}:"
        f"duration={seconds:.3f}:offset={clock:.3f}{output}"
    )


def ass_timestamp(seconds):
    ticks = round(seconds * 100)
    hours, rem = divmod(ticks, 360000)
    minutes, rem = divmod(rem, 6000)
    sec, centis = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{sec:02d}.{centis:02d}"


def captions_ass(captions, target):
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
        "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,46,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,3,1,2,90,90,72,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
    )
    lines = []
    for cue in captions:
        clean = cue["text"].replace("\\", "").replace("{", "(").replace("}", ")")
        clean = clean.replace("\r", " ").replace("\n", " ")
        lines.append(
            f"Dialogue: 0,{ass_timestamp(float(cue['start']))},"
            f"{ass_timestamp(float(cue['end']))},Default,,0,0,0,,{clean}"
        )
    target.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def render_music_video(
    song,
    videos,
    document,
    destination,
    *,
    resolution="1080p",
    aspect="16:9",
    codec="h264",
    format_name="mp4",
):
    if resolution not in OUTPUTS or codec not in OUTPUTS[resolution]["codecs"]:
        raise ValueError("Unsupported codec for selected render resolution.")
    if format_name not in ("mp4", "webm") or (format_name == "webm") != (codec == "vp9"):
        raise ValueError("Choose a supported output format and codec.")
    if resolution in ("6k", "8k") and os.getenv("ENABLE_ULTRA_HIGH_RES_MUSIC") != "1":
        raise ValueError("Ultra-high-resolution renders require a measured high-memory worker.")
    if destination.suffix.lower() != "." + format_name:
        raise ValueError("Output extension does not match render container.")
    width, height = dimensions(resolution, aspect)
    sources = [
        {"id": key, "media_type": "video", "duration_seconds": media_duration(file)}
        for key, file in videos.items()
    ]
    sources.append(
        {"id": document["song_id"], "media_type": "audio", "duration_seconds": media_duration(song)}
    )
    doc = validate_timeline(document, sources)
    fps = 24 if resolution in ("6k", "8k") else 30
    from autoclip.pipeline.acceleration import video_encoder

    encoder = video_encoder(codec, crf={"h264": 19, "hevc": 22, "vp9": 30}[codec], preset="medium")
    with tempfile.TemporaryDirectory(prefix="autoclip-music-") as tmp:
        folder = Path(tmp)
        output_parts = []
        shots = doc["shots"]
        for idx, shot in enumerate(shots):
            length = shot["end"] - shot["start"]
            next_o = shots[idx + 1]["transition_seconds"] if idx + 1 < len(shots) else 0
            file = folder / f"shot-{idx:03d}.mkv"
            filt = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,fps={fps},"
                f"{grade_filter(shot['grade'])},"
                f"tpad=stop_mode=clone:stop_duration={next_o + 0.08:.3f},"
                f"trim=duration={length + next_o:.3f},setpts=PTS-STARTPTS"
            )
            _ff(
                "-ss",
                f"{shot['source_start']:.3f}",
                "-i",
                str(videos[shot["source_id"]]),
                "-t",
                f"{length + next_o + 0.12:.3f}",
                "-an",
                "-vf",
                filt,
                "-pix_fmt",
                "yuv420p",
                *video_encoder("h264", crf=20, preset="fast"),
                str(file),
                timeout=max(180, int(length * 12)),
            )
            output_parts.append(file)
        # Build bounded 8-shot groups so 4K+ never requires dozens of HD
        # source streams in one xfade filter graph.
        chunks = []
        groups = []
        for first in range(0, len(shots), 8):
            group, files = shots[first : first + 8], output_parts[first : first + 8]
            groups.append(group)
            if len(group) == 1:
                chunks.append(files[0])
                continue
            inputs = [v for file in files for v in ("-i", str(file))]
            # xfade requires matching input timebases. A preceding concat
            # changes its output to AVTB, whereas Matroska intermediates often
            # decode to 1/1000. Normalize EACH input once before chaining
            # mixed hard cuts, ghost blends and dissolves.
            filters = [f"[{j}:v]settb=AVTB,setpts=PTS-STARTPTS[s{j}]" for j in range(len(files))]
            previous = "[s0]"
            elapsed = group[0]["end"] - group[0]["start"]
            for j in range(1, len(group)):
                shot = group[j]
                extra = float(shot["transition_seconds"])
                stream = f"[s{j}]"
                out = f"[v{j}]"
                filters.append(
                    transition_graph(previous, stream, shot["transition"], extra, elapsed, out, fps)
                )
                elapsed += shot["end"] - shot["start"]
                previous = out
            part = folder / f"chunk-{first:03d}.mkv"
            _ff(
                *inputs,
                "-filter_complex",
                ";".join(filters),
                "-map",
                previous,
                "-an",
                *video_encoder("h264", crf=19, preset="fast"),
                "-pix_fmt",
                "yuv420p",
                str(part),
                timeout=max(180, int(elapsed * 12)),
            )
            chunks.append(part)
        # Adjacent 8-shot chunks must honor their *boundary* transitions,
        # rather than concatenating padded footage and drifting off the master
        # clock. Stitch a pair at a time: bounded encoder memory and no missing
        # alpha/wipe/crossfade when source has >8 shots.
        visual = chunks[0]
        elapsed = sum(x["end"] - x["start"] for x in groups[0])
        for group_number, chunk in enumerate(chunks[1:], start=1):
            new_group = groups[group_number]
            opening = new_group[0]
            overlap = float(opening["transition_seconds"])
            graph = (
                "[0:v]settb=AVTB,setpts=PTS-STARTPTS[a];"
                "[1:v]settb=AVTB,setpts=PTS-STARTPTS[b];"
                + transition_graph(
                    "[a]", "[b]", opening["transition"], overlap, elapsed, "[v]", fps
                )
            )
            stitched = folder / f"stitched-{group_number:03d}.mkv"
            _ff(
                "-i",
                str(visual),
                "-i",
                str(chunk),
                "-filter_complex",
                graph,
                "-map",
                "[v]",
                "-an",
                *video_encoder("h264", crf=19, preset="fast"),
                "-pix_fmt",
                "yuv420p",
                str(stitched),
                timeout=max(240, int(doc["duration"] * 12)),
            )
            visual = stitched
            elapsed += sum(x["end"] - x["start"] for x in new_group)
        caption_args = []
        if doc.get("captions_enabled") and doc.get("captions"):
            subtitle = folder / "captions.ass"
            captions_ass(doc["captions"], subtitle)
            escaped = str(subtitle).replace("\\", "/").replace(":", "\\:")
            caption_args = ["-vf", f"ass='{escaped}'"]
        file_args = ["-movflags", "+faststart"] if format_name == "mp4" else []
        _ff(
            "-i",
            str(visual),
            "-i",
            str(song),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            *caption_args,
            "-t",
            f"{doc['duration']:.3f}",
            "-r",
            str(fps),
            "-pix_fmt",
            "yuv420p",
            *encoder,
            "-c:a",
            "aac" if format_name == "mp4" else "libopus",
            "-b:a",
            "256k" if format_name == "mp4" else "160k",
            *file_args,
            str(destination),
            timeout=max(240, int(doc["duration"] * 24)),
        )
    if not destination.is_file() or destination.stat().st_size < 1000:
        raise ValueError("No finished video was produced.")
    actual = media_duration(str(destination))
    if abs(actual - doc["duration"]) > 0.38:
        raise ValueError("Render duration no longer matches the finished song.")
    return {
        "duration": actual,
        "shots": len(shots),
        "resolution": resolution,
        "aspect": aspect,
        "codec": codec,
        "format": format_name,
        "captions_status": "generated"
        if doc.get("captions_enabled") and doc.get("captions")
        else "off",
    }


def render_estimate(
    song_seconds, resolution, *, captions, auto_grade, style, base_credits_per_minute=30
):
    if resolution not in OUTPUTS or style not in STYLES:
        raise ValueError("Unsupported render size or music style.")
    minutes = math.ceil(bounded_number(song_seconds, 1, MAX_SONG_SECONDS, "song duration") / 60)
    rate = bounded_number(base_credits_per_minute, 1, 500, "base render rate")
    multiplier = OUTPUTS[resolution]["scale"]
    render = math.ceil(minutes * rate * multiplier)
    grade = 3 * minutes if auto_grade else 0
    lyric = 3 * minutes if captions else 0
    dense = 4 * minutes if STYLES[style]["seconds"] <= 1.6 else 0
    return {
        "minutes": minutes,
        "base_per_minute": rate,
        "render": render,
        "shot_grading": grade,
        "lyric_captions": lyric,
        "dense_editing": dense,
        "total": render + grade + lyric + dense,
        "multipliers": multiplier,
        "resolution": resolution,
    }


def measured_margin_ok(resolution, quoted, *, env=None, min_net_credit_usd=0.036):
    values = os.environ if env is None else env
    configured = (
        values.get("AUTOCLIP_EDITING_BACKEND", "cpu") == "cpu"
        and values.get("AUTOCLIP_CPU_WORKER_ENABLED") == "1"
    ) or bool(values.get("RUNPOD_MUSIC_ENDPOINT"))
    if resolution not in OUTPUTS or not configured:
        return False
    if resolution in ("6k", "8k") and values.get("ENABLE_ULTRA_HIGH_RES_MUSIC") != "1":
        return False
    try:
        cost = bounded_number(
            values["COST_USD_MUSIC_" + resolution.upper()],
            0.001,
            100,
            "measured render cost per output minute",
        )
        margin = bounded_number(values.get("TARGET_GROSS_MARGIN", ".6"), 0.35, 0.9, "target margin")
        net = bounded_number(min_net_credit_usd, 0.00001, 10, "credit yield")
        return cost * quoted["minutes"] * 1.2 <= quoted["total"] * net * (1 - margin)
    except (KeyError, ValueError, TypeError):
        return False


def check_worker_receipt(job, result):
    if not isinstance(result, dict):
        raise ValueError("Invalid music receipt.")
    manifest = job["payload"].get("music")
    if not isinstance(manifest, dict):
        raise ValueError("Missing approved music render.")
    document = manifest["timeline"]
    actual = bounded_number(result.get("duration"), 0.3, MAX_SONG_SECONDS + 1, "completed duration")
    original = bounded_number(
        result.get("source_seconds"), 0.3, MAX_SONG_SECONDS + 1, "song duration"
    )
    if abs(actual - document["duration"]) > 0.38 or abs(original - document["duration"]) > 0.38:
        raise ValueError("Music output does not match billed song length.")
    for key in ("resolution", "aspect", "codec", "format"):
        if result.get(key) != manifest.get(key):
            raise ValueError("Music worker changed requested output settings.")
    if result.get("kind") != "video" or result.get("shots") != len(document["shots"]):
        raise ValueError("Wrong media type or missing output shots.")
    caption = result.get("captions_status")
    if caption not in ("off", "generated") or (
        document.get("captions_enabled") and document.get("captions") and caption != "generated"
    ):
        raise ValueError("Lyric captions not completed.")
    return {
        key: result[key]
        for key in ("kind", "resolution", "aspect", "codec", "format", "shots", "captions_status")
    } | {"duration": actual, "source_seconds": original}


def worker_render(job, folder, download, storage_url, upload_result):
    if job.get("operation") != "music-video":
        raise ValueError("Unexpected media operation.")
    manifest = job.get("music")
    if not isinstance(manifest, dict):
        raise ValueError("Missing music edit manifest.")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not 2 <= len(assets) <= MAX_INPUTS + 1:
        raise ValueError("Music input count outside worker limits.")
    doc = manifest.get("timeline")
    if not isinstance(doc, dict):
        raise ValueError("Missing actual edit timeline.")
    user, directory, file_name = job["output_path"].split("/")
    user = str(UUID(user))
    uid = str(UUID(str(job["job_id"])))
    fmt = manifest.get("format")
    if (
        directory != "outputs"
        or fmt not in ("mp4", "webm")
        or file_name != f"{uid}.{fmt}"
        or job.get("output_format") != fmt
    ):
        raise ValueError("Unapproved music output destination.")
    target = storage_url(job["output_url"], "PUT")
    expected = f"/storage/v1/object/upload/sign/autoclip-media/{user}/outputs/{file_name}"
    if urlsplit(target).path != expected:
        raise ValueError("Unapproved output signature.")
    if float(doc.get("duration", 0)) > int(job.get("max_source_seconds", 0)) + 0.02:
        raise ValueError("Edited song exceeds approved input duration.")
    downloaded = {}
    for item in assets:
        identifier = str(UUID(str(item["id"])))
        path = item["path"]
        if (
            identifier in downloaded
            or not isinstance(path, str)
            or not path.startswith(user + "/uploads/")
            or path.count("/") != 2
            or Path(path).suffix.lower() not in AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
            or str(UUID(Path(path).stem)) != Path(path).stem
        ):
            raise ValueError("Unowned, duplicate or unsupported input.")
        url = storage_url(item["source_url"], "GET")
        if urlsplit(url).path != "/storage/v1/object/sign/autoclip-media/" + path:
            raise ValueError("Signed input does not match account/media ticket.")
        path_local = folder / f"{identifier}{Path(path).suffix.lower()}"
        download(url, path_local)
        downloaded[identifier] = path_local
    song_id = str(UUID(str(doc["song_id"])))
    song = next((item for item in assets if item["id"] == song_id), None)
    if not song or song["media_type"] != "audio":
        raise ValueError("Finished audio is unavailable.")
    footage = {
        item["id"]: downloaded[item["id"]] for item in assets if item.get("media_type") == "video"
    }
    if not footage:
        raise ValueError("No video footage was supplied.")
    destination = folder / file_name
    info = render_music_video(
        downloaded[song_id],
        footage,
        doc,
        destination,
        resolution=manifest["resolution"],
        aspect=manifest["aspect"],
        codec=manifest["codec"],
        format_name=fmt,
    )
    receipt = {
        **upload_result(target, destination, job["output_path"]),
        **info,
        "kind": "video",
        "source_seconds": round(float(doc["duration"]), 3),
    }
    check_worker_receipt({"payload": {"music": manifest}}, receipt)
    return receipt
