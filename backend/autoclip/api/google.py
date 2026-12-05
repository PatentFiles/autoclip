"""Desktop Google OAuth. SQLite indexes destinations; refresh tokens stay in the OS vault."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import paths
from ..db import connection
from . import drive_previews, google_covers, google_media

router = APIRouter(prefix="/api/google", tags=["Google connections"])
Service = Literal["drive", "youtube"]
SCOPES = {
    "drive": ["https://www.googleapis.com/auth/drive.file"],
    "youtube": [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly",
    ],
}
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TTL = 600


class DesktopClient(BaseModel):
    client_id: str = Field(
        pattern=r"^[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$", max_length=256
    )
    client_secret: str = Field(min_length=1, max_length=256)


def _vault():
    """Select an OS backend explicitly. Third-party plaintext fallback backends are unsafe."""
    import sys

    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            return WinVaultKeyring()
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        else:
            from keyring.backends.SecretService import Keyring
        return Keyring()
    except Exception as exc:
        raise HTTPException(503, "A supported, unlocked OS credential store is required.") from exc


def _secret(action, key, value=None):
    namespace = "AutoClip Google " + hashlib.sha256(str(paths.root()).encode()).hexdigest()[:16]
    try:
        vault = _vault()
        if action == "save":
            return vault.set_password(namespace, key, value)
        if action == "delete":
            if vault.get_password(namespace, key) is not None:
                vault.delete_password(namespace, key)
            return None
        return vault.get_password(namespace, key)
    except Exception as exc:
        raise HTTPException(503, "Unlock the OS credential store and try again.") from exc


def _client():
    assigned = os.getenv("AUTOCLIP_GOOGLE_CLIENT_JSON")
    file = (
        Path(assigned)
        if assigned
        else Path(__file__).resolve().parents[1] / "assets/google-desktop.json"
    )
    if file.is_file():
        try:
            return DesktopClient.model_validate(
                json.loads(file.read_text(encoding="utf-8-sig"))["installed"]
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(422, "Configure a Google OAuth Desktop app client JSON.") from exc
    value = _secret("get", "desktop-client")
    if not value:
        raise HTTPException(409, "Add the desktop OAuth client in Google connection settings.")
    return DesktopClient.model_validate_json(value)


@router.get("/config")
def config():
    try:
        _client()
        return {"configured": True}
    except HTTPException as exc:
        return {"configured": False, "detail": exc.detail}


@router.put("/config")
def configure(payload: DesktopClient):
    managed = os.getenv("AUTOCLIP_GOOGLE_CLIENT_JSON")
    bundled = Path(__file__).resolve().parents[1] / "assets/google-desktop.json"
    if (managed and Path(managed).is_file()) or (not managed and bundled.is_file()):
        raise HTTPException(
            409, "The installer or AUTOCLIP_GOOGLE_CLIENT_JSON supplies this client."
        )
    _secret("save", "desktop-client", payload.model_dump_json())
    return {"configured": True}


def _profile(profile_id):
    from .studio import ensure_profile

    ensure_profile(profile_id)


@contextmanager
def _db():
    with connection() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS google_connections (
            id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, service TEXT NOT NULL,
            remote_id TEXT NOT NULL, label TEXT NOT NULL,
            UNIQUE(profile_id, service, remote_id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS google_drive_picks (
            selection INTEGER PRIMARY KEY AUTOINCREMENT,
            connection_id TEXT NOT NULL REFERENCES google_connections(id) ON DELETE CASCADE,
            file_id TEXT NOT NULL,
            UNIQUE(connection_id, file_id))""")
        yield conn


@router.get("/profiles/{profile_id}/connections")
def list_connections(profile_id: str):
    _profile(profile_id)
    with _db() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT id,service,remote_id,label FROM google_connections "
                "WHERE profile_id=? ORDER BY label,id",
                (profile_id,),
            )
        ]


def _record(profile_id, account_id):
    _profile(profile_id)
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM google_connections WHERE profile_id=? AND id=?", (profile_id, account_id)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Google connection is missing from this profile.")
    return dict(row)


@router.delete("/profiles/{profile_id}/connections/{account_id}")
def disconnect(profile_id: str, account_id: str):
    record = _record(profile_id, account_id)
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _secret("delete", record["id"])
        conn.execute(
            "DELETE FROM google_connections WHERE profile_id=? AND id=?", (profile_id, account_id)
        )
    drive_previews.forget_account(account_id)
    return {"disconnected": True}


def _access(account_id):
    refresh = _secret("get", account_id)
    if not refresh:
        raise HTTPException(409, "Reconnect this Google account to authorize AutoClip.")
    client = _client()
    res = _token_request(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        }
    )
    if res.get("refresh_token") and res["refresh_token"] != refresh:
        _secret("save", account_id, res["refresh_token"])
    return res["access_token"]


def _token_request(body):
    try:
        response = httpx.post(TOKEN_URL, data=body, timeout=25)
    except httpx.RequestError as exc:
        raise HTTPException(503, "Google's authorization server could not be reached.") from exc
    if not response.is_success:
        raise HTTPException(
            409, "Google rejected authorization. Check the desktop client and reconnect."
        )
    result = response.json()
    if not isinstance(result.get("access_token"), str):
        raise HTTPException(502, "Google returned an incomplete authorization response.")
    return result


def _finish(profile_id, service, verifier, redirect, code, picked_ids=(), expected_remote_id=None):
    _profile(profile_id)
    client = _client()
    auth = _token_request(
        {
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect,
            "code_verifier": verifier,
        }
    )
    if not set(SCOPES[service]).issubset(auth.get("scope", "").split()):
        raise HTTPException(403, "Grant all requested permissions for this destination.")
    refresh = auth.get("refresh_token")
    with google_media.http_client(auth["access_token"]) as http:
        remote_id, label = google_media.identity(http, service)
    if expected_remote_id and remote_id != expected_remote_id:
        raise HTTPException(
            409,
            "The selected Google account differs from the Drive account in AutoClip. "
            "Choose that account and try again.",
        )
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM google_connections WHERE profile_id=? AND service=? AND remote_id=?",
            (profile_id, service, remote_id),
        ).fetchone()
        account_id = existing["id"] if existing else uuid.uuid4().hex
        if refresh:
            _secret("save", account_id, refresh)
        elif not existing or not _secret("get", account_id):
            raise HTTPException(
                409, "Google did not grant offline access. Reconnect and grant consent."
            )
        conn.execute(
            """INSERT INTO google_connections(id, profile_id, service, remote_id, label)
            VALUES (?,?,?,?,?) ON CONFLICT(profile_id,service,remote_id)
            DO UPDATE SET label=excluded.label""",
            (account_id, profile_id, service, remote_id, label),
        )
        if picked_ids:
            # A re-selected file moves to the top. The rest of the selection keeps Picker order.
            conn.executemany(
                "INSERT OR REPLACE INTO google_drive_picks(connection_id, file_id) VALUES (?,?)",
                ((account_id, file_id) for file_id in reversed(picked_ids)),
            )
    return account_id


@dataclass
class Attempt:
    profile_id: str
    started: float
    status: str = "pending"
    detail: str = ""
    connection_id: str | None = None
    picked_count: int = 0


_attempts: dict[str, Attempt] = {}
_lock = threading.Lock()


def _return_url(request, path):
    if request:
        origin = urlsplit(request.headers.get("origin") or str(request.base_url))
        if (
            origin.scheme in {"http", "https"}
            and origin.hostname in {"localhost", "127.0.0.1", "::1"}
            and not origin.username
            and not origin.password
        ):
            return f"{origin.scheme}://{origin.netloc}{path}"
    return f"http://127.0.0.1:8000{path}"


@router.post("/profiles/{profile_id}/connect/{service}")
def begin(
    profile_id: str,
    service: Service,
    pick: bool = False,
    account_id: str | None = None,
    request: Request = None,
):
    _profile(profile_id)
    client = _client()
    if (pick or account_id) and service != "drive":
        raise HTTPException(400, "File selection requires a Google Drive account.")
    account = _record(profile_id, account_id) if account_id else None
    if account and account["service"] != "drive":
        raise HTTPException(400, "Select a Google Drive connection.")
    back = _return_url(request, "/drive" if pick else "/profiles")
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    state, attempt_id = secrets.token_urlsafe(32), uuid.uuid4().hex
    attempt = Attempt(profile_id, time.monotonic())
    with _lock:
        for key in list(_attempts):
            if attempt.started - _attempts[key].started > 2 * TTL:
                del _attempts[key]
        if sum(item.status == "pending" for item in _attempts.values()) >= 12:
            raise HTTPException(429, "Finish an open Google sign-in or wait for it to expire.")
        _attempts[attempt_id] = attempt

    class Callback(BaseHTTPRequestHandler):
        timeout = 4

        def log_message(self, *args):
            pass  # The one-time authorization code must never be logged.

        def do_GET(self):
            address = urlsplit(self.path)
            query = parse_qs(address.query)
            valid = secrets.compare_digest(query.get("state", [""])[0].encode(), state.encode())
            if address.path != "/" or not valid:
                self.send_error(400, "This Google sign-in request is not valid.")
                return
            try:
                code = query.get("code", [""])[0]
                if not code or query.get("error"):
                    raise HTTPException(403, "Google sign-in was declined.")
                selected = ()
                if pick:
                    selected = tuple(
                        dict.fromkeys(
                            file_id
                            for value in query.get("picked_file_ids", [])
                            for file_id in value.split(",")
                            if file_id
                        )
                    )
                    if not all(google_media.DRIVE_ID.fullmatch(file_id) for file_id in selected):
                        raise HTTPException(
                            422,
                            "Google returned an invalid file selection. Choose the videos again.",
                        )
                attempt.connection_id = _finish(
                    profile_id,
                    service,
                    verifier,
                    redirect,
                    code,
                    selected,
                    account["remote_id"] if account else None,
                )
                attempt.picked_count = len(selected)
                attempt.status = "connected"
            except HTTPException as exc:
                attempt.detail, attempt.status = str(exc.detail), "error"
            except Exception:
                attempt.detail, attempt.status = (
                    "Could not complete Google sign-in. Try again.",
                    "error",
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            message = attempt.detail or "Google account connected."
            if pick and attempt.status == "connected":
                message = (
                    "Video selection saved." if attempt.picked_count else "No videos were selected."
                )
            label = "Open Google Drive videos" if pick else "Return to AutoClip"
            destination = back
            if pick and attempt.status == "connected" and attempt.connection_id:
                destination += "?" + urlencode({"account": attempt.connection_id})
            self.wfile.write(
                (
                    '<!doctype html><html lang="en"><meta charset="utf-8"><title>AutoClip</title>'
                    f"<main><h1>{html.escape(message)}</h1><p>"
                    f'<a href="{html.escape(destination, quote=True)}">'
                    f"{label}</a></p></main></html>"
                ).encode()
            )

    try:
        server = HTTPServer(("127.0.0.1", 0), Callback)
    except OSError as exc:
        attempt.detail, attempt.status = "Could not start a local Google callback.", "error"
        raise HTTPException(503, attempt.detail) from exc
    redirect = f"http://127.0.0.1:{server.server_port}/"
    server.timeout = 1

    def listen():
        with server:
            while attempt.status == "pending" and time.monotonic() - attempt.started < TTL:
                server.handle_request()
        if attempt.status == "pending":
            attempt.detail, attempt.status = "Sign-in expired. Connect again.", "error"

    threading.Thread(target=listen, name="google-oauth-loopback", daemon=True).start()
    params = {
        "client_id": client.client_id,
        "response_type": "code",
        "redirect_uri": redirect,
        "access_type": "offline",
        "prompt": "select_account consent",
        "state": state,
        "scope": " ".join(SCOPES[service]),
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if pick and service == "drive":
        params.update(
            prompt="consent",
            trigger_onepick="true",
            allow_multiple="true",
            mimetypes="video/mp4,video/quicktime,video/webm,video/x-matroska,video/x-msvideo,video/avi,video/x-m4v",
        )
    if account and "@" in account["label"]:
        params["login_hint"] = account["label"]
    return {"url": AUTH_URL + "?" + urlencode(params), "attempt_id": attempt_id}


@router.get("/profiles/{profile_id}/attempts/{attempt_id}")
def progress(profile_id: str, attempt_id: str):
    with _lock:
        attempt = _attempts.get(attempt_id)
        if not attempt or profile_id != attempt.profile_id:
            raise HTTPException(404, "Google sign-in has expired.")
        return {
            "status": attempt.status,
            "detail": attempt.detail,
            "connection_id": attempt.connection_id,
            "picked_count": attempt.picked_count,
        }


def _authorized(profile_id, account_id, service=None):
    record = _record(profile_id, account_id)
    if service and record["service"] != service:
        raise HTTPException(400, f"Select a {service} connection.")
    return record, google_media.http_client(_access(account_id))


@router.get("/profiles/{profile_id}/connections/{account_id}/files")
def list_files(profile_id: str, account_id: str, page_token: str = ""):
    _, http = _authorized(profile_id, account_id, "drive")
    with http:
        with _db() as db:
            selections = db.execute(
                "SELECT selection, file_id FROM google_drive_picks "
                "WHERE connection_id=? ORDER BY selection DESC",
                (account_id,),
            ).fetchall()
        return google_media.drive_library(http, selections, page_token)


@router.get("/profiles/{profile_id}/connections/{account_id}/files/{file_id}/thumbnail")
def drive_thumbnail(profile_id: str, account_id: str, file_id: str):
    _, http = _authorized(profile_id, account_id, "drive")
    with http:
        image = drive_previews.get(http, account_id, file_id)
    return Response(
        image,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/profiles/{profile_id}/connections/{account_id}/import/{file_id}", status_code=201)
def import_file(profile_id: str, account_id: str, file_id: str):
    _, http = _authorized(profile_id, account_id, "drive")
    with http:
        return google_media.import_file(http, file_id)


def deliver(
    profile_id: str,
    connection_id: str,
    media_path: Path,
    metadata: dict,
    thumbnail: Path | None = None,
) -> dict:
    """Dispatch an already approved queue item; never selects a different account."""
    record, http = _authorized(profile_id, connection_id)
    with http:
        if record["service"] == "drive":
            return google_media.archive(http, media_path, metadata)
        digest = google_covers.fingerprint(thumbnail) if thumbnail else None
        result = google_media.publish_video(http, media_path, metadata, thumbnail)
        if result.pop("cover_pending", False):
            # Retain the successful video receipt even if the cover cannot be queued.
            try:
                google_covers.enqueue(profile_id, connection_id, result["id"], thumbnail, digest)
                notice = google_covers.PENDING
            except Exception:
                notice = "YouTube is processing the uploaded video. Retry the cover from the queue."
            result["warning"] = " ".join(filter(None, (result.get("warning"), notice)))
        return result


def retry_due_cover():
    google_covers.retry_due_cover()


@router.post("/profiles/{profile_id}/connections/{account_id}/cover/{video_id}/{export_id}")
def retry_cover(profile_id: str, account_id: str, video_id: str, export_id: str):
    from .media_art import selected_cover_path

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise HTTPException(422, "Select a valid YouTube video.")
    image = selected_cover_path(export_id)
    if not image:
        raise HTTPException(404, "Select a cover for that export first.")
    with google_covers.cover_lock:
        _, http = _authorized(profile_id, account_id, "youtube")
        with http:
            google_media.attach_cover(http, video_id, image)
        google_covers.finish(account_id, video_id, "The selected cover was attached.")
    return {"attached": True}
