"""Music-video planning, measured shot grading and bounded FFmpeg rendering.

A finished song is the master clock. Video edits are revisioned JSON: preview,
adjust and save without flattening the video before paid rendering. The worker
runs without customer database credentials and reads only signed owner paths.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import numpy as np

from cloud.rhythm import analyze_beat as analyze_beat
from cloud.rhythm import waveform as waveform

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


# Shared by arrangement and music-promo selection.


def source_sync(master, recording, rate=8000):
    """Find camera scratch-audio placement on the complete mastered song.

    Match independent windows with locally normalized FFT correlation. A
    repeated chorus or clock drift is not a confident match. Offsets use the
    convention master_time = camera_time + offset.
    """
    from scipy.signal import correlate, resample_poly

    unknown = {"offset": None, "confidence": 0.0, "status": "manual"}
    if len(master) < rate * 2 or len(recording) < rate:
        return unknown
    stride = max(1, rate // 2000)
    hz = rate / stride
    a = resample_poly(np.asarray(master, dtype=np.float32), 1, stride)
    b = resample_poly(np.asarray(recording, dtype=np.float32), 1, stride)
    # First difference reduces DC and slow level changes in scratch audio.
    a = np.diff(a, prepend=a[0])
    b = np.diff(b, prepend=b[0])
    if np.std(a) < 1e-5 or np.std(b) < 1e-5:
        return unknown
    window = min(int(6 * hz), len(b), len(a) // 2)
    if window < hz:
        return unknown
    # Prefix sums yield energy and mean for each matching-length master
    # region, preventing short loud fragments from dominating correlation.
    total = np.concatenate(([0.0], np.cumsum(a, dtype=np.float64)))
    energy = np.concatenate(([0.0], np.cumsum(a * a, dtype=np.float64)))
    variance = np.maximum(
        energy[window:] - energy[:-window] - (total[window:] - total[:-window]) ** 2 / window, 1e-12
    )
    positions = np.unique(np.linspace(0, max(0, len(b) - window), 5).astype(int))
    matches = []
    for pos in positions:
        segment = b[pos : pos + window].copy()
        segment -= segment.mean()
        norm = np.linalg.norm(segment)
        if norm < 1e-5:
            continue
        score = np.abs(correlate(a, segment, mode="valid", method="fft")) / (
            np.sqrt(variance) * norm + 1e-9
        )
        peak = int(np.argmax(score))
        best = min(1.0, float(score[peak]))
        # Exclude nearby lobes; another nearly equal match elsewhere in the
        # song means this window cannot independently prove placement.
        exclude = int(hz * 0.15)
        rival = max(
            float(score[: max(0, peak - exclude)].max(initial=0)),
            float(score[peak + exclude + 1 :].max(initial=0)),
        )
        if best >= 0.22 and best >= 1.20 * rival:
            matches.append(((peak - pos) / hz, best, pos / hz))
    if not matches:
        return unknown
    if len(matches) == 1:
        # One short, highly distinctive take is acceptable; a long recording
        # requires independent corroboration.
        off, score, _ = matches[0]
        if len(b) > window * 1.6 or score < 0.65:
            return {**unknown, "confidence": round(score, 3)}
        return {
            "offset": round(off, 4),
            "confidence": round(score, 3),
            "status": "matched",
            "matches": 1,
        }
    offsets = np.array([m[0] for m in matches])
    median = float(np.median(offsets))
    agreeing = [m for m in matches if abs(m[0] - median) <= 0.025]
    if len(agreeing) < max(2, math.ceil(len(matches) * 0.75)):
        return {
            **unknown,
            "confidence": round(max(m[1] for m in matches), 3),
            "drift_seconds": round(float(np.ptp(offsets)), 4),
        }
    # Report drift across independent matched windows. Do not silently
    # declare a changing camera clock synchronized.
    spread = float(np.ptp([m[0] for m in agreeing]))
    if spread > 0.035:
        return {**unknown, "drift_seconds": round(spread, 4)}
    return {
        "offset": round(float(np.median([m[0] for m in agreeing])), 4),
        "confidence": round(float(np.median([m[1] for m in agreeing])), 3),
        "status": "matched",
        "matches": len(agreeing),
        "drift_seconds": round(spread, 4),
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


def clip_group(name):
    """Read the normalized upload label or a numbered filename/folder."""
    name = str(name).replace("\\", "/")
    for part in name.split("/"):
        match = re.match(r"^(?:(?:clip|shot|scene)[ _-]*)?(\d+)(?=$|[ _.-])", part, re.I)
        if match and 1 <= int(match[1]) <= 9999:
            return int(match[1])
    return None


def ordered_boundaries(videos, duration, target, beat_times):
    """Reserve a contiguous section for each numbered shot group.

    Alternate takes share one section; they are not separate story beats.
    Divide time by usable footage capacity, then snap feasible cuts to beats.
    Never create a nonexistent take, repeat a short group to fill time, or
    silently omit a requested group.
    """
    groups = {}
    for video in videos:
        group = clip_group(video.get("name", ""))
        if group is None:
            raise ValueError("Ordered editing requires a numbered clip group for every video.")
        groups.setdefault(group, []).append(video)
    ordered = sorted(groups.items())
    capacities = [max(float(v["duration_seconds"]) for v in takes) for _, takes in ordered]
    if sum(capacities) + 0.001 < duration:
        raise ValueError(
            "The numbered groups do not cover the whole song. "
            "Add longer takes or choose free montage."
        )
    if duration < 0.65 * len(ordered):
        raise ValueError("The song is too short to include every numbered shot group.")
    remaining = duration
    cursor = 0.0
    sections = []
    for i, ((group, takes), capacity) in enumerate(zip(ordered, capacities, strict=True)):
        after = capacities[i + 1 :]
        minimum = max(0.65, remaining - sum(after))
        maximum = min(capacity, remaining - 0.65 * len(after))
        if minimum > maximum + 0.001:
            raise ValueError("A numbered group is too short to fit the song.")
        ideal = max(minimum, min(maximum, remaining * capacity / sum(capacities[i:])))
        if not after:
            end = duration
        else:
            goal = cursor + ideal
            choices = [
                b
                for b in beat_times
                if cursor + minimum <= b <= cursor + maximum and abs(b - goal) <= 0.30
            ]
            end = min(choices, key=lambda b: abs(b - goal)) if choices else goal
        end = round(end, 3)
        # At most 160 total shots. Short groups remain intact.
        pieces = max(1, math.ceil((end - cursor) / max(target, duration / 140)))
        start = cursor
        for j in range(1, pieces + 1):
            aim = cursor + (end - cursor) * j / pieces
            possible = [
                b
                for b in beat_times
                if start + 0.45 <= b <= end - 0.45 * (pieces - j) and abs(b - aim) <= 0.30
            ]
            cut = (
                end
                if j == pieces
                else round(min(possible, key=lambda b: abs(b - aim)) if possible else aim, 3)
            )
            if cut - start < 0.10:
                raise ValueError("A numbered group has an unusably short cut.")
            sections.append((start, cut, takes, cursor, group))
            start = cut
        remaining = duration - end
        cursor = end
    if len(sections) > MAX_SHOTS:
        raise ValueError("Ordered edit exceeds the shot limit. Choose a slower pacing.")
    return sections


def make_timeline(
    song_id, videos, song_seconds, beats, style, look, *, captions=None, density=1.0, ordered=False
):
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
    if not ordered and maximum_take < min(duration, target) - 0.15:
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
    sections = (
        ordered_boundaries(videos, duration, target, beat_times)
        if ordered
        else [(a, b, videos, 0.0, None) for a, b in zip(boundaries, boundaries[1:], strict=False)]
    )
    shots = []
    use_counts = {str(v["id"]): 0 for v in videos}
    energy = beats.get("energy") or []
    peak_energy = max(energy, default=1) or 1
    energetic = style in ("drill", "trap", "rock", "edm", "pop", "afrobeats", "psychedelic")
    for idx, (start, end, pool, group_start, group) in enumerate(sections):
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
        eligible_sources = [
            v
            for v in pool
            if float(v["duration_seconds"]) >= span - 0.001
            and (
                not ordered
                or precisely_matched(v)
                or float(v["duration_seconds"]) >= end - group_start - 0.001
            )
        ]
        if not eligible_sources:
            raise ValueError("No footage can cover a required edit segment.")
        # Prefer matched performance; never label an unverified in-point synced.
        source = max(eligible_sources, key=lambda v: (precisely_matched(v), shot_score(v)))
        use_counts[str(source["id"])] += 1
        length = bounded_number(source["duration_seconds"], 0.2, 21600, "video duration")
        offset = source.get("sync_offset")
        synced = precisely_matched(source)
        if synced:
            take_start = max(0, start - float(offset))
        elif ordered:
            take_start = min(max(0, start - group_start), max(0, length - span))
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
                "clip_group": group,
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
        "sequence_mode": "ordered" if ordered else "montage",
        "beat_analysis": {
            k: beats.get(k)
            for k in ("bpm", "confidence", "reliable", "rms", "energy", "beat_times")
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
    if abs(duration - float(song["duration_seconds"])) > 0.01:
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
        if abs(start - previous) > 0.002:
            raise ValueError("The timeline contains a gap or overlapping edit.")
        if source + end - start > float(video["duration_seconds"]) + 0.20:
            raise ValueError("A shot exceeds the available recording.")
        transition = item.get("transition", "cut")
        if transition not in TRANSITIONS or (i == 0 and transition != "cut"):
            raise ValueError("Unsupported transition or first-shot fade.")
        overlap = bounded_number(item.get("transition_seconds", 0), 0, 0.8, "transition duration")
        if transition == "cut" or overlap < 0.08:
            overlap = 0
            transition = "cut"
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
                "transition": transition,
                "transition_seconds": round(overlap, 3),
            }
        )
        previous = end
    if abs(previous - duration) > 0.002:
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
    titles = document.get("titles", [])
    if not isinstance(titles, list) or len(titles) > 50:
        raise ValueError("Use at most 50 title overlays.")
    clean_titles = []
    for item in titles:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("text"), str)
            or not 1 <= len(item["text"]) <= 250
        ):
            raise ValueError("Invalid title text.")
        first = bounded_number(item.get("start"), 0, duration, "title start")
        last = bounded_number(item.get("end"), first + 0.01, duration + 0.02, "title end")
        font = item.get("font", "Arial")
        effect = item.get("effect", "fade")
        color = item.get("color", "#ffffff")
        background = item.get("background", "#000000")
        if font not in (
            "Arial",
            "DejaVu Sans",
            "Liberation Serif",
            "DejaVu Sans Mono",
        ) or effect not in ("none", "fade"):
            raise ValueError("Unsupported title font or animation.")
        if (
            not isinstance(color, str)
            or not isinstance(background, str)
            or not all(re.fullmatch(r"#[0-9a-fA-F]{6}", x) for x in (color, background))
        ):
            raise ValueError("Invalid title color.")
        clean_titles.append(
            {
                "id": str(UUID(str(item.get("id")))),
                "text": item["text"],
                "start": round(first, 3),
                "end": round(last, 3),
                "font": font,
                "effect": effect,
                "color": color,
                "background": background,
                "size": bounded_number(item.get("size", 64), 18, 180, "title size"),
                "opacity": bounded_number(item.get("opacity", 1), 0, 1, "title opacity"),
                "background_opacity": bounded_number(
                    item.get("background_opacity", 0), 0, 1, "title background opacity"
                ),
                "x": bounded_number(item.get("x", 50), 5, 95, "title horizontal position"),
                "y": bounded_number(item.get("y", 30), 5, 95, "title vertical position"),
            }
        )
    return {**document, "shots": clean, "titles": clean_titles}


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


def captions_ass(captions, target, titles=None, width=1920, height=1080):
    header = (
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\n\n"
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

    # Styles are generated only from validated numeric/color/font choices.
    def ass_color(value, alpha):
        rgb = value.removeprefix("#")
        return f"&H{round(255 * (1 - alpha)):02X}{rgb[4:6]}{rgb[2:4]}{rgb[:2]}"

    for i, title in enumerate(titles or []):
        name = f"Title{i}"
        border = 3 if title["background_opacity"] > 0 else 1
        style = (
            f"Style: {name},{title['font']},{title['size'] * height / 1080:.2f},"
            f"{ass_color(title['color'], title['opacity'])},&H000000FF,"
            f"{ass_color(title['background'], title['background_opacity'])},&HFF000000,"
            f"0,0,0,0,100,100,0,0,{border},{8 if border == 3 else 0},0,5,0,0,0,1\n"
        )
        header = header.replace("[Events]", style + "[Events]")
        clean = title["text"].replace("\\", "").replace("{", "(").replace("}", ")")
        clean = clean.replace("\r", " ").replace("\n", r"\N")
        x, y = round(width * title["x"] / 100), round(height * title["y"] / 100)
        fade = min(300, round((title["end"] - title["start"]) * 250))
        tags = r"{\an5\pos(" + str(x) + "," + str(y) + ")"
        if title["effect"] == "fade":
            tags += r"\fad(" + str(fade) + "," + str(fade) + ")"
        tags += "}"
        lines.append(
            f"Dialogue: 1,{ass_timestamp(title['start'])},{ass_timestamp(title['end'])},"
            f"{name},,0,0,0,,{tags}{clean}"
        )
    for cue in captions:
        clean = cue["text"].replace("\\", "").replace("{", "(").replace("}", ")")
        clean = clean.replace("\r", " ").replace("\n", " ")
        lines.append(
            f"Dialogue: 0,{ass_timestamp(float(cue['start']))},"
            f"{ass_timestamp(float(cue['end']))},Default,,0,0,0,,{clean}"
        )
    target.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def audio_stream(path):
    """Inspect the original audio stream without resampling or normalizing."""
    try:
        info = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_streams",
                    "-of",
                    "json",
                    str(path),
                ],
                timeout=30,
            )
        )
        return info["streams"][0]
    except (OSError, subprocess.SubprocessError, ValueError, IndexError, KeyError) as exc:
        raise ValueError("The original master audio stream could not be verified.") from exc


def audio_fingerprint(path):
    """Hash every decoded audio sample in canonical 32-bit PCM order."""
    try:
        return subprocess.check_output(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-c:a",
                "pcm_s32le",
                "-f",
                "hash",
                "-hash",
                "sha256",
                "pipe:1",
            ],
            timeout=120,
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not verify the full mastered audio.") from exc


def master_audio_args(path, format_name):
    """Preserve compressed packets where supported; PCM/FLAC to lossless ALAC.

    ALAC supports up to 24-bit integer PCM. Reject masters that would otherwise
    silently lose precision. Explicit WebM selection is a lossy delivery copy.
    """
    info = audio_stream(path)
    codec = info.get("codec_name")
    if format_name == "webm":
        return ["-c:a", "libopus", "-b:a", "256k"], "lossy_webm"
    if codec in ("aac", "alac", "mp3"):
        return ["-c:a", "copy"], "stream_copy"
    bits = int(info.get("bits_per_raw_sample") or info.get("bits_per_sample") or 0)
    if info.get("sample_fmt") in ("flt", "fltp", "dbl", "dblp") or bits > 24:
        raise ValueError(
            "This master exceeds MP4 lossless integer precision. "
            "Use an original 16/24-bit WAV, FLAC or ALAC master."
        )
    if codec == "flac" or str(codec).startswith("pcm_"):
        return ["-c:a", "alac"], "lossless_alac"
    raise ValueError(
        "This audio codec cannot be preserved in MP4. Upload WAV, FLAC, ALAC, AAC or MP3."
    )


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
        # Quantize every edge against the *absolute* picture frame clock.
        # Never round individual clip lengths independently (which accumulates).
        shots = []
        for idx, raw in enumerate(doc["shots"]):
            first = round(raw["start"] * fps)
            last = (
                math.ceil(doc["duration"] * fps - 1e-7)
                if idx == len(doc["shots"]) - 1
                else round(raw["end"] * fps)
            )
            if last <= first:
                raise ValueError("A shot is shorter than one output frame.")
            overlap = round(raw["transition_seconds"] * fps) / fps
            if raw["transition"] == "cut" or overlap < 0.08:
                overlap = 0
            shots.append(
                {
                    **raw,
                    "start": first / fps,
                    "end": last / fps,
                    "transition_seconds": overlap,
                    "transition": raw["transition"] if overlap else "cut",
                }
            )
        for idx, shot in enumerate(shots):
            length = shot["end"] - shot["start"]
            next_o = shots[idx + 1]["transition_seconds"] if idx + 1 < len(shots) else 0
            frame_count = round((length + next_o) * fps)
            file = folder / f"shot-{idx:03d}.mkv"
            filt = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,fps={fps},"
                f"{grade_filter(shot['grade'])},"
                f"tpad=stop_mode=clone:stop_duration={next_o + 0.08:.3f},"
                f"trim=end_frame={frame_count},setpts=PTS-STARTPTS"
            )
            _ff(
                "-ss",
                f"{shot['source_start']:.3f}",
                "-i",
                str(videos[shot["source_id"]]),
                "-an",
                "-vf",
                filt,
                "-frames:v",
                str(frame_count),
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
        if (doc.get("captions_enabled") and doc.get("captions")) or doc.get("titles"):
            subtitle = folder / "captions.ass"
            captions_ass(
                doc["captions"] if doc.get("captions_enabled") else [],
                subtitle,
                doc.get("titles"),
                width,
                height,
            )
            escaped = str(subtitle).replace("\\", "/").replace(":", "\\:")
            caption_args = ["-vf", f"ass='{escaped}'"]
        file_args = ["-movflags", "+faststart"] if format_name == "mp4" else []
        audio_args, audio_fidelity = master_audio_args(song, format_name)
        # The original audio is muxed AFTER rendering the picture. No -shortest,
        # -t, normalization or sample-rate override may truncate the master.
        # Round the visual length UP to a video frame, not down to a PCM sample.
        actual_song_duration = media_duration(song)
        if abs(actual_song_duration - doc["duration"]) > 0.01:
            raise ValueError("The edit must cover the entire original master song.")
        frames = math.ceil(actual_song_duration * fps - 1e-7)
        video_only = folder / ("picture." + format_name)
        graph = (
            f"fps={fps},tpad=stop_mode=clone:stop_duration=0.12,"
            f"trim=end_frame={frames},setpts=PTS-STARTPTS"
        )
        if caption_args:
            graph += "," + caption_args[1]
        _ff(
            "-i",
            str(visual),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            graph,
            "-frames:v",
            str(frames),
            "-pix_fmt",
            "yuv420p",
            *encoder,
            str(video_only),
            timeout=max(240, int(doc["duration"] * 24)),
        )
        _ff(
            "-i",
            str(video_only),
            "-i",
            str(song),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            *audio_args,
            *file_args,
            str(destination),
            timeout=max(180, int(doc["duration"] * 4)),
        )
        if audio_fidelity != "lossy_webm":
            if audio_fingerprint(song) != audio_fingerprint(destination):
                raise ValueError(
                    "Master audio samples changed during export. "
                    "Try a 16/24-bit WAV or FLAC master."
                )
            original = audio_stream(song)
            exported = audio_stream(destination)
            for field in ("sample_rate", "channels"):
                if original.get(field) != exported.get(field):
                    raise ValueError("Export changed master audio sample rate or channel count.")
    if not destination.is_file() or destination.stat().st_size < 1000:
        raise ValueError("No finished video was produced.")
    actual = media_duration(str(destination))
    picture = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-show_streams",
                "-of",
                "json",
                str(destination),
            ],
            timeout=30,
        )
    )["streams"][0]
    if int(picture.get("nb_read_packets", 0)) != frames:
        raise ValueError("The video picture frame count does not match the master clock.")
    if abs(actual - doc["duration"]) > max(0.08, 2 / fps):
        raise ValueError("Render duration no longer matches the finished song.")
    return {
        "duration": actual,
        "shots": len(shots),
        "resolution": resolution,
        "aspect": aspect,
        "codec": codec,
        "format": format_name,
        "audio_fidelity": audio_fidelity,
        "title_count": len(doc.get("titles", [])),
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
    fidelity = result.get("audio_fidelity")
    if fidelity is not None and fidelity not in ("stream_copy", "lossless_alac", "lossy_webm"):
        raise ValueError("Invalid master audio fidelity receipt.")
    if document.get("titles") and result.get("title_count") != len(document["titles"]):
        raise ValueError("Title overlays were not rendered.")
    return {
        key: result[key]
        for key in ("kind", "resolution", "aspect", "codec", "format", "shots", "captions_status")
    } | {
        "duration": actual,
        "source_seconds": original,
        "audio_fidelity": fidelity,
        "title_count": result.get("title_count", 0),
    }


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
