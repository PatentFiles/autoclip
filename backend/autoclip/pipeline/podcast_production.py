"""Apply music after dialogue editing and attach channel idents at output boundaries."""

from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path

from . import podcast
from .acceleration import video_encoder


def master(body: Path, output: Path, *, intro=None, outro=None, music=None, gain_db=-24):
    """Render body and bookends on one frame/sample clock. Music only covers the body."""
    info = podcast.media(body)
    video = bool(info["width"])
    fps = podcast.FPS
    width, height = (max(2, int(info[k]) // 2 * 2) for k in ("width", "height"))
    items = [
        (name, Path(asset))
        for name, asset in (("intro", intro), ("body", body), ("outro", outro))
        if asset
    ]
    lengths = {}
    args, filters, mapping = [], [], {}
    next_input = 0
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="mix-") as work:
        for seq, (name, path) in enumerate(items):
            meta = info if name == "body" else podcast.media(path)
            frames = max(1, round(meta["duration"] * fps))
            length = frames / fps
            lengths[name] = length
            idx = next_input
            next_input += 1
            args += ["-i", path]
            if video:
                vi = idx
                stream = meta["video_stream"]
                if stream is None:
                    # Audio-only jingles hold the first/last episode frame.
                    still = Path(work) / (name + ".png")
                    position = max(0, info["duration"] - 0.18) if name == "outro" else 0
                    podcast._run(["-ss", position, "-i", body, "-frames:v", 1, "-update", 1, still])
                    args += ["-loop", 1, "-framerate", fps, "-i", still]
                    vi, stream = next_input, 0
                    next_input += 1
                filters.append(
                    f"[{vi}:{stream}]fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
                    f"tpad=stop_mode=clone:stop_duration={length:.7f},trim=end_frame={frames},setpts=PTS-STARTPTS[v{seq}]"
                )
            audio = (
                f"[{idx}:a:0]aresample=48000,aformat=channel_layouts=stereo"
                if meta["audio_count"]
                else "anullsrc=r=48000:cl=stereo"
            )
            filters.append(
                f"{audio},apad,atrim=end_sample={round(length * 48000)},"
                f"asetpts=PTS-STARTPTS[a{seq}]"
            )
            mapping[name] = seq
        body_idx = mapping["body"]
        if music:
            length = lengths["body"]
            if not math.isfinite(gain_db) or not -45 <= gain_db <= -12:
                raise ValueError("Choose a music level between -45 and -12 dB.")
            args += ["-stream_loop", -1, "-i", music]
            fade = min(0.35, length / 4)
            filters += [
                f"[a{body_idx}]asplit=2[dialogue][sidechain]",
                f"[{next_input}:a:0]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={length:.7f},"
                f"asetpts=PTS-STARTPTS,volume={gain_db:.2f}dB,afade=t=in:d={fade:.5f},"
                f"afade=t=out:st={length - fade:.7f}:d={fade:.5f}[bed]",
                "[bed][sidechain]sidechaincompress=threshold=0.025:ratio=8:attack=15:release=360:makeup=1[ducked]",
                "[dialogue][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1[bodymix]",
            ]
        pads = "".join(
            (f"[v{i}]" if video else "") + ("[bodymix]" if music and i == body_idx else f"[a{i}]")
            for i in range(len(items))
        )
        filters.append(
            f"{pads}concat=n={len(items)}:v={int(video)}:a=1" + ("[v]" if video else "") + "[audio]"
        )
        target = Path(work) / output.name
        video_args = ["-map", "[v]", *video_encoder(crf=18, preset="veryfast")] if video else []
        podcast._run(
            [
                *args,
                "-filter_complex_threads",
                2,
                "-filter_complex",
                ";".join(filters),
                *video_args,
                "-map",
                "[audio]",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                target,
            ]
        )
        os.replace(target, output)
    return {
        "duration": sum(lengths.values()),
        "intro_duration": lengths.get("intro", 0),
        "outro_duration": lengths.get("outro", 0),
    }


def finish_timeline(folder, output, result):
    """Keep the editable camera cuts, with the exact delivered mix as a linked audio track."""
    import opentimelineio as otio

    path = folder / "episode.otio"
    original = otio.adapters.read_from_file(str(path))
    fps = podcast.FPS

    def clip(name, file, seconds):
        rt = otio.opentime.RationalTime
        return otio.schema.Clip(
            name=name,
            media_reference=otio.schema.ExternalReference(target_url=file.resolve().as_uri()),
            source_range=otio.opentime.TimeRange(rt(0, fps), rt(round(seconds * fps), fps)),
        )

    for track in list(original.tracks):
        if track.kind == otio.schema.Track.Kind.Audio:
            original.tracks.remove(track)
            continue
        for name in ("intro", "outro"):
            if result.get(name + "_duration"):
                # Reference the rendered master for bookends so an audio-only ident
                # retains the actual held frame when opened in a third-party editor.
                item = clip(name.title(), output, result[name + "_duration"])
                if name == "intro":
                    track.insert(0, item)
                else:
                    item.source_range = otio.opentime.TimeRange(
                        otio.opentime.RationalTime(
                            round((result["duration"] - result["outro_duration"]) * fps), fps
                        ),
                        item.source_range.duration,
                    )
                    track.append(item)
    mix = otio.schema.Track(name="Finished episode mix", kind=otio.schema.Track.Kind.Audio)
    mix.append(clip("Dialogue, music and channel idents", output, result["duration"]))
    original.tracks.append(mix)
    otio.adapters.write_to_file(original, str(folder / "master.otio"))
