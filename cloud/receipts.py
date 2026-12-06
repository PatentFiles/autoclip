"""Validate media-worker receipts before credit settlement and persistent export.

A RunPod job reports measurements and editing decisions. Treat the returned
payload as untrusted until it matches the frozen, owner-validated job manifest.
This also protects the Postgres timeline JSON size limit from oversized results.
"""

from __future__ import annotations

import json
import math
from uuid import UUID


class InvalidMediaReceipt(ValueError):
    """A worker result does not satisfy the published processing contract."""


def finite(value: object, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise InvalidMediaReceipt(f"Invalid {label} in worker receipt.")
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise InvalidMediaReceipt(f"Invalid {label} in worker receipt.") from exc
    if not (math.isfinite(number) and minimum <= number <= maximum):
        raise InvalidMediaReceipt(f"Invalid {label} in worker receipt.")
    return number


def validated_studio_receipt(result: dict, manifest: dict, seconds: int) -> dict:
    """Accept only measured metadata from the signed studio worker.

    The source IDs and source duration come from our own frozen trusted job
    manifest, not from the response payload.
    """
    if not isinstance(result, dict) or not isinstance(manifest, dict):
        raise InvalidMediaReceipt("Unexpected studio receipt format.")
    recordings = manifest.get("recordings")
    if not isinstance(recordings, list) or not 1 <= len(recordings) <= 64:
        raise InvalidMediaReceipt("Unexpected studio recordings.")
    allowed_ids = {str(r.get("id")) for r in recordings if isinstance(r, dict)}
    if len(allowed_ids) != len(recordings):
        raise InvalidMediaReceipt("Duplicate or invalid source in studio receipt.")
    for track_id in allowed_ids:
        try:
            UUID(track_id)
        except ValueError as exc:
            raise InvalidMediaReceipt("Unexpected recording identity.") from exc

    source_seconds = finite(result.get("source_seconds"), "source time", 0.001, seconds + 0.1)
    duration = finite(result.get("duration"), "final duration", 0.001, source_seconds + 0.1)
    kind = result.get("kind")
    if kind not in ("audio", "video"):
        raise InvalidMediaReceipt("Unexpected studio media kind.")
    shots = result.get("shots")
    if isinstance(shots, bool) or not isinstance(shots, int) or not 0 <= shots <= 4000:
        raise InvalidMediaReceipt("Unexpected studio shot count.")
    status = result.get("captions_status", "off")
    if status not in (
        "off",
        "generated",
        "speech_model_unconfigured",
        "transcription_failed",
        "no_speech_detected",
    ):
        raise InvalidMediaReceipt("Unexpected subtitle status.")

    segments = result.get("edit_segments", [])
    if not isinstance(segments, list) or len(segments) > 3000:
        raise InvalidMediaReceipt("Studio timeline is too large.")
    clean_segments = []
    for item in segments:
        if not isinstance(item, dict):
            raise InvalidMediaReceipt("Unexpected studio segment.")
        camera = str(item.get("camera_id", ""))
        if camera not in allowed_ids:
            raise InvalidMediaReceipt("Studio shot uses an unknown source.")
        start = finite(item.get("start"), "shot start", 0, duration + 0.1)
        end = finite(item.get("end"), "shot end", start + 0.0001, duration + 0.1)
        original = finite(item.get("source_start"), "shot source time", 0, source_seconds + 0.1)
        if original + end - start > source_seconds + 0.1:
            raise InvalidMediaReceipt("Studio shot exceeds the source.")
        identifier = item.get("id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 80:
            raise InvalidMediaReceipt("Invalid shot identifier.")
        clean_segments.append(
            {
                "id": identifier,
                "camera_id": camera,
                "start": start,
                "end": end,
                "source_start": original,
            }
        )

    waveforms = result.get("waveforms", {})
    if not isinstance(waveforms, dict) or len(waveforms) > 64:
        raise InvalidMediaReceipt("Unexpected waveform metadata.")
    clean_waveforms = {}
    for track_id, values in waveforms.items():
        if track_id not in allowed_ids or not isinstance(values, list) or len(values) > 200:
            raise InvalidMediaReceipt("Unexpected waveform source or size.")
        clean_waveforms[track_id] = [finite(v, "waveform sample", 0, 1) for v in values]

    captions = result.get("captions", [])
    if not isinstance(captions, list) or len(captions) > 10000:
        raise InvalidMediaReceipt("Unexpected caption count.")
    clean_captions = []
    for caption in captions:
        if not isinstance(caption, dict):
            raise InvalidMediaReceipt("Unexpected subtitle cue.")
        start = finite(caption.get("start"), "subtitle start", 0, duration + 0.1)
        end = finite(caption.get("end"), "subtitle end", start + 0.0001, duration + 0.1)
        cid, words = caption.get("id"), caption.get("text")
        if not isinstance(cid, str) or not 1 <= len(cid) <= 80:
            raise InvalidMediaReceipt("Invalid subtitle identifier.")
        if not isinstance(words, str) or not 1 <= len(words.strip()) <= 350:
            raise InvalidMediaReceipt("Invalid subtitle text.")
        clean_captions.append({"id": cid, "start": start, "end": end, "text": words})

    clean = {
        "source_seconds": source_seconds,
        "duration": duration,
        "kind": kind,
        "shots": shots,
        "captions_status": status,
        "edit_segments": clean_segments,
        "waveforms": clean_waveforms,
        "captions": clean_captions,
    }
    if len(json.dumps(clean, ensure_ascii=False).encode("utf-8")) > 900_000:
        raise InvalidMediaReceipt("Studio timeline metadata exceeds the database limit.")
    return clean


class InvalidClipReceipt(ValueError):
    """A clipping worker reported an unowned or inconsistent output."""


def validated_clip_receipt(job: dict, result: dict) -> dict:
    """Verify that every reported highlight is real-addressable and account-owned.

    The returned paths are deterministic: the first video uses the job ID;
    extras use a numbered suffix. A worker may deliver fewer good moments
    than quoted, but may never report more and charge for nonexistent videos.
    """
    request = job.get("payload") or {}
    count = request.get("max_clips", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 20:
        raise InvalidClipReceipt("Invalid requested clip count.")
    output = result.get("clips")
    if output is None and count == 1:
        # A pre-upgrade single-clip job can still reconcile its verified file.
        # Never synthesize fake clip data for an old worker response.
        return {}
    if not isinstance(output, list):
        raise InvalidClipReceipt("The worker did not return highlight metadata.")
    delivered = result.get("clip_count")
    if (
        isinstance(delivered, bool)
        or not isinstance(delivered, int)
        or delivered != len(output)
        or not 1 <= delivered <= count
    ):
        raise InvalidClipReceipt("Incorrect delivered highlight count.")

    source_seconds = finite(
        result.get("source_seconds"),
        "clip source duration",
        0.001,
        float(request.get("seconds", 0)) + 0.1,
    )
    user_id, job_id = str(job["user_id"]), str(job["id"])
    clips = []
    for index, item in enumerate(output, start=1):
        if not isinstance(item, dict):
            raise InvalidClipReceipt("Invalid highlight metadata.")
        expected = (
            f"{user_id}/outputs/{job_id}.mp4"
            if index == 1
            else f"{user_id}/outputs/{job_id}-{index}.mp4"
        )
        if item.get("path") != expected:
            raise InvalidClipReceipt("Highlight path belongs to a different output slot.")
        name = item.get("title")
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 240
            or any(ord(c) < 32 and c not in "\t" for c in name)
        ):
            raise InvalidClipReceipt("Invalid highlight title.")
        start = finite(item.get("start_seconds"), "highlight start", 0, source_seconds)
        end = finite(item.get("end_seconds"), "highlight end", start + 0.001, source_seconds + 0.1)
        clips.append(
            {
                "path": expected,
                "title": name.strip(),
                "start_seconds": start,
                "end_seconds": end,
            }
        )
    return {"clip_count": delivered, "clips": clips}
