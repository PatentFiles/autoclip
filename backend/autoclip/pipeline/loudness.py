"""Measure clip audio with ffmpeg-normalize, then apply its gain in the existing render."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from ffmpeg_normalize import FFmpegNormalize

from . import ffmpeg

TRUE_PEAK_DBTP = -1.5
LOUDNESS_RANGE = 11.0
SAMPLE_RATE = 48_000
STEREO_FILTER = "aresample=48000,aformat=channel_layouts=stereo"


def measured_filters(
    source: Path,
    target_lufs: float,
    *,
    seek: list[str] | None = None,
    stereo_first_track: bool = False,
    cancelled: Callable[[], bool] | None = None,
) -> list[str]:
    """One filter per output audio track, measured over the same time range and channel layout.

    The caller passes the filter to its video export or mux. This avoids a second
    video encode and avoids an intermediate lossy audio file. For a video-only
    input there is no gain to apply.
    """
    if not ffmpeg.probe(source).has_audio:
        return []
    pre_filter = STEREO_FILTER if stereo_first_track else None
    normalizer = FFmpegNormalize(
        target_level=target_lufs,
        true_peak=TRUE_PEAK_DBTP,
        loudness_range_target=LOUDNESS_RANGE,
        sample_rate=SAMPLE_RATE,
        pre_filter=pre_filter,
        extra_input_options=seek or [],
    )
    # Analysis is read-only. ffmpeg-normalize's stream API accepts a null sink.
    normalizer.add_media_file(str(source.resolve()), os.devnull)
    streams = list(normalizer.media_files[0].streams["audio"].values())
    filters = []
    for stream in streams[:1] if stereo_first_track else streams:
        with closing(stream.parse_loudnorm_stats()) as progress:
            for _ in progress:
                if cancelled and cancelled():
                    raise ffmpeg.Cancelled("Loudness measurement cancelled.")
        # EBU integrated loudness cannot meter silence or a sub-400 ms segment.
        # The library represents the gate's -inf as -99. Leave those samples alone.
        stats = stream.get_stats()["ebu_pass1"]
        if stats is None:
            raise ValueError(f"No loudness measurements returned for {source.name}")
        gain = "anull" if stats["input_i"] <= -99 else stream.get_second_pass_opts_ebu()
        filters.append(f"{pre_filter},{gain}" if pre_filter else gain)
    return filters


def filter_args(filters: list[str]) -> list[str]:
    """ffmpeg stream specifiers are relative to the mapped output audio tracks."""
    return [arg for i, chain in enumerate(filters) for arg in (f"-filter:a:{i}", chain)]


def normalize_copy(
    source: Path,
    destination: Path,
    target_lufs: float,
    *,
    base_master: Path | None = None,
) -> None:
    """Write a normalized batch copy; source files and video packets stay untouched.

    An older intro export consists of a leading intro followed by the complete
    base master. Use its recorded parent to identify those two audio regions.
    """
    if base_master is not None:
        total = ffmpeg.probe(source).duration_s
        body = ffmpeg.probe(base_master).duration_s
        split = total - body
        if 0 < split < total and ffmpeg.probe(source).has_audio:
            position = f"{split:.6f}"
            first = measured_filters(
                source, target_lufs, seek=["-t", position], stereo_first_track=True
            )[0]
            last = measured_filters(
                source, target_lufs, seek=["-ss", position], stereo_first_track=True
            )[0]
            graph = (
                f"[0:a:0]asplit=2[head][tail];"
                f"[head]atrim=end={position},asetpts=PTS-STARTPTS,{first},aresample=48000[h];"
                f"[tail]atrim=start={position},asetpts=PTS-STARTPTS,{last},aresample=48000[t];"
                "[h][t]concat=n=2:v=0:a=1[matched]"
            )
            ffmpeg.run(
                [
                    "-i",
                    str(source),
                    "-filter_complex",
                    graph,
                    "-map",
                    "0:v",
                    "-map",
                    "[matched]",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    str(SAMPLE_RATE),
                    "-movflags",
                    "+faststart",
                    str(destination),
                ]
            )
            return
    filters = measured_filters(source, target_lufs)
    if not filters:
        shutil.copyfile(source, destination)
        return
    ffmpeg.run(
        [
            "-i",
            str(source),
            "-map",
            "0",
            "-c",
            "copy",
            *filter_args(filters),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(SAMPLE_RATE),
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )
