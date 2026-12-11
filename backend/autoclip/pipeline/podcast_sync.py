"""Match recording start times using onset correlation (the Cutcast approach).

Portions adapted from Cutcast src/shared/sync.ts
https://github.com/BoazCohenJ/Cutcast/tree/a230508ccf93d428fc363c45cb8883d9ce523de4
MIT License. Copyright (c) 2026 BoazCohenJ.
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from .ffmpeg import ffmpeg_path

HZ = 50


def envelope(path: Path, stream: int = 0) -> np.ndarray:
    """Decode in blocks so hour-long raw PCM is never held in memory."""
    command = [
        ffmpeg_path(),
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        f"0:a:{stream}",
        "-ac",
        "1",
        "-ar",
        "8000",
        "-f",
        "f32le",
        "pipe:1",
    ]
    samples_per_cell = 8000 // HZ
    block_bytes = samples_per_cell * 4
    levels = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        carry = b""
        while data := proc.stdout.read(block_bytes * 500):
            data = carry + data
            complete = len(data) // block_bytes * block_bytes
            if complete:
                samples = np.frombuffer(data[:complete], dtype="<f4").reshape(-1, samples_per_cell)
                levels.append(np.sqrt(np.mean(samples * samples, axis=1)))
            carry = data[complete:]
        if proc.wait():
            raise ValueError(f"Could not read the audio in {path.name}.")
    return np.concatenate(levels) if levels else np.empty(0, dtype=np.float32)


def _feature(level: np.ndarray) -> np.ndarray:
    if len(level) < HZ:
        raise ValueError("The shared audio is too short. Enter a start offset.")
    log = np.log(level + 1e-4)
    pad = np.pad(log, (HZ // 2, HZ - 1 - HZ // 2), mode="edge")
    smooth = np.convolve(pad, np.ones(HZ) / HZ, mode="valid")
    onsets = np.maximum(log - smooth, 0)
    return (onsets - onsets.mean()) / max(onsets.std(), 1e-5)


def _lag(a: np.ndarray, b: np.ndarray, *, max_lag: int | None = None) -> int:
    # Positive lag means B started later than A. Reject repeated rhythms and
    # weak overlap; a manual correction is safer than an arbitrary peak.
    size = 1 << (len(a) + len(b) - 2).bit_length()
    correlation = np.fft.irfft(np.fft.rfft(a, size) * np.fft.rfft(b, size).conj(), size)
    lags = np.arange(1 - len(b), len(a))
    scores = correlation[lags % size]
    overlaps = np.minimum(len(a), lags + len(b)) - np.maximum(0, lags)
    allowed = overlaps >= min(min(len(a), len(b)) * 0.55, HZ * 120)
    if max_lag is not None:
        allowed &= abs(lags) <= max_lag
    scores = np.where(allowed, scores / np.maximum(overlaps, 1) ** 0.6, -np.inf)
    peak = int(np.argmax(scores))
    rivals = scores[abs(lags - lags[peak]) > HZ]
    norm = correlation[lags[peak] % size] / max(1, overlaps[peak])
    if norm < 0.19 or scores[peak] < max(0.0, rivals.max(initial=0)) * 1.22:
        raise ValueError("Shared audio could not be matched confidently. Enter a start offset.")
    return int(lags[peak])


def align(reference: np.ndarray, other: np.ndarray) -> tuple[float, float]:
    """Return global start seconds and local seconds per global second."""
    a, b = _feature(reference), _feature(other)
    lag = _lag(a, b)
    overlap_start, overlap_end = max(0, lag), min(len(a), lag + len(b))
    if overlap_end - overlap_start < HZ * 120:
        return lag / HZ, 1.0
    # Check camera/microphone clock differences from two minutes onward,
    # not only episodes exceeding ten minutes.
    window = min(HZ * 120, (overlap_end - overlap_start) // 3)
    points = [overlap_start, overlap_end - window]
    try:
        shifts = [
            _lag(a[p : p + window], b[p - lag : p - lag + window], max_lag=HZ * 5) for p in points
        ]
    except ValueError:
        return lag / HZ, 1.0
    # lag(t) = t - local(t). Two independently matched windows determine drift.
    rate = 1 - (shifts[1] - shifts[0]) / (points[1] - points[0])
    if not 0.998 <= rate <= 1.002:
        raise ValueError("Recording clocks diverge too far. Align or resample the recording first.")
    mid = points[0] + window / 2
    offset = mid - (mid - lag - shifts[0]) / rate
    return offset / HZ, rate
