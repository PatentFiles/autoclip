"""Higgsfield's asynchronous Kling Flash API. Source sound and song masters stay local.

Chargeable POSTs are issued once. Store the provider ID before polling so interrupted
downloads can reuse a paid generation. A lost submission acknowledgement is ambiguous.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .. import config
from .ffmpeg import ffmpeg_path, probe

MODEL = "higgsfield-kling-flash"
API = "https://api.higgsfield.ai"
ROUTE = "/kling-video/v4.0-flash/"
KEY_NAME = "higgsfield"
_submit_lock = threading.Lock()


def credentials():
    return config.get_secret(KEY_NAME)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temp.open("w", encoding="utf8") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def payable(duration):
    return max(3, math.ceil(round(duration, 6)))


def spans(start, end):
    while end - start > 1e-6:
        following = min(start + 20, end)
        yield start, following
        start = following


def canvas(width, height):
    options = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720), "21:9": (1680, 720)}
    shape = width / max(height, 1)
    name = min(options, key=lambda k: abs(math.log(shape / (options[k][0] / options[k][1]))))
    return name, options[name]


def https_url(url):
    u = urlsplit(url or "")
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise ValueError("Higgsfield returned an invalid media URL.")
    return url


def api(client, method, route, key, **kwargs):
    # Never forward this credential to any storage host, including on redirects.
    response = client.request(
        method, API + route, headers={"Authorization": "Key " + key}, **kwargs
    )
    if response.is_error:
        status = response.status_code
        if status in (401, 403):
            reason = "Check the Higgsfield API key and model access."
        elif status == 402:
            reason = "The Higgsfield API account needs credits."
        else:
            reason = "Check the request in the Higgsfield API dashboard."
        raise RuntimeError(f"Higgsfield returned HTTP {status}. {reason}")
    return response.json()


def upload(client, key, source):
    ticket = api(
        client, "POST", "/files/generate-upload-url", key, json={"content_type": "video/mp4"}
    )
    url = https_url(ticket["upload_url"])
    with source.open("rb") as f:
        res = client.put(
            url, content=f, headers=ticket.get("upload_headers") or {"Content-Type": "video/mp4"}
        )
    if not res.is_success:
        raise RuntimeError(f"Uploading this muted clip failed (HTTP {res.status_code}).")
    return https_url(ticket["public_url"])


def output_video(record):
    data = record.get("result") or record.get("output") or record
    item = data.get("video", {}) if isinstance(data, dict) else {}
    if isinstance(item, dict) and item.get("url"):
        return https_url(item["url"])
    raise RuntimeError(
        "Higgsfield finished without returning a video URL. Check the provider receipt."
    )


def download(client, url, file, cancelled):
    # Generated files may be delivered through a signed storage redirect.
    for _ in range(5):
        with client.stream("GET", https_url(url)) as res:
            if res.status_code in (301, 302, 303, 307, 308):
                url = str(res.url.join(res.headers["location"]))
                continue
            if not res.is_success:
                raise RuntimeError(
                    f"Video download returned HTTP {res.status_code}. "
                    "Reopen the render to retry the download."
                )
            size = 0
            with file.open("wb") as out:
                for chunk in res.iter_bytes(512 * 1024):
                    if cancelled():
                        raise RuntimeError("Generation cancelled.")
                    size += len(chunk)
                    if size > 2 * 1024**3:
                        raise RuntimeError("The provider result exceeded its expected video size.")
                    out.write(chunk)
            if not size:
                raise RuntimeError("Higgsfield returned an empty video.")
            return
    raise RuntimeError("Too many redirects while downloading the generated video.")


def obtain(client, *, key, mode, payload, prepared, receipt, signature, dest, cancelled, progress):
    receipt = Path(receipt)
    with _submit_lock:
        state = json.loads(receipt.read_text("utf8")) if receipt.exists() else {}
        if state and state.get("signature") != signature:
            raise RuntimeError("This receipt belongs to an earlier edit. Start a new revision.")
        if state.get("state") in ("failed", "canceled", "cancelled"):
            # This call is reached only after a new, explicit billing confirmation.
            # A confirmed terminal result may be retried; a missing acknowledgement
            # can never be assumed to mean the provider did not bill the first job.
            if state.get("request_id"):
                write_json(
                    receipt.with_name(receipt.stem + "-" + state["request_id"] + ".json"), state
                )
            state = {}
        if state.get("state") == "nsfw":
            raise RuntimeError(
                "The provider declined this prompt. Edit the storyboard or create a "
                "different scene before "
                "resubmitting."
            )
        rid = state.get("request_id")
        if not rid:
            if state.get("state") == "submitting":
                raise RuntimeError(
                    "The submission acknowledgement was interrupted. Check Higgsfield "
                    "Requests before starting a new "
                    "render."
                )
            if cancelled():
                raise RuntimeError("Generation cancelled.")
            if prepared is not None:
                payload = {**payload, "video_url": upload(client, key, prepared)}
            if cancelled():
                raise RuntimeError("Generation cancelled.")
            write_json(receipt, {"signature": signature, "state": "submitting"})
            try:
                record = api(client, "POST", ROUTE + mode, key, json=payload)
            except RuntimeError as exc:
                # A definitive 4xx rejection is safe to correct and submit again.
                if re.search(r"HTTP 4(?!08|29)\d\d", str(exc)):
                    write_json(receipt, {"signature": signature, "state": "rejected"})
                raise
            rid = record.get("request_id")
            if not isinstance(rid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,180}", rid):
                raise RuntimeError(
                    "Higgsfield did not return a usable request ID. Check the provider "
                    "dashboard before "
                    "retrying."
                )
            state = {"signature": signature, "request_id": rid, "state": "accepted"}
            write_json(receipt, state)
    route = f"/requests/{rid}"
    deadline = time.monotonic() + 60 * 60
    poll_errors = 0
    while time.monotonic() < deadline:
        if cancelled():
            with contextlib.suppress(Exception):
                api(client, "POST", route + "/cancel", key)
            raise RuntimeError(
                "Canceled locally. Check the provider receipt for billing and final status."
            )
        try:
            record = api(client, "GET", route + "/status", key)
            poll_errors = 0
        except httpx.TransportError as err:
            poll_errors += 1
            if poll_errors >= 5:
                raise RuntimeError(
                    f"Could not read Higgsfield request {rid}. Its receipt has been saved."
                ) from err
            time.sleep(2)
            continue
        status = record.get("status")
        if status == "completed":
            progress(0.83)
            download(client, output_video(record), dest, cancelled)
            return
        if status in ("failed", "canceled", "cancelled", "nsfw"):
            write_json(receipt, {**state, "state": status})
            raise RuntimeError(
                f"Higgsfield request {rid} ended with status {status}. "
                "Check it in the provider dashboard."
            )
        if status not in ("queued", "in_progress", "processing", "in_queue"):
            raise RuntimeError(
                f"Unrecognized Higgsfield status for {rid}. The receipt has been saved."
            )
        progress(0.30 if status in ("queued", "in_queue") else 0.55)
        time.sleep(2)
    raise RuntimeError(
        f"Higgsfield request {rid} is taking longer than expected. Its receipt has been saved."
    )


def ff(args, cancelled):
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            [
                ffmpeg_path(),
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                *map(str, args),
            ],
            stdout=subprocess.DEVNULL,
            stderr=err,
        )
        try:
            while proc.poll() is None:
                if cancelled():
                    raise RuntimeError("Generation cancelled.")
                time.sleep(0.12)
            if proc.returncode:
                err.seek(0)
                raise RuntimeError(
                    "Could not prepare the video: " + err.read().decode(errors="replace")[-420:]
                )
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def signature_for(mode, prompt, total, aspect, source, start):
    fp = None
    if source is not None:
        st = source.stat()
        fp = [str(source), st.st_size, st.st_mtime_ns, round(start, 6)]
    return hashlib.sha256(
        json.dumps([MODEL, mode, prompt, total, aspect, fp], ensure_ascii=False).encode()
    ).hexdigest()


def _shot(
    output, *, prompt, duration, width, height, source, start, frames, cancelled, progress, receipt
):
    if not 0 < duration <= 20.000001:
        raise ValueError("Kling Flash shots cover up to 20 seconds.")
    key = credentials()
    if not key:
        raise RuntimeError("Save a Higgsfield API key before rendering in the cloud.")
    aspect, (cw, ch) = canvas(width, height)
    total = payable(duration)
    mode = "video-edit" if source else "text-to-video"
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="cloud-shot-") as tmp:
        root = Path(tmp)
        raw = root / "generated.mp4"
        prepared = None
        # The remote endpoint requires at least three seconds. Pad only the selected
        # image range; the provider never receives dialogue, music, or adjacent takes.
        if source is not None:
            prepared = root / "source.mp4"
            filter_ = (
                f"fps=24,scale={cw}:{ch}:force_original_aspect_ratio=decrease,"
                f"pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                f"tpad=stop_mode=clone:stop_duration={total}"
            )
            ff(
                [
                    "-ss",
                    start,
                    "-t",
                    duration,
                    "-i",
                    source,
                    "-map",
                    "0:v:0",
                    "-an",
                    "-sn",
                    "-dn",
                    "-map_metadata",
                    "-1",
                    "-vf",
                    filter_,
                    "-t",
                    total,
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "veryfast",
                    prepared,
                ],
                cancelled,
            )
        progress(0.12)
        payload = {
            "prompt": prompt,
            "duration": total,
            "resolution": "720p",
            "aspect_ratio": aspect,
        }
        with httpx.Client(timeout=httpx.Timeout(90, connect=10), follow_redirects=False) as client:
            obtain(
                client,
                key=key,
                mode=mode,
                payload=payload,
                prepared=prepared,
                receipt=receipt,
                signature=signature_for(mode, prompt, total, aspect, source, start),
                dest=raw,
                cancelled=cancelled,
                progress=progress,
            )
        # Lock the generated media to the local edit frame count and framing.
        vf = (
            f"fps=24,scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,tpad=stop_mode=clone:stop_duration=1"
        )
        normalized = root / "conformed.mp4"
        ff(
            [
                "-i",
                raw,
                "-map",
                "0:v:0",
                "-an",
                "-map_metadata",
                "-1",
                "-vf",
                vf,
                "-frames:v",
                frames,
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "veryfast",
                "-movflags",
                "+faststart",
                normalized,
            ],
            cancelled,
        )
        if not probe(normalized).has_video:
            raise RuntimeError("The generated shot could not be decoded.")
        os.replace(normalized, output)
    progress(1.0)
    return output


def generate_shot(
    output, *, prompt, duration, width, height, progress, cancelled, receipt, **_unused
):
    return _shot(
        output,
        prompt=prompt,
        duration=duration,
        width=width,
        height=height,
        source=None,
        start=0,
        frames=max(1, round(duration * 24)),
        cancelled=cancelled,
        progress=progress,
        receipt=receipt,
    )


def render_scene(source, output, *, start, end, prompt, progress, cancelled, receipt_dir):
    source, output = Path(source), Path(output)
    info = probe(source)
    duration = end - start
    if duration <= 0 or not info.has_video:
        raise ValueError("Choose a video scene with a positive duration.")
    width, height = info.width, info.height
    if not width or not height:
        raise ValueError("Could not read source dimensions.")
    # Preserve source aspect at or below the provider's output resolution.
    scale = min(1, 720 / min(width, height), 1680 / max(width, height))
    w, h = max(2, 2 * round(scale * width / 2)), max(2, 2 * round(scale * height / 2))
    persistent = Path(receipt_dir) / "higgsfield"
    persistent.mkdir(parents=True, exist_ok=True)
    parts = list(spans(start, end))
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp)
        for i, (a, b) in enumerate(parts):
            local = root / f"shot-{i:05}.mp4"
            count = max(1, round((b - start) * 24) - round((a - start) * 24))
            _shot(
                local,
                prompt=prompt,
                duration=b - a,
                width=w,
                height=h,
                source=source,
                start=a,
                frames=count,
                progress=lambda f, index=i: progress(0.95 * (index + f) / len(parts)),
                cancelled=cancelled,
                receipt=persistent / f"shot-{i:05}.json",
            )
        manifest = root / "shots.txt"
        manifest.write_text(
            "".join(f"file 'shot-{i:05}.mp4'\n" for i in range(len(parts))), encoding="ascii"
        )
        ff(
            [
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                manifest,
                "-ss",
                start,
                "-i",
                source,
                "-map",
                "0:v:0",
                "-map",
                "1:a?",
                "-map_metadata",
                "-1",
                "-t",
                duration,
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "256k",
                "-movflags",
                "+faststart",
                root / "result.mp4",
            ],
            cancelled,
        )
        os.replace(root / "result.mp4", output)
    progress(1.0)
    return output
