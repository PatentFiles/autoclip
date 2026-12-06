"""Reproducibly synthesize three ORIGINAL, instrumental stock beds.

No third-party recordings or sample libraries used. All melodies and drum
patterns below are created from simple oscillators and noise. Generated MP3s
are bundled for both web previews and RunPod audio mixing.
"""

from __future__ import annotations

import math
import random
import subprocess
import tempfile
import wave
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "frontend" / "public" / "music"
OUT.mkdir(parents=True, exist_ok=True)
RATE = 22_050
LENGTH = 20
PATTERNS = {
    "warm-pulse": (92, [48, 55, 60, 64], [(0, 7), (2, 9), (5, 12), (7, 14)], 4),
    "night-drive": (82, [45, 52, 57, 60], [(0, 3), (3, 7), (5, 10), (7, 14)], 7),
    "quiet-focus": (68, [50, 57, 61, 64], [(0, 9), (4, 12), (7, 14), (9, 16)], 9),
}


def note(note_num: int) -> float:
    return 440 * (2 ** ((note_num - 69) / 12))


def render(
    slug: str, tempo: int, chord: list[int], melody: list[tuple[int, int]], seed: int
) -> None:
    rnd = random.Random(seed)
    samples = array("h")
    beat = 60 / tempo
    bars = 4 * beat
    melody_notes = [(n, v) for n, v in melody]
    for i in range(LENGTH * RATE):
        t = i / RATE
        at = t % bars
        phase = at / beat
        # Soft chord pad with slow attack and gentle vibrato.
        fade = min(1.0, at * 0.5) * min(1.0, (bars - at) * 1.2)
        pad = sum(
            math.sin(2 * math.pi * note(p) * t + 0.05 * math.sin(2.2 * t)) for p in chord
        ) / len(chord)
        # Simple repeating pitched arpeggiation.
        beat_index = int(phase * 2)
        pitch = chord[beat_index % len(chord)] + (12 if beat_index % 4 else 0)
        dt = (phase * 2) % 1
        arp = math.sin(2 * math.pi * note(pitch) * t) * (1 - dt) ** 2.0
        # Rounded bass with kick sidechain-style decay.
        bass = math.sin(2 * math.pi * note(chord[0] - 12) * t) * 0.36 * math.exp(-1.1 * (phase % 2))
        # Deterministic kicks / hats; drum noise is *synthesized*, not sampled.
        kick_phase = (t / beat) % 2
        kick_dt = kick_phase * beat
        kick = (
            math.sin(2 * math.pi * (72 * kick_dt - 34 * kick_dt * kick_dt))
            * math.exp(-25 * kick_dt)
            if kick_dt < 0.3
            else 0
        )
        hat_dt = (t / (beat / 2)) % 1 * (beat / 2)
        hat = rnd.uniform(-1, 1) * math.exp(-70 * hat_dt)
        if slug == "quiet-focus":
            kick *= 0.1
            hat *= 0.12
        # Simple melody on every other bar, using chord degrees.
        mel = 0.0
        if slug != "quiet-focus":
            for at_beat, offset in melody_notes:
                age = at - at_beat * beat / 4
                if 0 <= age < beat:
                    mel += math.sin(2 * math.pi * note(chord[0] + offset + 12) * t) * math.exp(
                        -3 * age
                    )
        level = 0.28 * pad * fade + 0.26 * arp + bass + 0.19 * kick + 0.11 * hat + 0.12 * mel
        level = math.tanh(level * 1.25) * 0.71
        samples.append(int(max(-1, min(1, level)) * 32767))
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / "music.wav"
        with wave.open(str(wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(RATE)
            wf.writeframes(samples.tobytes())
        output = OUT / (slug + ".mp3")
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-y",
                "-i",
                str(wav),
                "-c:a",
                "libmp3lame",
                "-b:a",
                "96k",
                str(output),
            ],
            check=True,
            timeout=90,
        )
        print(slug, output.stat().st_size)


if __name__ == "__main__":
    for slug, (bpm, chord, melody, seed) in PATTERNS.items():
        render(slug, bpm, chord, melody, seed)
