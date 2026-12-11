"""Bounded, CPU-only transient and pulse analysis on the original audio clock."""

from __future__ import annotations

import numpy as np


def waveform(samples, count=160):
    chunks = np.array_split(samples, min(400, max(1, count)))
    return [
        round(float(np.sqrt(np.mean(chunk * chunk))), 4) if chunk.size else 0.0 for chunk in chunks
    ]


def analyze_beat(samples, rate=8000):
    from scipy.signal import find_peaks, stft

    samples = np.asarray(samples, dtype=np.float32)
    hop = max(1, round(rate * 0.01))
    win = min(512, max(2 * hop, round(rate * 0.04)))
    frames = samples.size // hop
    if frames < 90:
        raise ValueError("At least one second of music is required.")
    windows = samples[: frames * hop].reshape(-1, hop)
    rms = np.sqrt(np.mean(windows * windows, axis=1) + 1e-9)
    frequencies, times, spec = stft(
        samples, fs=rate, nperseg=win, noverlap=win - hop, boundary="zeros", padded=False
    )
    logmag = np.log1p(50 * np.abs(spec))
    flux = np.maximum(0, np.diff(logmag, axis=1, prepend=logmag[:, :1]))
    # Low, mid and high bands each get an independent robust scale.
    novelty = np.zeros(flux.shape[1], dtype=np.float64)
    for lower, upper in ((0, 180), (180, 1000), (1000, rate / 2 + 1)):
        band = flux[(frequencies >= lower) & (frequencies < upper)]
        if band.size:
            values = np.mean(band, axis=0)
            novelty += values / max(1e-4, float(np.percentile(values, 95)))
    novelty /= 3
    centered = novelty - novelty.mean()
    best_lag, best_score = None, 0.0
    for bpm in range(65, 191):
        lag = round(60 * rate / (hop * bpm))
        if lag >= len(centered) // 3:
            continue
        left, right = centered[lag:], centered[:-lag]
        score = float(np.dot(left, right) / (np.linalg.norm(left) * np.linalg.norm(right) + 1e-9))
        if score > best_score:
            best_lag, best_score = lag, score
    confident = best_lag is not None and best_score > 0.12 and np.max(novelty) > 0.03
    # Actual transient markers, not invented beats. A weak or irregular pulse
    # is marked unreliable; the editor may still use measured accents.
    distance = max(12, round((best_lag or 40) * 0.50))
    threshold = max(0.035, float(np.percentile(novelty, 80)))
    peaks, _ = find_peaks(novelty, distance=distance, prominence=threshold * 0.35, height=threshold)
    return {
        "bpm": round(60 * rate / (hop * best_lag), 2) if confident else None,
        "confidence": round(best_score, 3) if confident else 0.0,
        "reliable": bool(confident),
        "beat_times": [round(float(times[i]), 3) for i in peaks[:1500] if times[i] > 0],
        "rms": waveform(samples),
        "energy": [
            round(float(np.mean(rms[i : i + round(rate / hop)])), 5)
            for i in range(0, frames, round(rate / hop))
        ],
    }
