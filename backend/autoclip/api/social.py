"""Connect a saved artist profile to specific channels on a Postiz workspace."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import keyring
from fastapi import APIRouter, Depends, HTTPException
from keyring.errors import KeyringError, PasswordDeleteError
from pydantic import BaseModel, Field, SecretStr

from .. import db
from .. import postiz as gateway

SERVICE = "AutoClip.Postiz"


def _profile(profile_id: str):
    # Imported lazily because studio dispatches queue entries to this adapter.
    from .studio import ensure_profile

    ensure_profile(profile_id)


router = APIRouter(
    prefix="/api/social/profiles/{profile_id}", tags=["social"], dependencies=[Depends(_profile)]
)


class GatewayConfig(BaseModel):
    api_url: str = Field(default=gateway.LOCAL_API, max_length=2048)
    api_key: SecretStr = Field(min_length=1, max_length=1024)


class Channels(BaseModel):
    channel_ids: list[str]


def _schema(conn):
    # Tables live alongside the existing queue, and are safe to initialize on
    # first use when upgrading a desktop installation with active projects.
    conn.execute("""CREATE TABLE IF NOT EXISTS social_gateway(
        profile_id TEXT PRIMARY KEY, api_url TEXT NOT NULL, key_ref TEXT NOT NULL UNIQUE,
        channels TEXT NOT NULL DEFAULT '[]')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_media_cache(
        key_ref TEXT NOT NULL, digest TEXT NOT NULL, media TEXT NOT NULL,
        PRIMARY KEY(key_ref,digest))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_receipts(
        profile_id TEXT NOT NULL, post_id TEXT NOT NULL, channel_id TEXT NOT NULL,
        api_url TEXT NOT NULL, date TEXT NOT NULL, mode TEXT NOT NULL,
        PRIMARY KEY(profile_id,post_id))""")


def _record(profile_id: str):
    with db.connection() as conn:
        _schema(conn)
        return conn.execute(
            "SELECT * FROM social_gateway WHERE profile_id=?", (profile_id,)
        ).fetchone()


def bound_channels(profile_id: str) -> list[dict]:
    row = _record(profile_id)
    return json.loads(row["channels"]) if row else []


def _required(profile_id: str):
    row = _record(profile_id)
    if not row:
        raise HTTPException(409, "Connect a Postiz workspace for this profile.")
    return row


def _get_key(row):
    try:
        key = keyring.get_password(SERVICE, row["key_ref"])
    except KeyringError as exc:
        raise HTTPException(503, "Unlock this computer's credential store and try again.") from exc
    if not key:
        raise HTTPException(409, "The saved Postiz key is unavailable. Reconnect the workspace.")
    return key


def _client(row):
    return gateway.client(row["api_url"], _get_key(row))


def _remove_key(ref: str):
    with contextlib.suppress(PasswordDeleteError):
        keyring.delete_password(SERVICE, ref)


@router.get("/postiz")
def configuration(profile_id: str) -> dict:
    row = _record(profile_id)
    base = row["api_url"] if row else gateway.LOCAL_API
    return {
        "configured": bool(row),
        "api_url": base,
        "workspace_url": gateway.workspace_url(base),
        "channels": json.loads(row["channels"]) if row else [],
    }


@router.put("/postiz")
def configure(profile_id: str, value: GatewayConfig) -> dict:
    base = gateway.api_url(value.api_url)
    key = value.api_key.get_secret_value().strip()
    if not key or not re.fullmatch(r"[!-~]+", key):
        raise HTTPException(422, "Enter the API key from your Postiz developer settings.")
    working = _record(profile_id)
    if working and working["api_url"] == base:
        try:
            previous_key = keyring.get_password(SERVICE, working["key_ref"])
        except KeyringError as exc:
            raise HTTPException(
                503, "Unlock this computer's credential store and try again."
            ) from exc
        if previous_key == key:
            return configuration(profile_id)
    with gateway.client(base, key) as session:
        gateway.discover(session)  # Validate the new credentials before touching working ones.
    ref = uuid4().hex
    try:
        keyring.set_password(SERVICE, ref, key)
    except KeyringError as exc:
        raise HTTPException(503, "Unlock this computer's credential store and try again.") from exc
    try:
        with db.connection() as conn:
            _schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                "SELECT key_ref FROM social_gateway WHERE profile_id=?", (profile_id,)
            ).fetchone()
            # A different key may be for a different organization on the same server.
            conn.execute(
                "INSERT OR REPLACE INTO social_gateway(profile_id,api_url,key_ref) VALUES(?,?,?)",
                (profile_id, base, ref),
            )
            if old:
                conn.execute("DELETE FROM social_media_cache WHERE key_ref=?", (old["key_ref"],))
    except Exception:
        _remove_key(ref)
        raise
    if old:
        _remove_key(old["key_ref"])
    return configuration(profile_id)


@router.get("/workspaces")
def previous_workspaces(profile_id: str) -> list[dict]:
    """Workspaces already authorized by this local operator. Return no credentials."""
    with db.connection() as conn:
        _schema(conn)
        return [
            dict(r)
            for r in conn.execute(
                """
            SELECT p.id AS profile_id,p.name,g.api_url
            FROM social_gateway g JOIN studio_profiles p ON p.id=g.profile_id
            WHERE g.profile_id<>? ORDER BY p.name""",
                (profile_id,),
            )
        ]


@router.post("/reuse/{source_profile}")
def reuse_workspace(profile_id: str, source_profile: str) -> dict:
    if _record(profile_id):
        raise HTTPException(409, "Disconnect this profile's current workspace before switching it.")
    source = _required(source_profile)
    return configure(
        profile_id, GatewayConfig(api_url=source["api_url"], api_key=SecretStr(_get_key(source)))
    )


@router.delete("/postiz")
def forget(profile_id: str) -> dict:
    with db.connection() as conn:
        _schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT key_ref FROM social_gateway WHERE profile_id=?", (profile_id,)
        ).fetchone()
        if row:
            _remove_key(row["key_ref"])
            conn.execute("DELETE FROM social_media_cache WHERE key_ref=?", (row["key_ref"],))
            conn.execute("DELETE FROM social_gateway WHERE profile_id=?", (profile_id,))
    return configuration(profile_id)


@router.post("/connect/{platform}")
def connect_channel(profile_id: str, platform: str) -> dict:
    row = _required(profile_id)
    if platform == "bluesky":
        return {"url": gateway.workspace_url(row["api_url"])}
    with _client(row) as session:
        return {"url": gateway.auth_url(session, platform)}


@router.get("/channels")
def available_channels(profile_id: str) -> dict:
    with _client(_required(profile_id)) as session:
        return {"channels": gateway.discover(session)}


@router.put("/channels")
def bind_channels(profile_id: str, value: Channels) -> dict:
    row = _required(profile_id)
    with _client(row) as session:
        available = {c["id"]: c for c in gateway.discover(session) if not c["disabled"]}
    chosen = list(dict.fromkeys(value.channel_ids))
    if any(i not in available for i in chosen):
        raise HTTPException(409, "A selected channel is unavailable. Refresh the channel list.")
    with db.connection() as conn:
        changed = conn.execute(
            "UPDATE social_gateway SET channels=? WHERE profile_id=? AND key_ref=?",
            (json.dumps([available[i] for i in chosen]), profile_id, row["key_ref"]),
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "Workspace settings changed. Refresh and reselect channels.")
    return configuration(profile_id)


def _bound(row, channel_id: str) -> dict:
    for channel in json.loads(row["channels"]):
        if channel["id"] == channel_id:
            return channel
    raise HTTPException(409, "This channel is not assigned to the selected profile.")


def _reddit_rules(session, channel_id, subreddit):
    result = gateway.request(
        session,
        "POST",
        "integration-trigger/" + channel_id,
        json={"methodName": "restrictions", "data": {"subreddit": "r/" + subreddit}},
    )
    info = result.get("output") if isinstance(result, dict) else None
    if not isinstance(info, dict) or not isinstance(info.get("allow"), list):
        raise HTTPException(502, "Postiz could not verify the posting rules for this subreddit.")
    return {
        "allows_media": "media" in info["allow"],
        "flair_required": bool(info.get("is_flair_required")),
        "flairs": [
            {"id": f["id"], "name": f.get("name") or f["id"]}
            for f in info.get("flairs", [])
            if isinstance(f, dict) and f.get("id")
        ],
    }


@router.get("/channels/{channel_id}/reddit/{name}")
def reddit_rules(profile_id: str, channel_id: str, name: str):
    row = _required(profile_id)
    if _bound(row, channel_id)["platform"] != "reddit":
        raise HTTPException(422, "Choose a connected Reddit account.")
    with _client(row) as session:
        return _reddit_rules(session, channel_id, gateway.subreddit_name(name))


def _media(session, key_ref: str, path: Path, mime: str) -> dict:
    # One upload per distinct file across this profile's destinations. Use the
    # actual bytes so re-rendering an existing path never reuses an old clip.
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with db.connection() as conn:
        cached = conn.execute(
            "SELECT media FROM social_media_cache WHERE key_ref=? AND digest=?", (key_ref, digest)
        ).fetchone()
    if cached:
        return json.loads(cached["media"])
    media = gateway.upload(session, path, mime)
    with db.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO social_media_cache VALUES(?,?,?)",
            (key_ref, digest, json.dumps(media)),
        )
    return media


def _when(value) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise HTTPException(422, "Use an ISO scheduled time with a time zone.") from exc
    if value is None:
        return datetime.now(UTC)
    if not isinstance(value, datetime) or not value.tzinfo:
        raise HTTPException(422, "The scheduled time must include a time zone.")
    return value.astimezone(UTC)


def publish(
    profile_id: str,
    channel_id: str,
    clip_path,
    metadata: dict,
    options: dict,
    *,
    thumbnail=None,
    scheduled_at=None,
) -> dict:
    row = _required(profile_id)
    channel = _bound(row, channel_id)
    platform = channel["platform"]
    options = options or {}
    title = str(metadata.get("title") or "").strip()
    caption = str(metadata.get("description") or title).strip()
    settings = gateway.post_settings(platform, title, options)
    video = Path(clip_path)
    if not video.is_file() or video.suffix.lower() != ".mp4":
        raise HTTPException(422, "Render an MP4 clip before queueing this destination.")
    if platform == "reddit" and (not thumbnail or not Path(thumbnail).is_file()):
        raise HTTPException(422, "Generate or choose a thumbnail for this Reddit video.")
    when = _when(scheduled_at)
    mode = "schedule" if scheduled_at else "now"
    handoff = options.get("tiktok_mode") if platform == "tiktok" else None
    if handoff == "review":
        mode = "draft"
    cover_ms = options.get("cover_ms")
    if cover_ms is not None and (type(cover_ms) is not int or cover_ms < 0):
        raise HTTPException(422, "Cover time must be a nonnegative number of milliseconds.")
    with _client(row) as session:
        if platform == "reddit":
            forum = settings["subreddit"][0]["value"]
            rules = _reddit_rules(session, channel_id, forum["subreddit"])
            if not rules["allows_media"]:
                raise HTTPException(422, "This subreddit does not accept media posts.")
            flair = next((f for f in rules["flairs"] if f["id"] == options.get("flair_id")), None)
            if not flair and (rules["flair_required"] or options.get("flair_id")):
                raise HTTPException(422, "Choose an available post flair for this subreddit.")
            forum.update(flair=flair, is_flair_required=rules["flair_required"])
        media = _media(session, row["key_ref"], video, "video/mp4")
        if platform == "reddit":
            cover = Path(thumbnail)
            if cover.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                raise HTTPException(422, "Use a JPEG, WebP, or PNG video thumbnail.")
            mime = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
            }[cover.suffix.lower()]
            poster = _media(session, row["key_ref"], cover, mime)["path"]
            # Postiz's local storage returns paths rooted inside its uploads
            # directory, but Reddit poster metadata requires an absolute URL.
            if poster.startswith("/") and not poster.startswith("//"):
                suffix = poster if poster.startswith("/uploads/") else "/uploads" + poster
                poster = gateway.workspace_url(row["api_url"]) + suffix
            media["thumbnail"] = poster
        if cover_ms is not None and platform in {"instagram", "instagram-standalone"}:
            media["thumbnailTimestamp"] = cover_ms
        # Re-read the binding at the point of submission in case the user
        # switched workspaces or removed the channel during a large upload.
        current = _required(profile_id)
        if current["key_ref"] != row["key_ref"]:
            raise HTTPException(409, "The linked workspace changed during upload.")
        _bound(current, channel_id)
        response = gateway.request(
            session,
            "POST",
            "posts",
            json=gateway.build_post(channel_id, settings, caption, media, when, mode),
        )
    # A create acknowledgement is not a platform receipt. Never retry here:
    # the gateway does not document idempotency keys for POST /posts.
    post_id = (
        next(
            (
                p.get("postId")
                for p in response
                if isinstance(p, dict) and p.get("integration") == channel_id
            ),
            None,
        )
        if isinstance(response, list)
        else None
    )
    if not post_id:
        raise HTTPException(
            502, "Submission unconfirmed. Check the Postiz calendar before retrying."
        )
    with db.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO social_receipts VALUES(?,?,?,?,?,?)",
            (
                profile_id,
                post_id,
                channel_id,
                row["api_url"],
                when.isoformat(),
                handoff or "native",
            ),
        )
    result = {"id": post_id, "status": "draft" if handoff == "review" else "submitted"}
    if handoff:
        result["warning"] = (
            "Open the draft in Postiz to review, schedule or publish."
            if handoff == "review"
            else "Finish publishing from the account's TikTok inbox after delivery."
        )
    return result


@router.get("/receipts/{post_id}")
def receipt_status(profile_id: str, post_id: str) -> dict:
    row = _required(profile_id)
    with db.connection() as conn:
        saved = conn.execute(
            "SELECT * FROM social_receipts WHERE profile_id=? AND post_id=?", (profile_id, post_id)
        ).fetchone()
    if not saved or saved["api_url"] != row["api_url"]:
        raise HTTPException(404, "No matching Postiz submission in this profile.")
    when = _when(saved["date"])
    with _client(row) as session:
        result = gateway.request(
            session,
            "GET",
            "posts",
            params={
                "startDate": (when - timedelta(days=1)).isoformat(),
                "endDate": (when + timedelta(days=1)).isoformat(),
            },
        )
    posts = result.get("posts", []) if isinstance(result, dict) else []
    match = next(
        (
            p
            for p in posts
            if isinstance(p, dict)
            and p.get("id") == post_id
            and (p.get("integration") or {}).get("id") == saved["channel_id"]
        ),
        None,
    )
    if not match:
        return {
            "id": post_id,
            "status": "unknown",
            "warning": "Postiz no longer lists this post at its original date. Check its calendar.",
        }
    status = {
        "QUEUE": "scheduled",
        "DRAFT": "draft",
        "ERROR": "failed",
        "PUBLISHED": "published",
    }.get(match.get("state"), "unknown")
    # A success for TikTok's upload-only mode denotes inbox delivery.
    remote_settings = match.get("settings")
    # Self-hosted installations can return the serialized Prisma value even
    # though the public OpenAPI example shows an already decoded object.
    if isinstance(remote_settings, str):
        try:
            remote_settings = json.loads(remote_settings)
        except ValueError:
            remote_settings = {}
    now_method = (
        remote_settings.get("content_posting_method") if isinstance(remote_settings, dict) else None
    )
    if status == "published" and saved["mode"] in {"inbox", "review"}:
        if now_method == "UPLOAD":
            status = "delivered_to_inbox"
        elif now_method != "DIRECT_POST":
            status = "unknown"
        elif remote_settings.get("privacy_level") != "PUBLIC_TO_EVERYONE":
            status = "published_visibility_unconfirmed"
    receipt = {"id": post_id, "status": status}
    if status == "unknown":
        receipt["warning"] = (
            "Postiz did not confirm how this item was delivered. Check the destination."
        )
    elif status == "published_visibility_unconfirmed":
        receipt["warning"] = "Postiz reports a post. Public visibility has not been confirmed."
    release_url = match.get("releaseURL") or ""
    if status == "published" and release_url.startswith("https://"):
        receipt["url"] = release_url
    if status == "failed":
        receipt["warning"] = str(match.get("error") or "The destination rejected this post.")[:600]
    return receipt
