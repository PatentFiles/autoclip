"""X desktop OAuth (public client + PKCE) and first-party video publishing."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from . import direct, studio

router = APIRouter(tags=["X"])
API = "https://api.x.com/2"
TOKEN = API + "/oauth2/token"
SCOPES = "tweet.read tweet.write users.read media.write offline.access"
PROFILE = "/api/studio/profiles/{pid}/direct/x"
CHUNK_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class Login:
    profile: str
    client_id: str
    verifier: str
    redirect: str
    return_to: str
    expires: float


_pending: dict[str, Login] = {}
_lock = threading.Lock()


def _http():
    return httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0), follow_redirects=False)


def _redirect(request: Request) -> str:
    return f"http://127.0.0.1:{request.url.port or 8000}/connect/x"


def _client_id() -> str:
    packaged = Path(__file__).resolve().parents[1] / "assets" / "x-client-id.txt"
    default = os.getenv("AUTOCLIP_X_CLIENT_ID") or (
        packaged.read_text().strip() if packaged.is_file() else ""
    )
    return direct._secret("get", "x-client-id") or default


class ClientId(BaseModel):
    client_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{5,180}$")


@router.get(PROFILE + "/config")
def config(pid: str, request: Request):
    studio.ensure_profile(pid)
    return {"configured": bool(_client_id()), "redirect": _redirect(request)}


@router.put(PROFILE + "/config")
def configure(pid: str, request: Request, body: ClientId):
    studio.ensure_profile(pid)
    direct._secret("save", "x-client-id", body.client_id)
    return config(pid, request)


@router.post(PROFILE + "/connect")
def connect(pid: str, request: Request):
    studio.ensure_profile(pid)
    client_id = _client_id()
    if not client_id:
        raise HTTPException(409, "Add the public client ID from your X Native App first.")
    redirect = _redirect(request)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    origin = str(request.base_url).rstrip("/")
    with _lock:
        now = time.monotonic()
        for key in [k for k, login in _pending.items() if login.expires <= now]:
            del _pending[key]
        _pending[state] = Login(
            pid, client_id, verifier, redirect, origin + "/profiles#x", now + 600
        )
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return {"url": "https://x.com/i/oauth2/authorize?" + urlencode(params)}


def _checked(response: httpx.Response, stage: str) -> dict:
    if not response.is_success:
        hint = {
            400: "Check the app permissions, callback URL and selected media.",
            401: "Reconnect this X account.",
            402: "Check the X developer project's API credit balance.",
            403: "Check the app's write access and the account's publishing permissions.",
            429: "The account reached an X rate limit. Try again after the reset.",
        }.get(response.status_code, "Check the X account before trying again.")
        raise HTTPException(502, f"X {stage} returned HTTP {response.status_code}. {hint}")
    try:
        body = response.json() if response.content else {}
    except ValueError as exc:
        raise HTTPException(502, f"X returned an unreadable {stage} result.") from exc
    if not isinstance(body, dict) or (body.get("errors") and not body.get("data")):
        raise HTTPException(
            502, f"X could not confirm {stage}. Check the destination before retrying."
        )
    return body


def _tokens(client, form, *, previous=None):
    body = _checked(client.post(TOKEN, data=form), "authorization")
    refresh = body.get("refresh_token") or (previous or {}).get("refresh_token")
    scopes = set((body.get("scope") or (previous or {}).get("scope") or "").split())
    if not body.get("access_token") or not refresh or not set(SCOPES.split()).issubset(scopes):
        raise HTTPException(
            409, "Reconnect X with media upload, post creation and offline access enabled."
        )
    return {
        "client_id": form["client_id"],
        "access_token": body["access_token"],
        "refresh_token": refresh,
        "scope": " ".join(sorted(scopes)),
        "expires": time.time() + int(body.get("expires_in", 7200)),
    }


def _auth(token):
    return {"Authorization": "Bearer " + token}


@router.get("/connect/x")
def callback(request: Request, state: str, code: str = "", error: str = ""):
    loopback = {"127.0.0.1", "::1", "localhost", "testclient"}
    if (
        request.url.hostname not in loopback
        or not request.client
        or request.client.host not in loopback
    ):
        raise HTTPException(403, "Open the X callback on the AutoClip computer.")
    with _lock:
        login = _pending.pop(state, None)
    if not login or login.expires <= time.monotonic():
        raise HTTPException(400, "The X connection link expired. Start again from Profiles.")
    if error or not code:
        return RedirectResponse(login.return_to.replace("#x", "?x=cancelled#x"), status_code=303)
    with _http() as client:
        try:
            creds = _tokens(
                client,
                {
                    "grant_type": "authorization_code",
                    "client_id": login.client_id,
                    "code": code,
                    "redirect_uri": login.redirect,
                    "code_verifier": login.verifier,
                },
            )
            me = _checked(
                client.get(API + "/users/me", headers=_auth(creds["access_token"])),
                "account lookup",
            ).get("data", {})
        except httpx.RequestError as exc:
            raise HTTPException(
                502, "Could not contact X. Return to Profiles and connect again."
            ) from exc
    if not me.get("id") or not me.get("username"):
        raise HTTPException(502, "X did not identify the connected account.")
    direct.link_account(login.profile, "x", str(me["id"]), "@" + me["username"], creds)
    return RedirectResponse(
        login.return_to.replace("#x", "?x=connected#x"),
        status_code=303,
        headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
    )


def _access(client, pid, aid):
    # Refresh tokens rotate. Only one sender can refresh or unlink this account at a time.
    with direct._session_lock:
        direct._account(pid, aid, "x")
        creds = direct._credentials(aid)
        if time.time() + 120 >= creds.get("expires", 0):
            creds = _tokens(
                client,
                {
                    "client_id": creds["client_id"],
                    "grant_type": "refresh_token",
                    "refresh_token": creds["refresh_token"],
                },
                previous=creds,
            )
            direct._secret("save", aid, json.dumps(creds))
        return creds["access_token"]


def _publish(client, token: str, media: Path, text: str):
    size = media.stat().st_size
    if not size or media.suffix.lower() != ".mp4":
        raise HTTPException(422, "Select a rendered MP4 for X.")
    headers = _auth(token)
    base = API + "/media/upload"
    body = _checked(
        client.post(
            base + "/initialize",
            headers=headers,
            json={"media_type": "video/mp4", "total_bytes": size, "media_category": "tweet_video"},
        ),
        "media initialization",
    )
    media_id = str(body.get("data", {}).get("id", ""))
    if not re.fullmatch(r"[0-9]{1,19}", media_id):
        raise HTTPException(502, "X did not return a media upload ID.")
    with media.open("rb") as file:
        segment = 0
        while chunk := file.read(CHUNK_BYTES):
            _checked(
                client.post(
                    f"{base}/{media_id}/append",
                    headers=headers,
                    json={
                        "segment_index": segment,
                        "media": base64.b64encode(chunk).decode("ascii"),
                    },
                ),
                "media upload",
            )
            segment += 1
    body = _checked(
        client.post(f"{base}/{media_id}/finalize", headers=headers), "media finalization"
    )
    if not isinstance(body.get("data"), dict):
        raise HTTPException(502, "X did not confirm media finalization.")
    info = body["data"].get("processing_info")
    deadline = time.monotonic() + 15 * 60
    while info and info.get("state") != "succeeded":
        if info.get("state") not in {"pending", "in_progress"}:
            raise HTTPException(422, "X could not process this MP4.")
        wait = max(1, int(info.get("check_after_secs") or 2))
        if time.monotonic() + wait >= deadline:
            raise HTTPException(504, "X is still processing the video. The post was not submitted.")
        time.sleep(wait)
        response = client.get(
            base, params={"command": "STATUS", "media_id": media_id}, headers=headers
        )
        info = _checked(response, "processing status").get("data", {}).get("processing_info")
        if not info:
            raise HTTPException(502, "X did not confirm that the video finished processing.")
    # The outbox marks ambiguous submissions for manual review, never repeated automatically.
    result = _checked(
        client.post(
            API + "/tweets",
            headers=headers,
            json={"text": text, "media": {"media_ids": [media_id]}},
        ),
        "post creation",
    )
    post_id = str(result.get("data", {}).get("id", ""))
    if not post_id.isdecimal():
        raise HTTPException(
            502, "Check this account in X before trying again. The post ID was unavailable."
        )
    return {"id": post_id, "url": "https://x.com/i/web/status/" + post_id, "status": "published"}


def deliver(pid, aid, account, media, metadata):
    with _http() as client:
        try:
            token = _access(client, pid, aid)
            return _publish(client, token, media, metadata["description"] or metadata["title"])
        except httpx.RequestError as exc:
            raise HTTPException(
                502, "The X connection was interrupted. Check the account before sending again."
            ) from exc
