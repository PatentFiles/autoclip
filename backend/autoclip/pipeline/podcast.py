"""Local multi-camera podcast assembly. All edit decisions share a 30 fps clock."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from . import sponsorship
from .ffmpeg import display_dimensions, ffmpeg_path, ffprobe_path
from .podcast_sync import HZ, align, envelope

FPS = 30
AUDIO_RATE = 48000


def media(path):
    args = [
        ffprobe_path(),
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(args, capture_output=True, check=True, timeout=90)
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next(
        (
            s
            for s in streams
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio = [s for s in streams if s["codec_type"] == "audio"]
    seconds = float(data["format"].get("duration", 0))
    if not math.isfinite(seconds) or seconds <= 0 or not (video or audio):
        raise ValueError("Select a video or audio recording with a known duration.")
    width, height = display_dimensions(video) if video else (0, 0)
    return {
        "duration": seconds,
        "width": width,
        "height": height,
        "audio_count": len(audio),
        "video_stream": video["index"] if video else None,
    }


def _run(args):
    proc = subprocess.run(
        [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        capture_output=True,
    )
    if proc.returncode:
        raise ValueError(proc.stderr.decode("utf-8", "replace")[-1200:] or "FFmpeg render failed.")


def _runs(flag):
    boundaries = np.flatnonzero(np.diff(np.r_[False, flag, False]))
    return zip(boundaries[::2], boundaries[1::2], strict=False)


def decisions(tracks, main, levels, settings):
    frame_count = max(1, int(main["duration"] * FPS))
    # A protected read may end in a partial final video frame. Keep that frame
    # and its remaining audio rather than rounding away the end of the read.
    if settings.get("sponsor_ranges"):
        last_read = max(r["end"] for r in settings["sponsor_ranges"])
        frame_count = max(frame_count, math.ceil(min(main["duration"], last_read) * FPS - 1e-8))
    clocks = np.arange(frame_count) / FPS
    selected = [t for t in tracks if t["role"] != "off"]
    if not selected:
        raise ValueError("Choose at least one microphone or shared mix.")
    signals = {}
    for t in selected:
        indexes = np.floor((clocks - t["start"]) * t["rate"] * HZ).astype(int)
        level = levels[t["id"]]
        signals[t["id"]] = np.where(
            (indexes >= 0) & (indexes < len(level)), level[np.clip(indexes, 0, len(level) - 1)], 0
        )
    keep = np.ones(frame_count, dtype=bool)
    if settings["remove_silence"]:
        volume = np.maximum.reduce(list(signals.values()))
        quiet = volume < 10 ** (settings["threshold_db"] / 20)
        pad = round(settings["padding"] * FPS)
        for start, end in _runs(quiet):
            if end - start >= math.ceil(settings["min_silence"] * FPS):
                keep[
                    start + (pad if start else 0) : max(
                        start, end - (pad if end < frame_count else 0)
                    )
                ] = False
    cameras = {t["id"]: t for t in tracks if t["width"]}
    linked = [t for t in selected if t["role"] in cameras]
    camera_ids = [main["id"]] * frame_count
    if not linked and settings.get("rotate_shared") and len(cameras) > 1:
        # Without individual microphones a speaker cannot be identified. Make
        # the user's timed cutaways deterministic on the original episode clock.
        cycle = [main, *(t for t in cameras.values() if t["id"] != main["id"])]
        interval = max(1, round(settings.get("angle_seconds", 16) * FPS))
        for start in range(0, frame_count, interval):
            candidate = cycle[(start // interval) % len(cycle)]
            first = max(start, math.ceil(candidate["start"] * FPS))
            last = min(
                start + interval,
                frame_count,
                int((candidate["start"] + candidate["duration"] / candidate["rate"]) * FPS),
            )
            if last > first:
                camera_ids[first:last] = [candidate["id"]] * (last - first)
    if linked:
        energies = []
        for t in linked:
            signal = signals[t["id"]]
            width = min(frame_count, max(1, int(FPS * 0.45)))
            normalized = signal / max(float(np.quantile(signal, 0.95)), 0.02)
            score = np.convolve(normalized, np.ones(width) / width, mode="same")
            cam = cameras[t["role"]]
            valid = (clocks >= cam["start"]) & (
                clocks < cam["start"] + cam["duration"] / cam["rate"]
            )
            energies.append(np.where(valid, score, -1.0))
        scores = np.array(energies)
        winner = np.argmax(scores, axis=0)
        # A short interruption or cross-talk must NOT trigger a cut. Require
        # sustained evidence from an isolated microphone before selecting a
        # different camera. The old 1-frame spike selector was unstable.
        sustained_s = float(settings.get("min_speaker_seconds", 1.5))
        if not math.isfinite(sustained_s) or not 1 <= sustained_s <= 10:
            raise ValueError("Speaker-switch hold must be 1–10 seconds.")
        window_frames = round(FPS * sustained_s)
        active = None
        last_change = -window_frames
        pending, pending_start = None, 0
        for i, raw in enumerate(winner):
            idx = int(raw)
            if active is None or scores[active, i] < 0:
                active = idx
                last_change = i
                pending = None
            elif idx != active and scores[idx, i] > max(0.1, scores[active, i] * 1.3 + 0.04):
                if pending != idx:
                    pending, pending_start = idx, i
                # Sustained contender + a meaningful minimum shot duration.
                if i - pending_start + 1 >= window_frames and i - last_change >= window_frames:
                    active = idx
                    last_change = pending_start
                    # Place the actual cut at the start of the confirmed turn,
                    # not several seconds after the new speaker took the floor.
                    camera_ids[pending_start : i + 1] = [linked[active]["role"]] * (
                        i + 1 - pending_start
                    )
                    pending = None
            else:
                pending = None
            if scores[active, i] > 0.05:
                camera_ids[i] = linked[active]["role"]
            elif i and camera_ids[i - 1] in cameras:
                c = cameras[camera_ids[i - 1]]
                if c["start"] <= clocks[i] < c["start"] + c["duration"] / c["rate"]:
                    camera_ids[i] = c["id"]
    sponsorship.preserve(keep, camera_ids, settings.get("sponsor_ranges", []), FPS, main["id"])
    if not keep.any():
        raise ValueError("All audio fell below the silence threshold. Lower it or keep silence.")
    shots = []
    for start, end in _runs(keep):
        pos = int(start)
        for i in range(pos + 1, int(end)):
            if camera_ids[i] != camera_ids[pos]:
                shots.append((pos, i, camera_ids[pos]))
                pos = i
        shots.append((pos, int(end), camera_ids[pos]))
    return shots


def _mix(tracks, duration, target):
    sources = [t for t in tracks if t["role"] != "off"]
    inputs, filters = [], []
    for i, t in enumerate(sources):
        inputs.extend(["-i", t["path"]])
        start = max(0, -t["start"] * t["rate"])
        delay = round(max(0, t["start"]) * AUDIO_RATE)
        filters.append(
            f"[{i}:a:{t['stream']}]atrim=start={start:.7f},asetpts=PTS-STARTPTS,"
            f"atempo={t['rate']:.8f},aresample={AUDIO_RATE},"
            f"aformat=channel_layouts=stereo,adelay={delay}S:all=1[m{i}]"
        )
    pads = "".join(f"[m{i}]" for i in range(len(sources)))
    filters.append(
        f"{pads}amix=inputs={len(sources)}:normalize=0,alimiter=limit=0.95:latency=1,"
        f"apad,atrim=duration={duration:.7f}[out]"
    )
    _run([*inputs, "-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "flac", target])


def _timeline(tracks, shots, mix, title, destination):
    import opentimelineio as otio

    def span(seconds, frames):
        return otio.opentime.TimeRange(
            otio.opentime.RationalTime(seconds * FPS, FPS), otio.opentime.RationalTime(frames, FPS)
        )

    def clip(name, path, start, length):
        ref = otio.schema.ExternalReference(target_url=Path(path).resolve().as_uri())
        return otio.schema.Clip(name=name, media_reference=ref, source_range=span(start, length))

    cams = {t["id"]: t for t in tracks}
    timeline = otio.schema.Timeline(name=title)
    video = otio.schema.Track(name="Camera cuts", kind=otio.schema.Track.Kind.Video)
    audio = otio.schema.Track(name="Mixed dialogue", kind=otio.schema.Track.Kind.Audio)
    has_video = any(t["width"] for t in tracks)
    if has_video:
        timeline.tracks.append(video)
    timeline.tracks.append(audio)
    for start, end, camera in shots:
        t = cams[camera]
        if has_video:
            local = (start / FPS - t["start"]) * t["rate"]
            shot = clip(t["name"], t["path"], local, end - start)
            if t["rate"] != 1:
                shot.effects.append(otio.schema.LinearTimeWarp(time_scalar=t["rate"]))
            video.append(shot)
        audio.append(clip("Dialogue", mix, start / FPS, end - start))
    otio.adapters.write_to_file(timeline, str(destination))


def resolve_recordings(tracks, settings, progress):
    """Resolve media clocks once for either sponsor transcription or the final episode."""
    main = next(t for t in tracks if t["id"] == settings["main"])
    used = {settings["main"], *(t["role"] for t in tracks)}
    if settings.get("rotate_shared") and any(t["role"] == "shared" for t in tracks):
        used.update(t["id"] for t in tracks if t["width"])
    tracks = [t for t in tracks if t["role"] != "off" or t["id"] in used]
    levels = {}
    for i, t in enumerate(tracks):
        if t["audio_count"] and (t["role"] != "off" or t["offset"] is None or t is main):
            progress("Reading microphone levels", 0.04 + 0.2 * i / len(tracks))
            levels[t["id"]] = envelope(Path(t["path"]), t["stream"])
            if len(levels[t["id"]]) == 0:
                raise ValueError(f"{t['name']} contains no readable audio.")
    # The primary camera defines episode boundaries. A known-offset mic can
    # act as the sync reference for a camera with no scratch soundtrack.
    main["offset"] = 0.0
    reference = next(
        (t for t in [main, *tracks] if t["id"] in levels and t["offset"] is not None), None
    )
    for t in tracks:
        t["start"], t["rate"] = t["offset"], 1.0
        if t["start"] is None:
            if reference is None or t["id"] not in levels:
                raise ValueError(
                    f"Enter a start offset for {t['name']}. No shared audio is available."
                )
            try:
                offset, t["rate"] = align(levels[reference["id"]], levels[t["id"]])
            except ValueError as exc:
                raise ValueError(f"{t['name']}: {exc}") from exc
            t["start"] = reference["offset"] + offset
    return tracks, main, levels


def render(tracks, settings, folder: Path, progress):
    tracks, main, levels = resolve_recordings(tracks, settings, progress)
    progress("Planning camera cuts", 0.29)
    shots = settings.get("manual_shots") or decisions(tracks, main, levels, settings)
    by_id = {t["id"]: t for t in tracks}
    if len(shots) > 4000 or any(
        cam not in by_id or end <= start or start < 0 or end / FPS > main["duration"] + 0.05
        for start, end, cam in shots
    ):
        raise ValueError("Timeline contains invalid or out-of-range edits.")
    has_video = bool(main["width"])
    scale = min(1, 1920 / max(1, main["width"], main["height"]))
    w = max(2, int(main["width"] * scale / 2) * 2)
    h = max(2, int(main["height"] * scale / 2) * 2)
    mix = folder / "dialogue.flac"
    _mix(tracks, max(main["duration"], shots[-1][1] / FPS), mix)
    progress("Rendering episode", 0.38)
    frames = sum(end - start for start, end, _ in shots)
    rendered = 0
    with tempfile.TemporaryDirectory(dir=folder) as working:
        tmp = Path(working)
        files = []
        for i, (start, end, cam) in enumerate(shots):
            t = by_id[cam]
            local_start = max(0, (start / FPS - t["start"]) * t["rate"])
            length = (end - start) / FPS
            if has_video:
                video = (
                    f"[0:{t['video_stream']}]setpts=(PTS-STARTPTS)/{t['rate']:.8f},fps={FPS},"
                    f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                    "setsar=1,tpad=stop_mode=clone:stop_duration=0.2,"
                    f"trim=end_frame={end - start}[v]"
                )
                name = f"part{i:06d}.mkv"
                _run(
                    [
                        "-ss",
                        f"{local_start:.8f}",
                        "-i",
                        t["path"],
                        "-ss",
                        f"{start / FPS:.8f}",
                        "-i",
                        mix,
                        "-filter_complex",
                        video,
                        "-map",
                        "[v]",
                        "-map",
                        "1:a:0",
                        "-t",
                        f"{length:.8f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "pcm_s16le",
                        tmp / name,
                    ]
                )
            else:
                name = f"part{i:06d}.mka"
                _run(
                    [
                        "-ss",
                        f"{start / FPS:.8f}",
                        "-i",
                        mix,
                        "-t",
                        f"{length:.8f}",
                        "-map",
                        "0:a",
                        "-c:a",
                        "pcm_s16le",
                        tmp / name,
                    ]
                )
            files.append(f"file '{name}'\nduration {length:.9f}\n")
            rendered += end - start
            progress("Rendering episode", 0.38 + 0.56 * rendered / frames)
        manifest = tmp / "parts.ffconcat"
        manifest.write_text("ffconcat version 1.0\n" + "".join(files), encoding="ascii")
        video_args = ["-map", "0:v", "-c:v", "copy"] if has_video else []
        output = folder / ("episode.mp4" if has_video else "episode.m4a")
        _run(
            [
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                manifest,
                *video_args,
                "-map",
                "0:a",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                output,
            ]
        )
    _timeline(tracks, shots, mix, settings["title"], folder / "episode.otio")
    segments = []
    output_position = 0
    for first, last, camera in shots:
        duration = (last - first) / FPS
        segments.append(
            {
                "id": f"shot-{len(segments):05d}",
                "camera_id": camera,
                "start": round(output_position, 3),
                "end": round(output_position + duration, 3),
                "source_start": round(first / FPS, 3),
            }
        )
        output_position += duration
    # Keep tiny owner-scoped waveform previews for the web timeline.
    # 120 RMS bins per source avoid streaming entire multihour media to the browser.
    waveforms = {}
    for track_id, samples in levels.items():
        if len(samples):
            scale = max(float(np.quantile(samples, 0.99)), 0.001)
            bins = np.array_split(samples, min(120, len(samples)))
            waveforms[track_id] = [
                round(min(1.0, float(np.sqrt(np.mean(part * part))) / scale), 3) for part in bins
            ]
    return {
        "waveforms": waveforms,
        "sponsor_ranges": sponsorship.map_ranges(settings.get("sponsor_ranges", []), shots, FPS),
        "duration": frames / FPS,
        "shots": len(shots),
        "removed": max(0, main["duration"] - frames / FPS),
        "angles": len({cam for _, _, cam in shots}) if has_video else 0,
        "kind": "video" if has_video else "audio",
        "alignment": [{"name": t["name"], "start": t["start"], "rate": t["rate"]} for t in tracks],
        "edit_segments": segments,
    }
