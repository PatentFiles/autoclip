"""Apply authorized hosted production assets with the desktop episode mixer."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from autoclip.pipeline import podcast_production


def finish(body, folder, selection, download):
    if not selection:
        return body
    assets = {}
    level = float(selection.get("gain_db", -24))
    if not math.isfinite(level) or not -45 <= level <= -12:
        raise ValueError("Invalid production music level.")
    flags = [
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,matroska,webm,avi,mp3,wav,flac,ogg,aiff,aac,mpegts,mpeg",
    ]
    for kind in ("intro", "music", "outro"):
        if kind not in selection:
            continue
        item = selection[kind]
        if kind == "music" and item.get("builtin_id"):
            if __package__:
                from ..music import worker_file
            else:
                from music import worker_file

            assets[kind] = worker_file(item["builtin_id"])
            continue
        max_bytes = (256 if kind == "music" else 128) * 1024**2
        expected = item["size_bytes"]
        if (
            isinstance(expected, bool)
            or not isinstance(expected, int)
            or not 0 < expected <= max_bytes
        ):
            raise ValueError("Production media exceeds the upload limit.")
        raw = folder / ("asset-" + kind + ".bin")
        download(item["url"], raw, expected)
        if raw.stat().st_size != expected:
            raise ValueError("A production upload has changed since this job was created.")
        meta = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    *flags,
                    "-show_format",
                    "-show_streams",
                    "-of",
                    "json",
                    str(raw),
                ],
                timeout=60,
            )
        )
        duration = float(meta.get("format", {}).get("duration", 0))
        if not math.isfinite(duration) or not 0 < duration <= (1800 if kind == "music" else 60):
            raise ValueError(
                "Backing tracks support up to 30 minutes. Channel intros and outros "
                "support up to 60 seconds."
            )
        streams = meta.get("streams", [])
        if (
            len(streams) > 12
            or not streams
            or any(
                int(s.get("width", 0)) * int(s.get("height", 0)) > 4096 * 2304
                or int(s.get("channels", 0)) > 16
                for s in streams
            )
        ):
            raise ValueError("Production media exceeds the worker's stream limits.")
        if kind == "music" and not any(s["codec_type"] == "audio" for s in streams):
            raise ValueError("Select a backing track with an audio stream.")
        safe = folder / ("asset-" + kind + ".mkv")
        maps = ["-map", "0:a:0"] if kind == "music" else ["-map", "0:V:0?", "-map", "0:a:0?"]
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                *flags,
                "-i",
                str(raw),
                *maps,
                "-sn",
                "-dn",
                "-c",
                "copy",
                "-map_metadata",
                "-1",
                str(safe),
            ],
            check=True,
            timeout=90,
        )
        assets[kind] = safe
    if not assets:
        return body
    out = folder / ("branded" + Path(body).suffix)
    podcast_production.master(body, out, **assets, gain_db=level)
    return out
