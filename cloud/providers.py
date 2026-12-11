"""Adapters use fixed provider origins and return a result or a durable provider receipt."""

import base64
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from . import gateway
from .core import CAPS
from .receipts import (
    InvalidClipReceipt,
    InvalidMediaReceipt,
    validated_clip_receipt,
    validated_studio_receipt,
)

HIGGS = "https://api.higgsfield.ai"
RUNPOD = "https://api.runpod.ai/v2"


def outpath(job, ext="mp4"):
    if job["capability"] == "runpod-music":
        ext = (job.get("payload") or {}).get("music_format", "mp4")
        if ext not in ("mp4", "webm"):
            raise ValueError("Unsupported music output file format.")
    return f"{job['user_id']}/outputs/{job['id']}.{ext}"


class Rejected(Exception):
    """Provider definitively rejected the request, or nothing chargeable was submitted."""


def checked(res):
    if res.status_code in (400, 401, 402, 403, 404, 413, 422):
        raise Rejected(f"Provider rejected the request (HTTP {res.status_code}).")
    res.raise_for_status()
    return res.json()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[a-zA-Z0-9:_-]{1,190}", value):
        raise ValueError("Invalid provider receipt")
    return value


def bounded_file(client, url, target, limit, *, provider=False):
    if provider:
        u = urlsplit(url)
        allowed = os.getenv(
            "HIGGSFIELD_MEDIA_HOSTS", "higgsfield.ai,higgsfield.cloud,cloudfront.net"
        ).split(",")
        if (
            u.scheme != "https"
            or u.username
            or u.port not in (None, 443)
            or not any(
                u.hostname == h.strip() or (u.hostname or "").endswith("." + h.strip())
                for h in allowed
                if h.strip()
            )
        ):
            raise ValueError("Provider delivery host must be approved by the operator")
    with client.stream("GET", url, timeout=60) as res:
        res.raise_for_status()
        count = 0
        with target.open("wb") as dest:
            for chunk in res.iter_bytes(256 * 1024):
                count += len(chunk)
                if count > limit:
                    raise ValueError("Media exceeds the allowed size")
                dest.write(chunk)


def ff(*args):
    subprocess.run(
        [os.getenv("FFMPEG_PATH", "ffmpeg"), "-nostdin", "-v", "error", "-y", *map(str, args)],
        capture_output=True,
        check=True,
        timeout=180,
    )


def source_file(client, job, target):
    url, _ = gateway.signed(job["payload"]["source_path"])
    bounded_file(client, url, target, 2**30)


def muted_upload(client, job, key):
    # User chooses maximum billable seconds. Only this slice, with sound removed,
    # goes to Higgsfield.
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        source = root / "source"
        muted = root / "muted.mp4"
        source_file(client, job, source)
        secs = job["payload"]["seconds"]
        w, h = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (720, 720)}[
            job["payload"]["aspect"]
        ]
        filt = (
            f"fps=24,scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
            f"tpad=stop_mode=clone:stop_duration={secs}"
        )
        ff(
            "-protocol_whitelist",
            "file,pipe",
            "-format_whitelist",
            "mov,matroska,webm,avi",
            "-t",
            secs,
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
            filt,
            "-t",
            secs,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            muted,
        )
        ticket = checked(
            client.post(
                HIGGS + "/files/generate-upload-url",
                headers={"Authorization": "Key " + key},
                json={"content_type": "video/mp4"},
            )
        )
        with muted.open("rb") as f:
            r = client.put(
                ticket["upload_url"],
                headers=ticket.get("upload_headers") or {"Content-Type": "video/mp4"},
                content=f,
            )
            r.raise_for_status()
        return ticket["public_url"]


def worker_input(job):
    """Sign the same owner-scoped render manifest for CPU, desktop or RunPod workers."""
    kind, order = job["capability"], job["payload"]
    prompt, seconds = order.get("prompt", ""), order["seconds"]
    # Both URLs are scoped to one object. Workers receive no database or customer key.
    try:
        source = (
            gateway.signed(order["source_path"], ttl=2 * 3600)[0]
            if order.get("source_path")
            else None
        )
        output, _ = gateway.signed(outpath(job), upload=True)
        production = None
        if order.get("production"):
            from .production import worker_manifest

            production = worker_manifest(order["production"], gateway.signed)
    except Exception as exc:
        raise Rejected("Private input or output tickets are unavailable.") from exc
    timeout = int(
        os.getenv(
            "AUTOCLIP_RENDER_TIMEOUT_SECONDS", os.getenv("RUNPOD_MAX_RUNTIME_SECONDS", "1800")
        )
    )
    value = {
        "operation": kind.split("-", 1)[1],
        "source_url": source,
        "output_url": output,
        "output_path": outpath(job),
        "max_source_seconds": seconds,
        "aspect": order["aspect"],
        "prompt": prompt,
        "job_id": str(job["id"]),
        "max_runtime_seconds": timeout,
        "sponsor_ranges": order.get("sponsor_ranges", []),
    }
    if production:
        value["production"] = production
    if kind == "runpod-clip":
        value["clip_mode"] = order.get("clip_mode", "dialogue")
    if kind == "runpod-clip" and int(order.get("max_clips", 1)) > 1:
        count = int(order["max_clips"])
        if not 1 <= count <= 20:
            raise Rejected("Too many clip outputs requested.")
        value["max_clips"] = count
        value["clip_outputs"] = [
            {
                "path": f"{job['user_id']}/outputs/{job['id']}-{i}.mp4",
                "upload_url": gateway.signed(
                    f"{job['user_id']}/outputs/{job['id']}-{i}.mp4", upload=True
                )[0],
            }
            for i in range(2, count + 1)
        ]
    if kind == "runpod-music":
        manifest = order.get("music")
        if not isinstance(manifest, dict) or not isinstance(manifest.get("assets"), list):
            raise Rejected("The signed music video edit manifest is missing.")
        value["operation"] = "music-video"
        value["music"] = {
            **manifest,
            "assets": [
                {**asset, "source_url": gateway.signed(asset["path"], ttl=2 * 3600)[0]}
                for asset in manifest["assets"]
            ],
        }
        value["output_format"] = order["music_format"]
        value["max_source_seconds"] = min(360, seconds + 1)
    if kind == "runpod-podcast" and order.get("studio"):
        studio = order["studio"]
        value["operation"] = "podcast-session"
        value["studio_settings"] = studio["settings"]
        value["studio_timeline"] = studio.get("timeline")
        value["studio_recordings"] = [
            {**r, "source_url": gateway.signed(r["path"], ttl=2 * 3600)[0]}
            for r in studio["recordings"]
        ]
        if studio.get("production"):
            from .production import worker_manifest

            value["production"] = worker_manifest(studio["production"], gateway.signed)
        value.pop("source_url", None)
    if kind in ("runpod-video", "runpod-scene"):
        value.update(
            operation="generate-video" if kind == "runpod-video" else "animate-scene",
            output_seconds=seconds,
            max_source_seconds=7200,
        )
    if not source:
        value.pop("source_url", None)
    if order.get("youtube_video_id"):
        value.pop("source_url", None)
        value["youtube_video_id"] = order["youtube_video_id"]
    value["hardware"] = order.get("hardware", "auto")
    return value


def submit(client, job, key):
    kind = job["capability"]
    order = job["payload"]
    model = os.environ.get(CAPS[kind].model_env or "") or ""
    prompt = order["prompt"]
    seconds = order["seconds"]
    if kind.startswith("runpod-"):
        value = worker_input(job)
        timeout = value["max_runtime_seconds"]
        response = checked(
            client.post(
                f"{RUNPOD}/{identifier(model)}/run",
                headers={"Authorization": "Bearer " + key},
                json={
                    "input": value,
                    "policy": {
                        "executionTimeout": timeout * 1000,
                        "ttl": min(7200000, (timeout + 600) * 1000),
                    },
                },
            )
        )
        return identifier(response["id"]), None
    if kind.startswith("higgsfield-"):
        edit = kind == "higgsfield-edit"
        payload = {
            "prompt": prompt,
            "duration": seconds,
            "aspect_ratio": order["aspect"],
            "resolution": "720p",
        }
        if edit:
            try:
                payload["video_url"] = muted_upload(client, job, key)
            except Exception as exc:
                raise Rejected("Could not prepare and upload a muted source segment.") from exc
        branch = "video-edit" if edit else "text-to-video"
        data = checked(
            client.post(
                HIGGS + "/kling-video/v4.0-flash/" + branch,
                headers={"Authorization": "Key " + key},
                json=payload,
            )
        )
        return identifier(data["request_id"]), None
    if kind.startswith("openai-thumbnail"):
        size = {"1:1": "1024x1024", "16:9": "1536x1024", "9:16": "1024x1536"}[order["aspect"]]
        fields = {
            "model": model,
            "prompt": prompt,
            "size": size,
            "quality": "medium",
            "output_format": "png",
        }
        headers = {"Authorization": "Bearer " + key}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if kind == "openai-thumbnail-edit":
                try:
                    video = root / "source"
                    frame = root / "guide.png"
                    source_file(client, job, video)
                    ff(
                        "-protocol_whitelist",
                        "file,pipe",
                        "-format_whitelist",
                        "mov,matroska,webm,avi",
                        "-i",
                        video,
                        "-map",
                        "0:v:0",
                        "-an",
                        "-vf",
                        "thumbnail=30,scale=1280:720:force_original_aspect_ratio=decrease",
                        "-frames:v",
                        "1",
                        frame,
                    )
                except Exception as exc:
                    raise Rejected("A frame could not be extracted from the video.") from exc
                with frame.open("rb") as handle:
                    data = checked(
                        client.post(
                            "https://api.openai.com/v1/images/edits",
                            headers=headers,
                            files={"image": ("guide.png", handle, "image/png")},
                            data=fields,
                        )
                    )
            else:
                data = checked(
                    client.post(
                        "https://api.openai.com/v1/images/generations", headers=headers, json=fields
                    )
                )
            native = root / "native.png"
            final = root / "final.png"
            native.write_bytes(base64.b64decode(data["data"][0]["b64_json"], validate=True))
            w, h = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (1024, 1024)}[order["aspect"]]
            ff(
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                native,
                "-vf",
                f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                final,
            )
            gateway.store_image(outpath(job, "png"), final.read_bytes())
        return None, {"path": outpath(job, "png")}
    if kind == "openai-copy":
        data = checked(
            client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": "Bearer " + key},
                json={"model": model, "input": prompt, "max_output_tokens": 500},
            )
        )
        answer = "".join(
            c.get("text", "")
            for m in data.get("output", [])
            for c in m.get("content", [])
            if c["type"] == "output_text"
        )
    elif kind == "anthropic-copy":
        data = checked(
            client.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                json={
                    "model": model,
                    "max_tokens": 500,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        )
        answer = "".join(c["text"] for c in data["content"] if c["type"] == "text")
    elif kind == "gemini-copy":
        data = checked(
            client.post(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                + identifier(model)
                + ":generateContent",
                headers={"x-goog-api-key": key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": 500},
                },
            )
        )
        answer = "".join(
            c.get("text", "")
            for c in data["candidates"][0]["content"]["parts"]
            if not c.get("thought")
        )
    else:
        raise Rejected("Unsupported model.")
    if not answer.strip():
        raise ValueError("Provider returned no text")
    return None, {"text": answer}


def keep_video(client, job, url):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        output = root / "generated.mp4"
        bounded_file(client, url, output, 256 * 2**20, provider=True)
        if job["capability"] == "higgsfield-edit":
            source = root / "original"
            mixed = root / "final.mp4"
            source_file(client, job, source)
            ff(
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "mov",
                "-i",
                output,
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "mov,matroska,webm,avi",
                "-i",
                source,
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-map_metadata",
                "-1",
                "-t",
                job["payload"]["seconds"],
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                mixed,
            )
            output = mixed
        with output.open("rb") as f:
            res = client.post(
                gateway.origin() + "/storage/v1/object/autoclip-media/" + outpath(job),
                content=f,
                headers={**gateway.headers(), "Content-Type": "video/mp4", "x-upsert": "true"},
            )
            res.raise_for_status()
    return {"path": outpath(job)}


def poll(client, job, key):
    kind = job["capability"]
    pid = identifier(job["provider_id"])
    if kind.startswith("higgsfield-"):
        r = client.get(HIGGS + f"/requests/{pid}/status", headers={"Authorization": "Key " + key})
        r.raise_for_status()
        data = r.json()
        state = data["status"].lower()
        if state in ("failed", "canceled", "cancelled", "nsfw"):
            raise Rejected("Provider reported " + state + ".")
        if state == "completed":
            media = data.get("result") or data.get("output") or data
            return keep_video(client, job, media["video"]["url"])
    else:
        endpoint = identifier(os.environ[CAPS[kind].model_env])
        r = client.get(
            f"{RUNPOD}/{endpoint}/status/{pid}", headers={"Authorization": "Bearer " + key}
        )
        r.raise_for_status()
        data = r.json()
        state = data["status"].lower()
        if state in ("failed", "cancelled", "timed_out", "expired"):
            raise Rejected("Provider reported " + state + ".")
        if state == "completed":
            result = data.get("output") or {}
            return validate_worker_result(job, result)
    return None


def validate_worker_result(job, result):
    """A desktop is untrusted: apply exactly the hosted provider receipt checks."""
    if not isinstance(result, dict):
        raise Rejected("Unexpected worker receipt.")
    kind = job["capability"]
    if result.get("path") != outpath(job):
        raise Rejected("Worker did not produce the assigned output file.")
    verified = {"path": outpath(job)}
    if kind in ("runpod-clip", "runpod-podcast") and "source_seconds" in result:
        sec = float(result["source_seconds"])
        if not math.isfinite(sec) or sec <= 0:
            raise ValueError("Invalid worker source duration")
        if sec > float(job["payload"]["seconds"]) + 0.1:
            raise Rejected("Measured source duration exceeds the reserved maximum.")
        verified["source_seconds"] = sec
    if kind == "runpod-music":
        from . import music_video

        try:
            details = music_video.check_worker_receipt(job, result)
        except (ValueError, TypeError, KeyError) as exc:
            raise Rejected("Music video worker receipt validation failed.") from exc
        verified.update(details)
    if kind in ("runpod-video", "runpod-scene") and "duration" in result:
        duration = float(result["duration"])
        if (
            not math.isfinite(duration)
            or duration <= 0
            or duration > float(job["payload"]["seconds"]) + 1
        ):
            raise Rejected("The generated video duration did not match the job.")
        verified["duration"] = duration
        verified["kind"] = "video"
    if kind == "runpod-clip":
        try:
            verified.update(validated_clip_receipt(job, result))
        except (InvalidClipReceipt, InvalidMediaReceipt) as exc:
            raise Rejected("The worker returned invalid or unowned highlight outputs.") from exc
    if kind == "runpod-podcast" and job["payload"].get("studio"):
        # A paid studio result must include measurable, owner-validated
        # edit decisions. Never charge for a bare output path that
        # cannot initialize the promised editor or downstream clips.
        try:
            verified.update(
                validated_studio_receipt(
                    result, job["payload"]["studio"], int(job["payload"]["seconds"])
                )
            )
        except InvalidMediaReceipt as exc:
            raise Rejected("The completed podcast failed media receipt validation.") from exc
    return verified
