"""Account-owned desktop connections. Secrets live in the OS credential store."""

from __future__ import annotations

import html
import json
import re
import secrets
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from ..db import connection
from ..db.models import new_id
from . import direct_platforms as transport
from . import dropbox_storage as storage
from . import google, studio

router = APIRouter(prefix="/api/studio/profiles/{pid}/direct", tags=["desktop connections"])
callback_router = APIRouter()
_session_lock = threading.RLock()


@contextmanager
def _db():
    with connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS direct_accounts(
            id TEXT PRIMARY KEY,
            profile_id TEXT NOT NULL REFERENCES studio_profiles(id) ON DELETE CASCADE,
            platform TEXT NOT NULL, remote_id TEXT NOT NULL, label TEXT NOT NULL,
            UNIQUE(profile_id,platform,remote_id))""")
        yield db


def _secret(action, key, value=None):
    # Windows Credential Manager caps each secret blob. Rotate a large session in staged
    # chunks so a crash or failed refresh still leaves the previous session readable.
    target = "direct:" + key
    with _session_lock:
        old = google._secret("get", target)
        match = re.fullmatch(r"autoclip-fragments:([a-f0-9]{32}):([1-9][0-9]{0,3})", old or "")
        old_keys = [f"{target}:{match[1]}:{i}" for i in range(int(match[2]))] if match else []
        if action == "get":
            if not match:
                return old
            pieces = [google._secret("get", part) for part in old_keys]
            if any(piece is None for piece in pieces):
                raise HTTPException(409, "Reconnect this account to restore its local credential.")
            return "".join(pieces)
        if action == "delete":
            google._secret("delete", target)
        elif action == "save" and len(value.encode("utf-16-le")) > 1900:
            version = secrets.token_hex(16)
            staged = []
            try:
                for i in range(0, len(value), 450):
                    part = f"{target}:{version}:{len(staged)}"
                    google._secret("save", part, value[i : i + 450])
                    staged.append(part)
                google._secret("save", target, f"autoclip-fragments:{version}:{len(staged)}")
            except Exception:
                for part in staged:
                    google._secret("delete", part)
                raise
        elif action == "save":
            google._secret("save", target, value)
        else:
            raise ValueError("Unknown credential action")
        for part in old_keys:
            google._secret("delete", part)


def _credentials(aid):
    data = _secret("get", aid)
    if not data:
        raise HTTPException(409, "Reconnect this destination to restore access.")
    return json.loads(data)


def _account(pid, aid, platform=None):
    with _db() as db:
        row = db.execute(
            "SELECT * FROM direct_accounts WHERE profile_id=? AND id=?", (pid, aid)
        ).fetchone()
    if row is None or platform and row["platform"] != platform:
        raise HTTPException(404, "This account is unavailable for the selected profile.")
    return dict(row)


def link_account(pid, platform, remote_id, label, credentials):
    studio.ensure_profile(pid)
    with _session_lock, _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id FROM direct_accounts WHERE profile_id=? AND platform=? AND remote_id=?",
            (pid, platform, remote_id),
        ).fetchone()
        aid = row[0] if row else new_id()
        _secret("save", aid, json.dumps(credentials))
        db.execute(
            """INSERT INTO direct_accounts VALUES(?,?,?,?,?)
                    ON CONFLICT(profile_id,platform,remote_id)
                    DO UPDATE SET label=excluded.label""",
            (aid, pid, platform, remote_id, label),
        )
    return {"id": aid, "label": label, "platform": platform}


@router.get("/accounts")
def accounts(pid: str):
    studio.ensure_profile(pid)
    with _db() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT id,platform,remote_id,label FROM direct_accounts "
                "WHERE profile_id=? ORDER BY label,id",
                (pid,),
            )
        ]


def destinations(pid):
    return [{**row, "external": row["remote_id"], "connector": "direct"} for row in accounts(pid)]


@router.delete("/accounts/{aid}")
def disconnect(pid: str, aid: str):
    with _session_lock:
        _account(pid, aid)
        _secret("delete", aid)
        with _db() as db:
            db.execute("DELETE FROM direct_accounts WHERE id=? AND profile_id=?", (aid, pid))
    return {"disconnected": True}


class Bluesky(BaseModel):
    handle: str = Field(min_length=3, max_length=253)
    password: SecretStr


class Meta(BaseModel):
    platform: Literal["facebook", "instagram"]
    token: SecretStr


class Key(BaseModel):
    key: str


class Import(BaseModel):
    file_id: str


@contextmanager
def provider_http():
    try:
        with transport.http() as client:
            yield client
    except httpx.RequestError as exc:
        raise HTTPException(
            502, "Could not reach this provider. Check your connection and try again."
        ) from exc


@router.post("/bluesky")
def connect_bluesky(pid: str, body: Bluesky):
    studio.ensure_profile(pid)
    with provider_http() as client:
        session, pds = transport.bluesky_login(
            client, body.handle.strip(), body.password.get_secret_value()
        )
    return link_account(
        pid,
        "bluesky",
        session["did"],
        "@" + session["handle"],
        {"refresh": session["refreshJwt"], "pds": pds},
    )


@router.post("/meta")
def connect_meta(pid: str, body: Meta):
    studio.ensure_profile(pid)
    token = body.token.get_secret_value().strip()
    with provider_http() as client:
        remote, label = transport.meta_identity(client, token, body.platform)
    return link_account(pid, body.platform, remote, label, {"token": token})


@router.get("/config")
def config(pid: str):
    studio.ensure_profile(pid)
    return {"dropbox": bool(storage.app_key()), "callback": storage.CALLBACK}


@router.put("/dropbox/key")
def set_dropbox_key(pid: str, body: Key):
    studio.ensure_profile(pid)
    storage.save_key(body.key.strip())
    return config(pid)


@router.post("/dropbox/connect")
def connect_dropbox(pid: str):
    studio.ensure_profile(pid)
    return storage.begin(pid)


@callback_router.get("/connect/dropbox", response_class=HTMLResponse)
def dropbox_callback(request: Request, state: str = "", code: str = ""):
    if (
        request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or not request.client
        or request.client.host not in {"localhost", "127.0.0.1", "::1", "testclient"}
    ):
        raise HTTPException(400, "Open this callback on the same computer as AutoClip.")
    try:
        storage.finish(state, code, link_account)
        status, message = 200, "Dropbox connected. Your videos are ready to browse."
    except HTTPException as exc:
        status, message = exc.status_code, str(exc.detail)
    except httpx.RequestError:
        status, message = 502, "Dropbox could not be reached. Return to AutoClip and reconnect."
    return HTMLResponse(
        "<!doctype html><html lang=en><meta charset=utf-8><title>AutoClip Desktop</title>"
        "<h1>AutoClip Desktop</h1><p>"
        + html.escape(message)
        + '</p><a href="/dropbox">Open Dropbox in AutoClip</a></html>',
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        },
    )


@router.get("/accounts/{aid}/files")
def list_files(pid: str, aid: str, folder: str = "", cursor: str = ""):
    _account(pid, aid, "dropbox")
    with storage.client(_credentials(aid)) as dbx:
        return storage.library(dbx, folder, cursor)


@router.post("/accounts/{aid}/import")
def import_dropbox(pid: str, aid: str, body: Import):
    _account(pid, aid, "dropbox")
    with storage.client(_credentials(aid)) as dbx:
        return storage.import_file(dbx, body.file_id)


@router.get("/postiz-kit")
def selfhost_starter(pid: str):
    import io

    from . import postiz_starter

    studio.ensure_profile(pid)
    return StreamingResponse(
        io.BytesIO(postiz_starter.generate()),
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=AutoClip-Publishing-Setup.zip",
            "Cache-Control": "no-store",
        },
    )


def validate_options(platform, options):
    if platform == "reddit":
        from . import direct_reddit

        direct_reddit.validate_options(options)
    if platform == "tiktok" and options.get("tiktok_mode") != "inbox":
        raise HTTPException(422, "Choose inbox delivery for this direct TikTok connection.")
    if platform == "instagram":
        handles = options.get("collaborators", [])
        if (
            not isinstance(handles, list)
            or len(handles) > 3
            or any(
                not isinstance(h, str) or not re.fullmatch(r"@?[A-Za-z0-9._]{1,30}", h)
                for h in handles
            )
        ):
            raise HTTPException(422, "Enter up to three Instagram collaborator usernames.")


def deliver(pid, aid, media: Path, metadata, options, export_id, cover=None):
    account = _account(pid, aid)
    platform = account["platform"]
    validate_options(platform, options)
    if platform == "dropbox":
        with storage.client(_credentials(aid)) as dbx:
            return storage.archive(dbx, media, metadata["title"], pid, export_id)
    if platform == "reddit":
        from . import direct_reddit

        return direct_reddit.deliver(pid, aid, account, media, metadata, options, cover)
    if platform == "tiktok":
        from . import direct_tiktok

        return direct_tiktok.deliver(pid, aid, media, options)
    if platform == "threads":
        from . import direct_threads

        return direct_threads.deliver(pid, aid, account, media, metadata)
    if platform == "x":
        from . import direct_x

        return direct_x.deliver(pid, aid, account, media, metadata)
    with provider_http() as client:
        if platform == "bluesky":
            # Persist the rotated token before handing the file to the video service.
            with _session_lock:
                _account(pid, aid, "bluesky")
                creds = _credentials(aid)
                session = transport.checked(
                    client.post(
                        creds["pds"] + "/xrpc/com.atproto.server.refreshSession",
                        headers=transport.bearer(creds["refresh"]),
                    ),
                    "Refreshing Bluesky",
                )
                if session.get("did") != account["remote_id"] or not session.get("refreshJwt"):
                    raise HTTPException(409, "Reconnect the selected Bluesky identity.")
                _secret("save", aid, json.dumps({**creds, "refresh": session["refreshJwt"]}))
            return transport.bluesky_publish(client, session, creds["pds"], media, metadata)
        if platform in {"facebook", "instagram"}:
            return transport.meta_publish(
                client,
                platform,
                account["remote_id"],
                _credentials(aid)["token"],
                media,
                metadata,
                options,
            )
    raise HTTPException(409, "This destination needs to be reconnected.")


@router.get("/accounts/{aid}/thumbnail")
def thumbnail(pid: str, aid: str, file_id: str):
    from dropbox import files
    from fastapi.responses import Response

    _account(pid, aid, "dropbox")
    if not file_id.startswith("id:"):
        raise HTTPException(422, "Choose a Dropbox file.")
    with storage.client(_credentials(aid)) as dbx:
        _, raw = dbx.files_get_thumbnail_v2(
            files.PathOrLink.path(file_id), size=files.ThumbnailSize.w256h256
        )
        with raw:
            return Response(
                raw.content,
                media_type="image/jpeg",
                headers={"Cache-Control": "private, max-age=900"},
            )


def receipt(pid, aid, remote):
    platform = _account(pid, aid)["platform"]
    if platform == "tiktok":
        from . import direct_tiktok

        return direct_tiktok.receipt(pid, aid, remote)
    if platform != "facebook" or not str(remote).isdigit():
        raise HTTPException(409, "This destination has no pending provider receipt.")
    with provider_http() as client:
        status = transport.checked(
            client.get(
                transport.GRAPH + "/" + remote,
                headers=transport.bearer(_credentials(aid)["token"]),
                params={"fields": "status"},
            ),
            "Checking the Facebook Reel",
        ).get("status", {})
    phase = status.get("publishing_phase") or {}
    if phase.get("publish_status") == "published":
        return {"status": "published", "url": "https://www.facebook.com/reel/" + remote}
    if (
        status.get("video_status") in {"error", "upload_failed", "expired"}
        or phase.get("status") == "error"
    ):
        return {
            "status": "needs_review",
            "warning": "Facebook could not publish the Reel. Check the Page.",
        }
    return {"status": "submitted", "warning": "Facebook is processing the submitted Reel."}
