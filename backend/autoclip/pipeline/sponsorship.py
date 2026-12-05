"""Carry reviewed sponsor boundaries from the primary recording into shorts."""

from __future__ import annotations

import json
import math
import re

from .. import paths

_OPEN = re.compile(
    r"\b(?:sponsor(?:ed by| of (?:this|the) (?:episode|show)| for (?:today|this))"
    r"|(?:our|today.s|this (?:episode|video).s) sponsor\b"
    r"|brought to you by|(?:word|message) from (?:our|the) sponsor"
    r"|paid (?:promotion|partnership)|this (?:episode|video) is supported by"
    r"|for sponsoring (?:us|this|today)|(?:using|use) (?:promo|discount) code)\b",
    re.I,
)
_BACK = re.compile(
    r"\b(?:back to (?:the|our|today.s) (?:show|episode|conversation|interview|video)"
    r"|back to (?:our guest|the podcast)|let.s get back (?:to|into) it)\b",
    re.I,
)


def suggest(segments, duration):
    """Propose boundaries for human review. An unknown ending is deliberately blank."""
    results = []
    open_read = None
    previous = None
    for segment in segments:
        text = str(segment.text).strip()
        start = max(0.0, min(float(segment.start), duration))
        # Whisper may split "is sponsored" and "by ...". Consider a short preceding
        # segment only when a discovered cue crosses the join.
        phrase, cue_time = text, start
        if previous is not None and start - previous.end <= 2:
            prefix = str(previous.text).strip()
            both = prefix + " " + text
            cross = _OPEN.search(both)
            if cross and cross.start() < len(prefix) < cross.end():
                phrase, cue_time = both, max(0.0, float(previous.start))
        if open_read is not None and _BACK.search(text) and start > open_read["start"]:
            open_read["end"] = round(start, 3)
            open_read = None
        if _OPEN.search(phrase) and (open_read is None or cue_time - open_read["start"] > 45):
            # Repeated mentions inside the same read are common. A later cue with no
            # closing announcement still deserves its own review, not an invented boundary.
            open_read = {"start": round(cue_time, 3), "end": None, "cue": phrase[:400]}
            results.append(open_read)
        previous = segment
    return results


def frames_for(ranges, fps, frame_count):
    for item in ranges:
        start = max(0, math.floor(item["start"] * fps + 1e-8))
        end = min(frame_count, math.ceil(item["end"] * fps - 1e-8))
        if end > start:
            yield item["label"], start, end


def preserve(keep, cameras, ranges, fps, primary):
    # Silence and automatic cuts may both fall inside a sponsor read or product shot.
    for _, start, end in frames_for(ranges, fps, len(keep)):
        keep[start:end] = True
        cameras[start:end] = [primary] * (end - start)


def map_ranges(ranges, shots, fps):
    """Map the original-clock range into the exported, silence-cut episode clock."""
    if not ranges:
        return []
    spans = []
    clock = 0
    for start, end, _camera in shots:
        spans.append((start, end, clock))
        clock += end - start
    mapped = []
    for label, start, end in frames_for(ranges, fps, shots[-1][1]):
        pieces = [
            (base + max(start, left) - left, base + min(end, right) - left)
            for left, right, base in spans
            if start < right and end > left
        ]
        if sum(b - a for a, b in pieces) != end - start:
            raise ValueError("The episode edit would cut a protected sponsor read.")
        mapped.append({"label": label, "start": pieces[0][0] / fps, "end": pieces[-1][1] / fps})
    return mapped


def write_ranges(source_id, ranges, offset=0.0):
    if not ranges:
        return
    dest = paths.source_media_dir(source_id) / "sponsor-ranges.json"
    shifted = [{**r, "start": r["start"] + offset, "end": r["end"] + offset} for r in ranges]
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(shifted), encoding="utf-8")
    tmp.replace(dest)


def read_ranges(source_id):
    file = paths.source_media_dir(source_id) / "sponsor-ranges.json"
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def expanded(start, end, ranges):
    """Expand only intersected reads. Touching a boundary does not include the ad."""
    for r in sorted(ranges, key=lambda item: item["start"]):
        if start < r["end"] - 1e-7 and r["start"] < end - 1e-7:
            start, end = min(start, r["start"]), max(end, r["end"])
    return start, end


def protect_clips(clips, ranges, transcript, maximum):
    if not ranges:
        return clips
    kept = []
    seen = set()
    for clip in clips:
        bounds = expanded(clip.start_s, clip.end_s, ranges)
        if bounds != (clip.start_s, clip.end_s):
            if bounds[1] - bounds[0] > maximum + 1e-6:
                continue
            clip.start_s, clip.end_s = bounds
            first, last = transcript.indices_in_range(*bounds)
            clip.start_word, clip.end_word = first, last - 1
        key = tuple(round(x, 6) for x in bounds)
        if key in seen:
            continue
        seen.add(key)
        clip.rank = len(kept) + 1
        kept.append(clip)
    return kept


def framed_read(source, clip, ranges):
    """Keep edge-placed product names and legal copy visible in portrait excerpts."""
    if not source.has_video or not any(
        clip.start_s < r["end"] and r["start"] < clip.end_s for r in ranges
    ):
        return None
    from .reframe.croppath import CropKeyframe, CropPath, CropSegment, Strategy

    width, height = source.width, source.height
    if not width or not height:
        from pathlib import Path

        from .ffmpeg import probe

        meta = probe(Path(source.path))
        width, height = meta.width, meta.height
    return CropPath(
        width,
        height,
        [
            CropSegment(
                0,
                clip.duration_s,
                width,
                height,
                [CropKeyframe(0, 0, 0)],
                strategy=Strategy.WIDE,
                fit=True,
            )
        ],
    )


def transcript_cues(transcript, duration):
    """Resolve disclosures within an ASR segment using the original word timestamps."""
    from bisect import bisect_right

    words = transcript.words
    if not words:
        return suggest(transcript.segments, duration)
    offsets = []
    position = 0
    parts = []
    for word in words:
        token = word.text.strip()
        offsets.append(position)
        parts.append(token)
        position += len(token) + 1
    text = " ".join(parts)
    events = sorted(
        [(m.start(), True) for m in _OPEN.finditer(text)]
        + [(m.start(), False) for m in _BACK.finditer(text)]
    )
    results, current = [], None
    for pos, opening in events:
        index = max(0, bisect_right(offsets, pos) - 1)
        first = index
        while first:
            previous, word = words[first - 1], words[first]
            if previous.ends_sentence or word.start - previous.end > 0.8:
                break
            if not opening and previous.text.strip(".,!? ").lower() not in {
                "now",
                "and",
                "so",
                "okay",
                "alright",
            }:
                break
            if words[index].start - previous.start > 4 or index - first >= 12:
                break
            first -= 1
        when = round(max(0.0, min(words[first].start, duration)), 3)
        if not opening:
            if current is not None and when > current["start"]:
                current["end"] = when
                current = None
        elif current is None or when - current["start"] > 45:
            last = index
            while last + 1 < len(words) and last - first < 36 and not words[last].ends_sentence:
                last += 1
            current = {"start": when, "end": None, "cue": " ".join(parts[first : last + 1])[:400]}
            results.append(current)
    return results
