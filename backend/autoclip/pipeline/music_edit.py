"""Find musical cut points locally, then conform generated shots to the song clock."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .ffmpeg import ffmpeg_path, ffprobe_path, probe

FPS = 24
STYLES = {
    ("realism"): (
        "Photoreal live-action cinematography, natural light, believable movement and perspective."
    ),
    ("paper"): (
        "Hand-cut paper animation, articulated paper puppets, layered "
        "cardstock sets, tactile torn edges, physical "
        "shadows."
    ),
    ("clay"): (
        "Sculpted plasticine stop-motion animation, puppet armatures, "
        "expressive clay figures, miniature three-dimensional sets and "
        "handmade materials."
    ),
    ("cel"): (
        "Hand-drawn cel animation, graphic silhouettes, ink outlines, painted "
        "animated backgrounds and expressive "
        "poses."
    ),
    ("anime"): (
        "Cinematic hand-drawn anime, expressive linework, detailed painted "
        "scenery and dynamic "
        "staging."
    ),
    ("comic"): (
        "Animated graphic novel, bold ink lines, halftone shading, a "
        "restricted illustrated palette and dynamic "
        "depth."
    ),
}
COVERAGE = (
    "Establish the setting in a wide tracking shot. Reveal the subject in motion.",
    "Follow the same subject from a medium side angle. Give the action a clear direction.",
    "Cut close to a significant object from the scene. Let the subject interact with it.",
    "Return to a wide low-angle view. Follow a change in the action.",
    "Move closer to the protagonist for a reaction, keeping the setting identifiable.",
    "Track alongside the action with a lateral camera move, letting foreground elements pass.",
)


def analyse(path):
    """20 ms local energy/attack envelopes. Memory grows with feature count rather than PCM size."""
    rate, hop = 8000, 160
    energy, attack, count = [], [], 0
    prev = np.zeros(hop // 2 + 1, dtype=np.float32)
    window = np.hanning(hop).astype(np.float32)
    args = [
        ffmpeg_path(),
        "-hide_banner",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(rate),
        "-f",
        "s16le",
        "pipe:1",
    ]
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors) as proc,
    ):
        assert proc.stdout
        while chunk := proc.stdout.read(hop * 2 * 1500):
            samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768
            count += len(samples)
            if len(samples) % hop:
                samples = np.pad(samples, (0, hop - len(samples) % hop))
            blocks = samples.reshape(-1, hop)
            energy.extend(np.mean(blocks * blocks, axis=1))
            spectra = np.log1p(20 * np.abs(np.fft.rfft(blocks * window, axis=1)))
            change = np.diff(spectra, axis=0, prepend=prev[None, :])
            attack.extend(np.maximum(change, 0).mean(axis=1))
            prev = spectra[-1]
        if proc.wait() or not count:
            raise ValueError("This source has no readable audio track.")
    duration = count / rate
    # AAC decoders can return a final padded codec frame beyond the original
    # presentation length. Align the shot list to the selected audio stream.
    raw = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    stream = json.loads(raw.stdout).get("streams", [])
    try:
        presentation = float(stream[0].get("duration", ""))
    except (ValueError, TypeError, IndexError):
        presentation = duration
    if 0 < presentation <= duration + 0.03 and abs(presentation - duration) < 0.2:
        duration = presentation
    return duration, np.asarray(energy), np.asarray(attack)


def tempo(onset):
    # Search 65–175 BPM and prefer the earliest plausible grid at a given tempo.
    if len(onset) < 150 or float(np.std(onset)) < 0.001:
        return None
    # For very long tracks the middle 90 seconds is a bounded tempo sample.
    start = max(0, len(onset) // 2 - 2250)
    values = onset[start : start + 4500]
    values = np.maximum(values - float(np.median(values)), 0)
    power = float(values @ values)
    if power <= 1e-6:
        return None
    lags = range(17, 47)
    scores = [float(values[lag:] @ values[:-lag]) / power for lag in lags]
    best = max(scores)
    if best < 0.16:
        return None
    lag = next(lag for lag, score in zip(lags, scores, strict=False) if score >= best * 0.96)
    return round(3000 / lag, 1)


def storyboard(path, idea, style, seed):
    duration, energy, attack = analyse(path)
    bpm = tempo(attack)
    count = max(1, math.ceil(duration * FPS - 1e-6))
    if bpm:
        beat = 60 / bpm
        period = beat * 8 if beat * 8 <= 4.8 else beat * 4
    else:
        period = 4.0
    period = max(2.4, min(4.8, period))
    cuts = [0]
    while count - cuts[-1] > 5 * FPS:
        before = cuts[-1]
        # Leave a usable final shot; never generate clips longer than five seconds.
        target = min(before + round(period * FPS), count - 2 * FPS)
        lo = max(before + round(2 * FPS), target - 9)
        hi = min(before + 5 * FPS, count - 2 * FPS, target + 9)
        frames = np.arange(lo, hi + 1)
        positions = np.minimum(len(attack) - 1, np.rint(frames * 50 / FPS).astype(int))
        neighbourhood = attack[positions]
        weight = neighbourhood / (max(float(neighbourhood.max()), 1e-6))
        if neighbourhood.max() < 0.002:
            cut = target
        else:
            cut = int(frames[np.argmax(weight - 0.45 * np.abs(frames - target) / 9)])
        cuts.append(cut)
    cuts.append(count)
    median = float(np.median(energy))
    # A multiline treatment progresses through the song in order. One-line
    # concepts remain a common visual brief so adjacent shots share a subject.
    lines = [text.strip(" -•") for text in idea.splitlines() if text.strip(" -•")]
    scenes = lines[1:] if len(lines) > 1 else []
    common = lines[0] if lines else idea.strip()
    shots = []
    for idx, (a, b) in enumerate(zip(cuts, cuts[1:], strict=False)):
        start, end = a / FPS, b / FPS
        intensity = float(
            np.mean(energy[round(start * 50) : max(round(start * 50) + 1, round(end * 50))])
        )
        direction = (
            "Bring the action to a visual resolution."
            if idx == len(cuts) - 2 and idx > 0
            else COVERAGE[idx % len(COVERAGE)]
        )
        movement = (
            "Energetic movement with a decisive camera action."
            if intensity > median * 1.5
            else "Measured camera movement, readable composition."
        )
        scene = (
            scenes[min(len(scenes) - 1, int((a + b) / 2 / count * len(scenes)))] if scenes else ""
        )
        treatment = " ".join(x for x in (common, scene, direction, movement) if x)
        shots.append(
            {
                "id": f"shot-{idx + 1:04d}",
                "index": idx + 1,
                "start": start,
                "end": min(end, duration),
                "frames": b - a,
                "prompt": f"{STYLES[style]} {treatment}",
                "seed": (seed + idx * 7919) % (2**31),
                "state": "pending",
            }
        )
    return duration, bpm, shots


def dimensions(engine, aspect):
    w, h = (1280, 704) if engine == "wan22_ti2v_5b" else (832, 480)
    if engine == "higgsfield-kling-flash":
        w, h = 1280, 720
    if aspect == "9:16":
        return h, w
    if aspect == "1:1":
        return (864, 864) if w == 1280 else (640, 640)
    return w, h


def conform(raw, output, frames, aspect):
    # Use a true requested presentation ratio across engines. Model-native latent
    # dimensions can be slightly closer to 1.73 or 1.82 than the delivered 16:9.
    src = probe(raw)
    if not src.has_video or not src.width or not src.height or src.duration_s <= 0:
        raise ValueError("The generator returned an empty or unreadable video.")
    if src.duration_s < frames / FPS - 0.17:
        raise ValueError("The generator returned a truncated shot. Resume to regenerate it.")
    w, h = (720, 1280) if aspect == "9:16" else (960, 960) if aspect == "1:1" else (1280, 720)
    vf = (
        f"scale={w}:{h}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h},setsar=1,fps={FPS},tpad=stop_mode=clone:stop_duration=0.2"
    )
    subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-i",
            str(raw),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            vf,
            "-frames:v",
            str(frames),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-video_track_timescale",
            "24000",
            str(output),
        ],
        check=True,
        capture_output=True,
    )


def assemble(directory, song, shots, duration, target):
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        listing = Path(temp) / "shots.txt"
        # All generated clip IDs are internal. A relative listing also supports
        # Windows profile paths containing apostrophes or non-ASCII names.
        listing.write_text(
            "".join(
                f"file '../shots/{s['asset']}'\nduration {s['frames'] / FPS:.9f}\n" for s in shots
            ),
            encoding="utf8",
        )
        info = probe(song)
        # A song inside a video may start after the video track. The storyboard
        # starts at the first audio sample; normalise that stream's timestamps.
        if not info.has_video and info.audio_codec in {"aac", "mp3", "alac"}:
            audio = ["-c:a", "copy"]
        else:
            audio = ["-af", "asetpts=PTS-STARTPTS", "-c:a", "aac", "-b:a", "320k"]
        subprocess.run(
            [
                ffmpeg_path(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(listing),
                "-i",
                str(song),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                *audio,
                "-t",
                f"{duration:.9f}",
                "-movflags",
                "+faststart",
                str(target),
            ],
            check=True,
            capture_output=True,
        )
