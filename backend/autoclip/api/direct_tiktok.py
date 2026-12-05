"""TikTok desktop PKCE and the approved, user-completed inbox video workflow."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, SecretStr

from . import direct, studio
from . import direct_platforms as transport

router = APIRouter(prefix="/api/studio/profiles/{pid}/direct/tiktok", tags=["TikTok"])
callback_router = APIRouter()
CALLBACK = "http://127.0.0.1:8000/connect/tiktok"
API = "https://open.tiktokapis.com/v2"
SCOPES = {"video.upload", "user.info.basic"}
_pending = {}
_lock = threading.Lock()


class AppCredentials(BaseModel):
    key: str = Field(min_length=4, max_length=200)
    secret: SecretStr


def _config():
    key, secret = (
        os.getenv("AUTOCLIP_TIKTOK_CLIENT_KEY"),
        os.getenv("AUTOCLIP_TIKTOK_CLIENT_SECRET"),
    )
    if key and secret:
        return {"key": key, "secret": secret}
    data = direct._secret("get", "tiktok-desktop-app")
    return json.loads(data) if data else {}


@router.get("/config")
def config(pid: str):
    studio.ensure_profile(pid)
    return {"configured": bool(_config()), "callback": CALLBACK}


@router.put("/config")
def configure(pid: str, body: AppCredentials):
    studio.ensure_profile(pid)
    key, secret = body.key.strip(), body.secret.get_secret_value().strip()
    if not key or not secret:
        raise HTTPException(422, "Enter both TikTok developer credentials.")
    direct._secret("save", "tiktok-desktop-app", json.dumps({"key": key, "secret": secret}))
    return {"configured": True, "callback": CALLBACK}


@router.post("/connect")
def connect(pid: str):
    studio.ensure_profile(pid)
    app = _config()
    if not app:
        raise HTTPException(409, "Set up the TikTok desktop Login Kit application first.")
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for stale in [s for s, a in _pending.items() if a[0] < now]:
            del _pending[stale]
        if len(_pending) >= 32:
            raise HTTPException(429, "Complete the pending sign-in and try again.")
        _pending[state] = (now + 600, pid, verifier, app["key"])
    return {
        "url": "https://www.tiktok.com/v2/auth/authorize/?"
        + urlencode(
            {
                "client_key": app["key"],
                "scope": ",".join(sorted(SCOPES)),
                "response_type": "code",
                "redirect_uri": CALLBACK,
                "state": state,
                "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(),
                "code_challenge_method": "S256",
            }
        )
    }


def _tokens(client, app, grant):
    data = transport.checked(
        client.post(
            API + "/oauth/token/",
            data={"client_key": app["key"], "client_secret": app["secret"], **grant},
        ),
        "TikTok authorization",
    )
    if not (data.get("access_token") and data.get("refresh_token") and data.get("open_id")):
        raise HTTPException(409, "Reconnect TikTok to obtain a complete account session.")
    if not set(data.get("scope", "").split(",")) >= SCOPES:
        raise HTTPException(409, "Approve profile access and TikTok inbox video upload.")
    return {
        "token": data["access_token"],
        "refresh": data["refresh_token"],
        "remote": data["open_id"],
        "expires": time.time() + int(data["expires_in"]),
        "client_key": app["key"],
    }


def _data(response, action):
    reply = transport.checked(response, action)
    if reply.get("error", {}).get("code") != "ok":
        raise HTTPException(
            409, action + " was declined. Check app approval and account upload limits."
        )
    return reply["data"]


def finish(state, code):
    with _lock:
        attempt = _pending.pop(state, None)
    if not attempt or attempt[0] < time.monotonic() or not code:
        raise HTTPException(409, "TikTok sign-in expired or was declined. Reconnect in AutoClip.")
    _, pid, verifier, appkey = attempt
    app = _config()
    if app.get("key") != appkey:
        raise HTTPException(409, "TikTok app settings changed. Start sign-in again.")
    with direct.provider_http() as client:
        creds = _tokens(
            client,
            app,
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": CALLBACK,
            },
        )
        user = _data(
            client.get(
                API + "/user/info/",
                headers=transport.bearer(creds["token"]),
                params={"fields": "open_id,display_name"},
            ),
            "Verifying TikTok account",
        )["user"]
        if user.get("open_id") != creds["remote"]:
            raise HTTPException(409, "TikTok returned a different identity during sign-in.")
    return direct.link_account(pid, "tiktok", creds["remote"], user["display_name"], creds)


@callback_router.get("/connect/tiktok", response_class=HTMLResponse)
def callback(request: Request, state: str = "", code: str = ""):
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"} or request.client.host not in {
        "127.0.0.1",
        "localhost",
        "::1",
        "testclient",
    }:
        raise HTTPException(403, "Open this callback on the same computer as AutoClip.")
    import html

    try:
        finish(state, code)
        status, message = 200, "TikTok connected. You can select this inbox in Upload queue."
    except HTTPException as exc:
        status, message = exc.status_code, str(exc.detail)
    return HTMLResponse(
        "<!doctype html><html lang=en><meta charset=utf-8><title>AutoClip Desktop</title>"
        "<h1>AutoClip Desktop</h1><p>"
        + html.escape(message)
        + '</p><a href="/profiles">Return to AutoClip</a></html>',
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        },
    )


def access(client, pid, aid):
    with direct._session_lock:
        account = direct._account(pid, aid, "tiktok")
        creds = direct._credentials(aid)
        if creds["expires"] < time.time() + 300:
            app = _config()
            if creds["client_key"] != app.get("key"):
                raise HTTPException(
                    409, "Restore the original TikTok app credentials or reconnect the account."
                )
            creds = _tokens(
                client, app, {"grant_type": "refresh_token", "refresh_token": creds["refresh"]}
            )
            if creds["remote"] != account["remote_id"]:
                raise HTTPException(
                    409, "TikTok account identity changed. Reconnect it before posting."
                )
            direct._secret("save", aid, json.dumps(creds))
        return creds["token"]


def inbox_upload(client, token, media):
    size = media.stat().st_size
    if not (0 < size <= 4_000_000_000):
        raise HTTPException(422, "Choose an MP4 video between one byte and 4 GB for TikTok.")
    # TikTok rounds the number of chunks down and merges trailing bytes into the last one.
    chunk = min(size, 10_000_000)
    count = size // chunk
    info = {
        "source": "FILE_UPLOAD",
        "video_size": size,
        "chunk_size": chunk,
        "total_chunk_count": count,
    }
    init = _data(
        client.post(
            API + "/post/publish/inbox/video/init/",
            headers=transport.bearer(token),
            json={"source_info": info},
        ),
        "Initializing TikTok upload",
    )
    url = init.get("upload_url", "")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not (parsed.hostname or "").endswith(".tiktokapis.com")
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
        or not init.get("publish_id")
    ):
        raise HTTPException(502, "TikTok returned an invalid upload address or receipt.")
    with media.open("rb") as source:
        for part in range(count):
            start = source.tell()
            final = part == count - 1
            length = size - start if final else chunk
            block = source.read(length)
            if len(block) != length:
                raise HTTPException(409, "The local video changed during transfer.")
            # No OAuth token goes to the signed media URL.
            reply = client.put(
                url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(length),
                    "Content-Range": f"bytes {start}-{start + length - 1}/{size}",
                },
                content=block,
            )
            if reply.status_code != (201 if final else 206):
                raise HTTPException(
                    502,
                    f"TikTok declined chunk {part + 1} (HTTP {reply.status_code}).",
                )
    return {
        "id": init["publish_id"],
        "status": "submitted",
        "warning": "Processing in TikTok. Open your inbox to post and paste the prepared caption.",
    }


def deliver(pid, aid, media, options):
    if options.get("tiktok_mode") != "inbox":
        raise HTTPException(422, "Select Send to TikTok inbox for this direct connection.")
    with direct.provider_http() as client:
        return inbox_upload(client, access(client, pid, aid), media)


def receipt(pid, aid, remote):
    with direct.provider_http() as client:
        data = _data(
            client.post(
                API + "/post/publish/status/fetch/",
                headers=transport.bearer(access(client, pid, aid)),
                json={"publish_id": remote},
            ),
            "Checking TikTok upload",
        )
    state = data.get("status")
    if state == "PUBLISH_COMPLETE":
        ids = (
            data.get("publicaly_available_post_id") or data.get("publicly_available_post_id") or []
        )
        return {
            "status": "published",
            "warning": "Published on TikTok."
            if not ids
            else "Published on TikTok. Post ID " + str(ids[0]),
        }
    if state == "SEND_TO_USER_INBOX":
        return {
            "status": "inbox",
            "warning": "Open the TikTok inbox notification to finish editing and publish.",
        }
    if state == "FAILED":
        return {
            "status": "needs_review",
            "warning": "TikTok declined this video. Check the account before retrying.",
        }
    return {"status": "submitted", "warning": "TikTok is processing the submitted video."}
