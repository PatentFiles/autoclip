"""Multitrack podcast execution inside an isolated RunPod worker.

All recording paths arrive as short-lived signed URLs for owner-checked objects,
never arbitrary remote URLs. The existing local podcast pipeline owns syncing,
silence detection, camera cuts, mixing and OpenTimelineIO exports.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

MAX_TRACKS = 64
MAX_AGGREGATE_BYTES = 24 * (1 << 30)
MAX_SOURCE_SECONDS = 7200


def manual_segments(document, recordings, limit):
    """Compile Pro edit decisions to original-source-clock intervals.

    The UI saves original source starts per clip. Moving actions changes output
    order; resizing changes length. Reject gaps and overlapping edit positions
    rather than rendering a misleading or ambiguous final video.
    """
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("Unsupported timeline document.")
    rows = document.get("tracks")
    if not isinstance(rows, list) or len(rows) > MAX_TRACKS + 8:
        raise ValueError("Timeline has too many tracks.")
    cameras = {r["id"] for r in recordings if r["width"] > 0}
    audio_only = not cameras
    if audio_only:
        cameras = {r["id"] for r in recordings}
    candidates = []
    for row in rows:
        if row.get("kind") != "video" and not (audio_only and row.get("kind") == "audio"):
            continue
        if row.get("id") not in cameras:
            raise ValueError("Timeline references an unknown camera.")
        actions = row.get("actions", [])
        if not isinstance(actions, list) or len(actions) > 2000:
            raise ValueError("Too many edit actions.")
        for item in actions:
            try:
                start = float(item["start"])
                end = float(item["end"])
                original = float(item["source_start"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("Incomplete timeline action.") from exc
            if not all(math.isfinite(v) for v in (start, end, original)):
                raise ValueError("Invalid timeline offset.")
            if not (
                0 <= start < end <= MAX_SOURCE_SECONDS
                and end - start >= 0.1
                and original >= 0
                and original + (end - start) <= limit + 0.05
            ):
                raise ValueError("Timeline segment outside the source.")
            candidates.append((start, end, original, row["id"]))
    if len(candidates) > 4000 or not candidates:
        raise ValueError("Create at least one valid timeline segment.")
    candidates.sort(key=lambda row: row[0])
    previous = 0
    output = []
    for start, end, source, camera in candidates:
        if abs(start - previous) > 0.12:
            raise ValueError(
                "The timeline contains gaps or overlapping segments. Close them before rendering."
            )
        # Source ranges always align to the 30 fps edit clock.
        first = round(source * 30)
        last = first + round((end - start) * 30)
        if last <= first:
            raise ValueError("Timeline segment is too short.")
        output.append((first, last, camera))
        previous = end
    return output


def transcribe_edited_media(path: Path):
    """Optional accurate caption timestamps on the FINAL edited clock.

    No invented captions: if a model isn't explicitly configured, return no
    transcript and a status for the editor to show. Large models require GPU
    budgeting and may add latency/charge. Faster-whisper is already a core dep.
    """
    model_name = os.getenv("PODCAST_WHISPER_MODEL", "").strip()
    if not model_name:
        return [], "speech_model_unconfigured"
    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            model_name,
            device=os.getenv("PODCAST_WHISPER_DEVICE", "cpu"),
            compute_type=os.getenv("PODCAST_WHISPER_COMPUTE", "int8"),
            cpu_threads=4,
        )
        segments, _ = model.transcribe(
            str(path), beam_size=5, vad_filter=True, word_timestamps=True
        )
        captions = []
        for segment in segments:
            words = segment.words or []
            if words:
                batch = []
                for word in words:
                    if word.start is None or word.end is None:
                        continue
                    batch.append(word)
                    if (
                        len(batch) >= 8
                        or word.end - batch[0].start >= 3.5
                        or word.word.rstrip().endswith((".", "?", "!"))
                    ):
                        start = float(batch[0].start)
                        end = float(batch[-1].end)
                        line = "".join(item.word for item in batch).strip()
                        if 0 <= start < end and line:
                            captions.append(
                                {
                                    "id": f"auto-{len(captions):06d}",
                                    "start": round(start, 3),
                                    "end": round(end, 3),
                                    "text": line,
                                }
                            )
                        batch = []
                if batch:
                    text = "".join(item.word for item in batch).strip()
                    if text and batch[-1].end > batch[0].start:
                        captions.append(
                            {
                                "id": f"auto-{len(captions):06d}",
                                "start": round(float(batch[0].start), 3),
                                "end": round(float(batch[-1].end), 3),
                                "text": text,
                            }
                        )
            elif segment.text.strip() and segment.end > segment.start:
                captions.append(
                    {
                        "id": f"auto-{len(captions):06d}",
                        "start": round(float(segment.start), 3),
                        "end": round(float(segment.end), 3),
                        "text": segment.text.strip(),
                    }
                )
            if len(captions) > 10000:
                break
        return captions, "generated" if captions else "no_speech_detected"
    except Exception:
        # Model errors must not destroy a successfully rendered podcast.
        return [], "transcription_failed"


def render_session(job, folder, target, output_path, download, storage_url, upload_result):
    from autoclip.pipeline import podcast

    owner = str(UUID(output_path.split("/")[0]))
    manifest = job.get("studio_recordings")
    settings = job.get("studio_settings")
    if (
        not isinstance(manifest, list)
        or not 1 <= len(manifest) <= MAX_TRACKS
        or not isinstance(settings, dict)
    ):
        raise ValueError("Invalid multitrack session.")
    total_bytes = 0
    tracks = []
    ids = set()
    for index, r in enumerate(manifest):
        if not isinstance(r, dict):
            raise ValueError("Invalid recording manifest.")
        identifier = str(UUID(r["id"]))
        if identifier in ids:
            raise ValueError("Duplicate recording IDs.")
        ids.add(identifier)
        remote = storage_url(r["source_url"], "GET")
        path = urlsplit(remote).path
        prefix = "/storage/v1/object/sign/autoclip-media/" + owner + "/uploads/"
        if not path.startswith(prefix):
            raise ValueError("Recording was not signed for this account.")
        part = path[len(prefix) :]
        if not re.fullmatch(
            r"[a-f0-9-]{36}\.(?:mp4|mov|m4v|mkv|webm|wav|mp3|m4a|aac|flac|aiff)", part
        ):
            raise ValueError("Invalid recording storage path.")
        size = int(r.get("size_bytes", 0))
        total_bytes += size
        if not 0 < size <= 1 << 30 or total_bytes > MAX_AGGREGATE_BYTES:
            raise ValueError("Recording set exceeds worker staging storage limits.")
        local = folder / f"recording-{index:03d}{Path(part).suffix.lower()}"
        download(remote, local, max_bytes=size)
        if local.stat().st_size != size:
            raise ValueError("Recording changed since registration.")
        info = podcast.media(local)
        if info["duration"] > MAX_SOURCE_SECONDS + 0.1:
            raise ValueError("A recording exceeds the two-hour limit.")
        if abs(info["duration"] - float(r["duration_seconds"])) > 2:
            raise ValueError("Recording duration changed since registration.")
        raw_role = r["role"]
        if raw_role not in ("off", "shared", "linked", "voice"):
            raise ValueError("Invalid recording mix assignment.")
        role = str(UUID(r["linked_camera_id"])) if raw_role == "linked" else raw_role
        if role != "off" and not info["audio_count"]:
            raise ValueError("A silent camera cannot serve as a microphone.")
        stream = int(r.get("stream", 0))
        if stream < 0 or (role != "off" and stream >= info["audio_count"]):
            raise ValueError("Invalid audio stream.")
        offset = r.get("offset")
        if offset is not None:
            offset = float(offset)
            if not math.isfinite(offset) or abs(offset) > MAX_SOURCE_SECONDS:
                raise ValueError("Invalid track offset.")
        tracks.append(
            {
                **info,
                "id": identifier,
                "name": str(r["name"])[:140],
                "path": str(local),
                "role": role,
                "stream": stream,
                "offset": offset,
            }
        )
    camera_ids = {t["id"] for t in tracks if t["width"]}
    # Voice tracks participate in the audio mix without commanding a camera.
    # This is essential for audio-only podcasts with multiple independent mics.
    if any(
        t["role"] not in ("off", "shared", "voice") and t["role"] not in camera_ids for t in tracks
    ):
        raise ValueError("A microphone points to a missing camera.")
    active = [t for t in tracks if t["role"] != "off"]
    if not active or (any(t["role"] == "shared" for t in active) and len(active) > 1):
        raise ValueError("Choose one shared mix or individual microphones.")
    main_id = str(UUID(settings["main"]))
    if main_id not in ids:
        raise ValueError("Primary recording not found.")
    primary = next(t for t in tracks if t["id"] == main_id)
    if camera_ids and main_id not in camera_ids:
        raise ValueError("Select a video recording as primary.")
    if not 0 < primary["duration"] <= job["max_source_seconds"] + 0.05:
        raise ValueError("Episode exceeds the billed source duration.")
    settings = dict(settings)
    settings["main"] = main_id
    settings["sponsor_ranges"] = []
    if job.get("studio_timeline"):
        settings["manual_shots"] = manual_segments(
            job["studio_timeline"], tracks, primary["duration"]
        )
    rendered = podcast.render(tracks, settings, folder, lambda *_: None)
    episode = folder / ("episode.mp4" if rendered["kind"] == "video" else "episode.m4a")
    if not episode.exists():
        raise ValueError("Podcast engine did not produce a finished episode.")
    captions, status = (
        transcribe_edited_media(episode) if settings.get("captions_enabled") else ([], "off")
    )
    output = folder / "finished.mp4"
    if episode.suffix == ".m4a":
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(episode),
                "-map",
                "0:a:0",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output),
            ],
            check=True,
            timeout=180,
        )
    else:
        episode.replace(output)
    if job.get("production"):
        if __package__:
            from .production import finish
        else:
            from production import finish

        output = finish(output, folder, job["production"], download)
    receipt = upload_result(target, output, output_path)
    receipt.update(
        {
            "source_seconds": round(primary["duration"], 3),
            "kind": rendered["kind"],
            "shots": rendered["shots"],
            "angles": rendered["angles"],
            "removed": rendered["removed"],
            "duration": rendered["duration"],
            "alignment": rendered["alignment"],
            "waveforms": rendered.get("waveforms", {}),
            "edit_segments": rendered.get("edit_segments", [])[:3000],
            "captions": captions,
            "captions_status": status,
        }
    )
    return receipt
