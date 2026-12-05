"""Dropbox native PKCE and file transport using Dropbox's supported Python SDK."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

import dropbox
from dropbox import files
from dropbox.exceptions import ApiError, AuthError, DropboxException
from fastapi import HTTPException
from requests.exceptions import RequestException

from .. import paths
from ..db import store
from ..pipeline import ingest
from . import direct_platforms
from .schemas import SourceOut

CALLBACK = "http://localhost:8000/connect/dropbox"
SCOPES = "account_info.read files.metadata.read files.content.read files.content.write"
KEY = re.compile(r"[a-zA-Z0-9_-]{5,150}")
VIDEO = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
CHUNK = 8 * 1024 * 1024
_pending = {}
_lock = threading.Lock()


def app_key():
    bundled = Path(__file__).resolve().parents[1] / "assets/dropbox-app-key.txt"
    if bundled.is_file():
        return bundled.read_text(encoding="utf-8").strip()
    local = paths.root() / "dropbox-app-key.txt"
    return os.getenv("AUTOCLIP_DROPBOX_APP_KEY") or (
        local.read_text(encoding="utf-8").strip() if local.exists() else ""
    )


def save_key(key):
    if not KEY.fullmatch(key):
        raise HTTPException(422, "Enter the Dropbox public app key.")
    dest = paths.root() / "dropbox-app-key.txt"
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=dest.parent, delete=False
    ) as out:
        out.write(key)
    os.replace(out.name, dest)


def begin(pid):
    key = app_key()
    if not KEY.fullmatch(key):
        raise HTTPException(409, "Set a Dropbox app key first.")
    verifier = secrets.token_urlsafe(50)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    state = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for k in list(_pending):
            if _pending[k][0] < now:
                del _pending[k]
        if len(_pending) >= 32:
            raise HTTPException(429, "Complete an open Dropbox authorization and try again.")
        _pending[state] = (now + 600, pid, verifier, key)
    return {
        "url": "https://www.dropbox.com/oauth2/authorize?"
        + urlencode(
            {
                "client_id": key,
                "response_type": "code",
                "token_access_type": "offline",
                "scope": SCOPES,
                "redirect_uri": CALLBACK,
                "state": state,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
        )
    }


def finish(state, code, link_account):
    with _lock:
        attempt = _pending.pop(state, None)
    if not attempt or attempt[0] < time.monotonic() or not code:
        raise HTTPException(409, "Dropbox sign-in expired or was declined. Try again in AutoClip.")
    _, pid, verifier, key = attempt
    with direct_platforms.http() as http:
        result = direct_platforms.checked(
            http.post(
                "https://api.dropboxapi.com/oauth2/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": key,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": CALLBACK,
                },
            ),
            "Dropbox sign-in",
        )
    refresh = result.get("refresh_token")
    if not refresh or not set(SCOPES.split()) <= set(str(result.get("scope", "")).split()):
        raise HTTPException(
            409, "Approve offline access and the requested Dropbox file permissions."
        )
    credentials = {"app_key": key, "refresh_token": refresh}
    with client(credentials) as dbx:
        me = dbx.users_get_current_account()
    return link_account(pid, "dropbox", me.account_id, me.email, credentials)


@contextmanager
def client(credentials):
    try:
        with dropbox.Dropbox(
            oauth2_refresh_token=credentials["refresh_token"],
            app_key=credentials["app_key"],
            timeout=45,
            max_retries_on_error=1,
            max_retries_on_rate_limit=0,
        ) as dbx:
            yield dbx
    except AuthError as exc:
        raise HTTPException(409, "Reconnect the Dropbox account.") from exc
    except (DropboxException, RequestException) as exc:
        raise HTTPException(
            502, "Dropbox could not complete the request. Check access and available space."
        ) from exc


def library(dbx, folder, cursor):
    page = (
        dbx.files_list_folder_continue(cursor)
        if cursor
        else dbx.files_list_folder(folder, limit=100, include_non_downloadable_files=False)
    )
    entries = []
    for item in page.entries:
        is_folder = isinstance(item, files.FolderMetadata)
        if (
            is_folder
            or isinstance(item, files.FileMetadata)
            and Path(item.name).suffix.lower() in VIDEO
        ):
            entries.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "folder": is_folder,
                    "size": 0 if is_folder else item.size,
                }
            )
    return {"entries": entries, "next": page.cursor if page.has_more else None}


def import_file(dbx, file_id):
    if not file_id.startswith("id:"):
        raise HTTPException(422, "Choose a Dropbox file.")
    meta = dbx.files_get_metadata(file_id)
    if not isinstance(meta, files.FileMetadata) or Path(meta.name).suffix.lower() not in VIDEO:
        raise HTTPException(415, "Choose a supported video file.")
    with tempfile.TemporaryDirectory(prefix="autoclip-dropbox-") as tmp:
        dest = Path(tmp) / ("video" + Path(meta.name).suffix.lower())
        dbx.files_download_to_file(str(dest), meta.id, rev=meta.rev)
        if dest.stat().st_size != meta.size:
            raise HTTPException(502, "The Dropbox download was incomplete.")
        try:
            source = ingest.ingest_file(dest, move=True, title=Path(meta.name).stem)
        except ingest.IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
    source.filename = meta.name
    store.create_source(source)
    return SourceOut.of(source)


def _folder(dbx, path):
    try:
        dbx.files_create_folder_v2(path)
    except ApiError as exc:
        if not (
            exc.error.is_path()
            and exc.error.get_path().is_conflict()
            and exc.error.get_path().get_conflict().is_folder()
        ):
            raise


def archive(dbx, media, title, profile_id, export_id):
    # Stable export IDs make re-delivery idempotent, including an uncertain network response.
    folder = "/AutoClip/" + profile_id
    _folder(dbx, "/AutoClip")
    _folder(dbx, folder)
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", title).strip(". ")[:90] or "clip"
    remote = folder + "/" + clean + "-" + export_id + ".mp4"
    commit = files.CommitInfo(remote, mode=files.WriteMode.overwrite, autorename=False, mute=True)
    size = media.stat().st_size
    with media.open("rb") as stream:
        if size <= CHUNK:
            result = dbx.files_upload(
                stream.read(), remote, mode=files.WriteMode.overwrite, mute=True
            )
        else:
            first = stream.read(CHUNK)
            session = dbx.files_upload_session_start(first)
            offset = len(first)
            while True:
                part = stream.read(CHUNK)
                cursor = files.UploadSessionCursor(session.session_id, offset)
                if offset + len(part) == size:
                    result = dbx.files_upload_session_finish(part, cursor, commit)
                    break
                if not part:
                    raise HTTPException(409, "The local video changed during the Dropbox upload.")
                dbx.files_upload_session_append_v2(part, cursor)
                offset += len(part)
    return {
        "id": result.id,
        "status": "archived",
        "warning": "Saved to Dropbox " + result.path_display,
    }
