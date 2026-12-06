"""Secure Google Drive, YouTube and Dropbox OAuth, token refresh and file browsing.

Google/Dropbox callback URIs are fixed to this backend, never user-supplied.
OAuth state + S256 PKCE protect connections. Tokens live in private Postgres,
encrypted with the existing AES-GCM tenant/key envelope.
"""

import hashlib
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

import httpx
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import store
from .core import envelope

SUPPORTED = ("drive", "dropbox", "youtube")
GOOGLE_SCOPES = {
    "drive": "openid email profile https://www.googleapis.com/auth/drive.readonly",
    "youtube": (
        "openid email profile https://www.googleapis.com/auth/youtube.readonly "
        "https://www.googleapis.com/auth/youtube.upload"
    ),
}


def base_api_url():
    url = os.getenv("CLOUD_API_PUBLIC_URL", "").rstrip("/")
    if not url.startswith("https://"):
        raise HTTPException(503, "Set the public HTTPS cloud API address first.")
    return url


def web_origin():
    value = os.getenv("WEB_ORIGIN", "").rstrip("/")
    if not value.startswith("https://") and not value.startswith("http://localhost"):
        raise HTTPException(503, "Set the trusted website origin first.")
    return value


def client(provider):
    if provider not in SUPPORTED:
        raise HTTPException(404, "Unsupported connection provider.")
    if provider == "dropbox":
        return os.getenv("DROPBOX_APP_KEY"), os.getenv("DROPBOX_APP_SECRET")
    return os.getenv("GOOGLE_OAUTH_CLIENT_ID"), os.getenv("GOOGLE_OAUTH_CLIENT_SECRET")


def ready(provider):
    key, secret = client(provider)
    return bool(
        key
        and secret
        and os.getenv("CREDENTIAL_KEK")
        and os.getenv("CLOUD_API_PUBLIC_URL")
        and os.getenv("WEB_ORIGIN")
    )


def status():
    return {"providers": {p: {"configured": ready(p)} for p in SUPPORTED}}


def callback_uri():
    return base_api_url() + "/v1/integrations/oauth/callback"


def secure_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def start_authorization(uid: UUID, provider: str):
    if not ready(provider):
        raise HTTPException(503, "This provider is not configured on the hosted service.")
    key, _ = client(provider)
    state = secrets.token_urlsafe(48)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        __import__("base64")
        .urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    with store.connection() as db:
        db.execute("delete from autoclip_private.oauth_states where expires_at<now()")
        db.execute(
            "insert into autoclip_private.oauth_states"
            "(state_hash,user_id,provider,code_verifier,expires_at)"
            " values(%s,%s,%s,%s,now()+interval '10 minutes')",
            (secure_hash(state), uid, provider, verifier),
        )
    if provider == "dropbox":
        params = {
            "client_id": key,
            "response_type": "code",
            "redirect_uri": callback_uri(),
            "state": state,
            "token_access_type": "offline",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return {"url": "https://www.dropbox.com/oauth2/authorize?" + urlencode(params)}
    params = {
        "client_id": key,
        "response_type": "code",
        "redirect_uri": callback_uri(),
        "scope": GOOGLE_SCOPES[provider],
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}


def exchange_code(provider, code, verifier):
    key, secret = client(provider)
    token_url = (
        "https://api.dropboxapi.com/oauth2/token"
        if provider == "dropbox"
        else "https://oauth2.googleapis.com/token"
    )
    data = {
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": callback_uri(),
        "code_verifier": verifier,
        "client_id": key,
        "client_secret": secret,
    }
    try:
        with httpx.Client(timeout=18) as http:
            result = http.post(token_url, data=data)
    except httpx.HTTPError as err:
        raise HTTPException(502, "Provider authorization is temporarily unavailable.") from err
    if not result.is_success:
        raise HTTPException(400, "Authorization was declined or expired. Please reconnect.")
    return result.json()


def public_label(provider, access):
    try:
        if provider == "dropbox":
            url = "https://api.dropboxapi.com/2/users/get_current_account"
            response = httpx.post(url, headers={"Authorization": "Bearer " + access}, timeout=12)
            response.raise_for_status()
            data = response.json()
            return data.get("email") or data.get("name", {}).get(
                "display_name"
            ) or "Dropbox", data.get("account_id", "")
        url = "https://openidconnect.googleapis.com/v1/userinfo"
        response = httpx.get(url, headers={"Authorization": "Bearer " + access}, timeout=12)
        response.raise_for_status()
        data = response.json()
        return data.get("email") or data.get("name") or "Google", data.get("sub", "")
    except (httpx.HTTPError, ValueError):
        return ("Dropbox" if provider == "dropbox" else "Google account"), ""


def finish_authorization(state: str, code: str | None, error: str | None):
    if not state or len(state) > 256:
        raise HTTPException(400, "Invalid authorization state.")

    # Atomically consume the one-time OAuth state. Commit the deletion BEFORE
    # a network call so failed provider exchanges cannot be replayed, and do
    # not hold account/DB locks while Google or Dropbox is responding.
    with store.connection() as db:
        saved = db.execute(
            "delete from autoclip_private.oauth_states "
            "where state_hash=%s and expires_at>now() "
            "returning user_id,provider,code_verifier",
            (secure_hash(state),),
        ).fetchone()
    if not saved:
        raise HTTPException(400, "Authorization has expired. Try connecting again.")
    if error or not code:
        return web_origin() + "/#/integrations?connected=error"

    provider, uid = saved["provider"], saved["user_id"]
    response = exchange_code(provider, code, saved["code_verifier"])
    access = response.get("access_token", "")
    if not access:
        raise HTTPException(502, "Provider did not return an access token.")
    account_label, account_id = public_label(provider, access)

    # Encrypt and persist tokens in a short, separately committed transaction.
    # Never return provider tokens to a browser-exposed account table.
    with store.connection() as db:
        old = db.execute(
            "select ciphertext from autoclip_private.oauth_tokens "
            "where user_id=%s and provider=%s for update",
            (uid, provider),
        ).fetchone()
        previous = (
            json.loads(envelope(uid, "oauth:" + provider, blob=old["ciphertext"])) if old else {}
        )
        refresh = response.get("refresh_token") or previous.get("refresh_token")
        expires_at = datetime.now(UTC) + timedelta(seconds=int(response.get("expires_in") or 3600))
        payload = {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": expires_at.isoformat(),
        }
        encrypted = envelope(uid, "oauth:" + provider, raw=json.dumps(payload))
        db.execute(
            "insert into autoclip_private.oauth_tokens"
            "(user_id,provider,ciphertext,expires_at,scopes,account_id)"
            " values(%s,%s,%s,%s,%s,%s)"
            " on conflict(user_id,provider) do update set ciphertext=excluded.ciphertext,"
            " expires_at=excluded.expires_at,scopes=excluded.scopes,"
            " account_id=excluded.account_id,updated_at=now()",
            (
                uid,
                provider,
                encrypted,
                expires_at,
                response.get("scope") or GOOGLE_SCOPES.get(provider, ""),
                account_id,
            ),
        )
        db.execute(
            "insert into public.autoclip_connections"
            "(user_id,provider,account_label,connection_status,metadata)"
            " values(%s,%s,%s,'connected',%s)"
            " on conflict(user_id,provider) do update"
            " set account_label=excluded.account_label,"
            " connection_status='connected',metadata=excluded.metadata",
            (uid, provider, account_label, Jsonb({"account_id": account_id})),
        )
    return web_origin() + "/#/integrations?connected=" + provider


def load_token(db, uid, provider):
    if provider not in SUPPORTED:
        raise HTTPException(404, "Unknown integration.")
    row = db.execute(
        "select * from autoclip_private.oauth_tokens where user_id=%s and provider=%s for update",
        (uid, provider),
    ).fetchone()
    if not row:
        raise HTTPException(409, "Connect this provider under Integrations first.")
    secret = json.loads(envelope(uid, "oauth:" + provider, blob=row["ciphertext"]))
    now = datetime.now(UTC)
    expiry = datetime.fromisoformat(secret["expires_at"])
    if expiry > now + timedelta(minutes=2):
        return secret["access_token"]
    refresh = secret.get("refresh_token")
    if not refresh:
        db.execute(
            "update public.autoclip_connections set connection_status='expired' "
            "where user_id=%s and provider=%s",
            (uid, provider),
        )
        raise HTTPException(409, "Provider access expired. Reconnect your account.")
    key, client_secret = client(provider)
    url = (
        "https://api.dropboxapi.com/oauth2/token"
        if provider == "dropbox"
        else "https://oauth2.googleapis.com/token"
    )
    try:
        response = httpx.post(
            url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": key,
                "client_secret": client_secret,
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Provider token refresh failed. Try again.") from exc
    if not response.is_success:
        raise HTTPException(409, "Authorization expired or was revoked. Please reconnect.")
    updated = response.json()
    expire = now + timedelta(seconds=int(updated.get("expires_in") or 3600))
    secret.update(
        {
            "access_token": updated["access_token"],
            "refresh_token": updated.get("refresh_token") or refresh,
            "expires_at": expire.isoformat(),
        }
    )
    db.execute(
        "update autoclip_private.oauth_tokens set ciphertext=%s,expires_at=%s,updated_at=now()"
        " where user_id=%s and provider=%s",
        (envelope(uid, "oauth:" + provider, raw=json.dumps(secret)), expire, uid, provider),
    )
    return secret["access_token"]


def disconnect(uid, provider):
    if provider not in SUPPORTED:
        raise HTTPException(404, "Unknown integration.")
    with store.connection() as db:
        # Local revoke is immediate. Providers may separately allow remote revocation.
        db.execute(
            "delete from autoclip_private.oauth_tokens where user_id=%s and provider=%s",
            (uid, provider),
        )
        db.execute(
            "delete from public.autoclip_connections where user_id=%s and provider=%s",
            (uid, provider),
        )
    return {"disconnected": True}


def list_files(uid, provider, cursor=None):
    if provider not in ("drive", "dropbox"):
        raise HTTPException(404, "File browsing is supported for Drive and Dropbox.")
    if cursor and len(cursor) > 1024:
        raise HTTPException(422, "Invalid pagination cursor.")
    with store.connection() as db:
        access = load_token(db, uid, provider)
        headers = {"Authorization": "Bearer " + access}
        try:
            if provider == "drive":
                response = httpx.get(
                    "https://www.googleapis.com/drive/v3/files",
                    headers=headers,
                    timeout=18,
                    params={
                        "fields": "nextPageToken,files(id,name,mimeType,modifiedTime)",
                        "q": "trashed = false",
                        "pageSize": 50,
                        **({"pageToken": cursor} if cursor else {}),
                    },
                )
                response.raise_for_status()
                data = response.json()
                files = [
                    {
                        "id": f["id"],
                        "name": f.get("name", "Untitled"),
                        "mime_type": f.get("mimeType", ""),
                        "modified_at": f.get("modifiedTime"),
                        "is_folder": f.get("mimeType") == "application/vnd.google-apps.folder",
                    }
                    for f in data.get("files", [])
                ]
                return {"files": files, "next_cursor": data.get("nextPageToken")}
            endpoint = "files/list_folder/continue" if cursor else "files/list_folder"
            body = {"cursor": cursor} if cursor else {"path": "", "recursive": False, "limit": 50}
            response = httpx.post(
                "https://api.dropboxapi.com/2/" + endpoint, headers=headers, json=body, timeout=18
            )
            response.raise_for_status()
            data = response.json()
            entries = data.get("entries", [])
            return {
                "files": [
                    {
                        "id": f.get("id") or f.get("path_lower") or "",
                        "name": f.get("name", "Untitled"),
                        "mime_type": f.get(".tag", ""),
                        "modified_at": f.get("server_modified"),
                        "is_folder": f.get(".tag") == "folder",
                    }
                    for f in entries
                ],
                "next_cursor": data.get("cursor") if data.get("has_more") else None,
            }
        except httpx.HTTPError as exc:
            raise HTTPException(
                502, "Unable to list provider files. Reconnect or try again."
            ) from exc
