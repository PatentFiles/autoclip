"""Reviewed podcast sponsor markers and optional on-device cue discovery."""

from __future__ import annotations

import mimetypes
import tempfile
from pathlib import Path
from threading import Lock, Thread

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import load
from ..pipeline import podcast, sponsorship
from . import podcasts

router = APIRouter(prefix="/{episode_id}/sponsors/{track_id}")
_scan_lock = Lock()
_active = set()


class Marker(BaseModel):
    label: str = Field(default="Sponsor", min_length=1, max_length=120)
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)


class MixTrack(BaseModel):
    id: str
    role: str
    offset: float | None = Field(default=None, ge=-86400, le=86400, allow_inf_nan=False)
    stream: int = Field(default=0, ge=0)


class ScanMix(BaseModel):
    tracks: list[MixTrack] = Field(default_factory=list, max_length=64)


class Protection(BaseModel):
    ranges: list[Marker] = Field(max_length=200)
    revision: int = Field(ge=0)
    dismissed: list[float] = Field(default_factory=list, max_length=1000)


def _track(profile_id, episode_id, track_id):
    folder = podcasts._folder(profile_id, episode_id)
    state = podcasts._state(folder)
    track = next((t for t in state["tracks"] if t["id"] == track_id), None)
    if track is None:
        raise HTTPException(404, "Recording not found.")
    return folder, state, track


def _info(state, tid):
    return state.get("sponsor_protection", {}).get(tid, {"ranges": [], "revision": 0})


def _response(state, track, folder):
    info = _info(state, track["id"])
    scan = dict(info.get("scan", {"status": "idle", "suggestions": []}))
    if scan["status"] == "scanning" and (str(folder), track["id"]) not in _active:
        scan.update(status="failed", error="Scan interrupted. You can scan again.")
    return {**info, "scan": scan}


def _set(state, tid, info):
    state.setdefault("sponsor_protection", {})[tid] = info


def for_render(state, tid, folder):
    info = _info(state, tid)
    ranges = info["ranges"]
    if not ranges and any(
        k != tid and v.get("ranges") for k, v in state.get("sponsor_protection", {}).items()
    ):
        raise HTTPException(
            422,
            (
                "Protected reads belong to another primary recording. Use that "
                "recording, remove its markers, or mark the correct times on the "
                "selected recording."
            ),
        )
    if (str(folder), tid) in _active:
        raise HTTPException(409, "Wait for the sponsor scan to finish and review the suggestions.")
    for cue in info.get("scan", {}).get("suggestions", []):
        # A spoken disclosure can precede the commercial by a few words. A reviewer's explicit
        # dismissal is available if the intended range excludes the cue itself.
        if cue["start"] not in info.get("dismissed", []) and not any(
            r["start"] <= cue["start"] < r["end"] for r in ranges
        ):
            raise HTTPException(
                422, "Review each suggested sponsor read before rendering the episode."
            )
    return ranges


@router.get("")
def protection(profile_id: str, episode_id: str, track_id: str):
    with podcasts._guard:
        folder, state, track = _track(profile_id, episode_id, track_id)
        return _response(state, track, folder)


@router.put("")
def save(profile_id: str, episode_id: str, track_id: str, body: Protection):
    with podcasts._guard:
        folder, state, track = _track(profile_id, episode_id, track_id)
        podcasts._editable(state)
        info = _info(state, track_id)
        if body.revision != info["revision"]:
            raise HTTPException(409, "Sponsor ranges changed. Reload the episode and try again.")
        ranges = sorted([m.model_dump() for m in body.ranges], key=lambda m: m["start"])
        previous_end = 0
        for m in ranges:
            m["label"] = m["label"].strip()
            if (
                not m["label"]
                or m["end"] <= m["start"]
                or m["end"] > track["duration"] + 1e-6
                or m["start"] < previous_end
            ):
                raise HTTPException(
                    422,
                    (
                        "Use nonoverlapping reads within the primary recording, with the end "
                        "after the "
                        "start."
                    ),
                )
            previous_end = m["end"]
        suggested = {r["start"] for r in info.get("scan", {}).get("suggestions", [])}
        if any(x not in suggested for x in body.dismissed):
            raise HTTPException(422, "Review the current sponsor suggestions and try again.")
        _set(
            state,
            track_id,
            {
                **info,
                "ranges": ranges,
                "dismissed": sorted(set(body.dismissed)),
                "revision": info["revision"] + 1,
            },
        )
        podcasts._save(folder, state)
        return _response(state, track, folder)


@router.get("/recording")
def recording(profile_id: str, episode_id: str, track_id: str):
    with podcasts._guard:
        folder, _state, track = _track(profile_id, episode_id, track_id)
        path = folder / track["file"]
    return FileResponse(
        path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    )


def _review_audio(folder, track_id):
    return folder / ("sponsor-" + track_id + "-dialogue.m4a")


@router.get("/dialogue")
def dialogue(profile_id: str, episode_id: str, track_id: str):
    with podcasts._guard:
        folder, _state, _track_row = _track(profile_id, episode_id, track_id)
        path = _review_audio(folder, track_id)
        if not path.is_file():
            raise HTTPException(
                404, "Scan the selected microphones to prepare their synced review audio."
            )
    return FileResponse(path, media_type="audio/mp4")


def _scan(folder, track, mix):
    review_ready = False
    try:
        from ..pipeline.transcribe import transcribe

        with tempfile.TemporaryDirectory(prefix="sponsor-scan-", dir=folder) as tmp:
            # Whisper needs the same uncut timeline the producer sees. Multiple
            # microphones, stream selections, offsets and clock drift match the edit.
            if mix:
                synced, _main, _levels = podcast.resolve_recordings(
                    mix, {"main": track["id"]}, lambda *args: None
                )
                media = Path(tmp) / "original-dialogue.flac"
                podcast._mix(synced, track["duration"], media)
                review = Path(tmp) / "review.m4a"
                podcast._run(
                    [
                        "-i",
                        media,
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "24000",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "64k",
                        "-movflags",
                        "+faststart",
                        review,
                    ]
                )
                with podcasts._guard:
                    if not any(t["id"] == track["id"] for t in podcasts._state(folder)["tracks"]):
                        raise ValueError("The primary recording was removed.")
                    review.replace(_review_audio(folder, track["id"]))
                    review_ready = True
            else:
                media = folder / track["file"]
            transcript = transcribe(media, load().whisper, duration_s=track["duration"])
        scan = {
            "status": "done",
            "suggestions": sponsorship.transcript_cues(transcript, track["duration"]),
        }
    except Exception as exc:
        scan = {
            "status": "failed",
            "suggestions": [],
            "error": str(exc)[:500] or "Local transcription failed.",
        }
    finally:
        try:
            with podcasts._guard:
                state = podcasts._state(folder)
                if any(t["id"] == track["id"] for t in state["tracks"]):
                    scan["review_audio"] = review_ready
                    _set(state, track["id"], {**_info(state, track["id"]), "scan": scan})
                    podcasts._save(folder, state)
        finally:
            _active.discard((str(folder), track["id"]))
            _scan_lock.release()


@router.post("/scan", status_code=202)
def scan_recording(profile_id: str, episode_id: str, track_id: str, body: ScanMix | None = None):
    with podcasts._guard:
        folder, state, track = _track(profile_id, episode_id, track_id)
        podcasts._editable(state)
        mix = []
        if body and body.tracks:
            recordings = {t["id"]: t for t in state["tracks"]}
            if {r.id for r in body.tracks} != set(recordings) or len(body.tracks) != len(
                recordings
            ):
                raise HTTPException(
                    422, "The recording list changed. Reopen the episode and try again."
                )
            roles = {"shared", "off", "voice", *(t["id"] for t in state["tracks"] if t["width"])}
            for r in body.tracks:
                recording = recordings[r.id]
                if (
                    r.role not in roles
                    or (r.role != "off" and not recording["audio_count"])
                    or r.stream >= max(1, recording["audio_count"])
                ):
                    raise HTTPException(
                        422, "Choose a valid microphone and audio stream for the scan."
                    )
                mix.append({**recording, **r.model_dump(), "path": str(folder / recording["file"])})
            selected = [r for r in mix if r["role"] != "off"]
            if not selected or (len(selected) > 1 and any(r["role"] == "shared" for r in selected)):
                raise HTTPException(
                    422, "Choose one shared mix or assign individual microphones before scanning."
                )
        elif not track["audio_count"]:
            raise HTTPException(
                422, "Select the microphones to scan, or mark sponsor times using the recording."
            )
        if not _scan_lock.acquire(blocking=False):
            raise HTTPException(409, "A local sponsor scan is already running.")
        key = str(folder), track_id
        try:
            _active.add(key)
            prior = _info(state, track_id)
            _set(
                state,
                track_id,
                {
                    **prior,
                    "dismissed": [],
                    "revision": prior["revision"] + 1,
                    "scan": {"status": "scanning", "suggestions": []},
                },
            )
            podcasts._save(folder, state)
            Thread(
                target=_scan, args=(folder, track, mix), daemon=True, name="podcast-sponsor-scan"
            ).start()
        except BaseException:
            _active.discard(key)
            _scan_lock.release()
            raise
        return _response(state, track, folder)
