"""Postiz's public HTTP API. Provider OAuth secrets stay on the user's gateway."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

CLOUD_API = "https://api.postiz.com/public/v1"
LOCAL_API = "http://localhost:4007/api/public/v1"
PLATFORMS = {
    "facebook",
    "instagram",
    "instagram-standalone",
    "x",
    "tiktok",
    "reddit",
    "threads",
    "bluesky",
}
OAUTH_DOMAINS = {
    "facebook": ("facebook.com",),
    "instagram": ("facebook.com",),
    "instagram-standalone": ("instagram.com",),
    "x": (
        "twitter.com",
        "x.com",
    ),
    "tiktok": ("tiktok.com",),
    "reddit": ("reddit.com",),
    "threads": ("threads.net", "threads.com", "instagram.com"),
}


def api_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or "\\" in value
        or any(ch.isspace() for ch in value)
        or not (parts.scheme == "https" or (local and parts.scheme == "http"))
        or not parts.path.endswith("/public/v1")
    ):
        raise HTTPException(422, "Use the Postiz public API URL. HTTP is allowed on localhost.")
    return value


def workspace_url(base: str) -> str:
    if base == CLOUD_API:
        return "https://platform.postiz.com"
    return base.removesuffix("/public/v1").removesuffix("/api")


def client(base: str, key: str) -> httpx.Client:
    # Never forward an organization credential or a clip to a redirected host.
    return httpx.Client(
        base_url=base + "/",
        headers={"Authorization": key},
        timeout=httpx.Timeout(45, write=300),
        follow_redirects=False,
    )


def request(client: httpx.Client, method: str, path: str, **kwargs):
    try:
        response = client.request(method, path, **kwargs)
    except httpx.RequestError as exc:
        message = (
            "Postiz did not confirm the submission. Check its calendar before retrying."
            if path == "posts" and method == "POST"
            else "Cannot reach the Postiz instance."
        )
        raise HTTPException(502, message) from exc
    if not response.is_success:
        detail = {
            401: "The Postiz key is invalid. Reconnect the workspace.",
            403: "Postiz denied access. Check your plan, app permissions and organization.",
            404: "Postiz could not find this endpoint or channel. Check the API URL and version.",
            413: "The Postiz instance rejected the upload size.",
            429: "Postiz rate limited this workspace. Try again after its quota resets.",
        }.get(response.status_code)
        if not detail:
            detail = f"Postiz returned HTTP {response.status_code}. Check its calendar and logs."
        raise HTTPException(429 if response.status_code == 429 else 502, detail)
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(
            502, "Postiz returned an unreadable response. Check the API URL."
        ) from exc


def discover(session: httpx.Client) -> list[dict]:
    items = request(session, "GET", "integrations")
    if not isinstance(items, list):
        raise HTTPException(502, "Postiz did not return its channel list.")
    return [
        {
            "id": i["id"],
            "platform": i["identifier"],
            "name": i.get("name") or i["id"],
            "handle": i.get("profile") or "",
            "disabled": bool(i.get("disabled")),
        }
        for i in items
        if isinstance(i, dict)
        and i.get("identifier") in PLATFORMS
        and isinstance(i.get("id"), str)
        and i["id"]
    ]


def auth_url(session: httpx.Client, platform: str) -> str:
    if platform not in OAUTH_DOMAINS:
        raise HTTPException(422, "This channel must be connected from the Postiz workspace.")
    result = request(session, "GET", "social/" + platform)
    value = result.get("url", "") if isinstance(result, dict) else ""
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or not any(
            parts.hostname == d or parts.hostname.endswith("." + d) for d in OAUTH_DOMAINS[platform]
        )
    ):
        raise HTTPException(502, "Postiz did not return an HTTPS sign-in page for this provider.")
    return value


def subreddit_name(raw: str) -> str:
    name = raw.strip().removeprefix("/").removeprefix("r/").rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", name):
        raise HTTPException(422, "Enter a valid subreddit name.")
    return name


def post_settings(platform: str, title: str, options: dict) -> dict:
    settings = {"__type": platform}
    if platform in {"instagram", "instagram-standalone"}:
        handles = options.get("collaborators") or []
        if not isinstance(handles, list) or any(not isinstance(h, str) for h in handles):
            raise HTTPException(422, "Enter a list of Instagram usernames.")
        handles = [handle.strip() for handle in handles if handle.strip()]
        if any(not re.fullmatch(r"@?[A-Za-z0-9_.]{1,30}", h) for h in handles):
            raise HTTPException(422, "Use valid Instagram usernames for collaborator invites.")
        settings.update(
            post_type="post",
            collaborators=[{"label": h} for h in dict.fromkeys(h.lstrip("@") for h in handles)],
        )
    elif platform == "facebook":
        settings.update(post_type="post", title=title)
    elif platform == "x":
        settings["who_can_reply_post"] = "everyone"
    elif platform == "reddit":
        name = subreddit_name(options.get("subreddit") or "")
        if not 2 <= len(title) <= 300:
            raise HTTPException(422, "Reddit video titles must have 2 to 300 characters.")
        flair_id = options.get("flair_id")
        # Postiz determines the Reddit kind from the file extension. Its runtime
        # DTO accepts self, link, or media. Use media for a native video upload.
        settings["subreddit"] = [
            {
                "value": {
                    "subreddit": name,
                    "title": title,
                    "type": "media",
                    "url": "",
                    "is_flair_required": bool(flair_id),
                    "flair": {"id": flair_id, "name": options.get("flair_name") or flair_id}
                    if flair_id
                    else None,
                }
            }
        ]
    elif platform == "tiktok":
        mode = options.get("tiktok_mode")
        if mode not in {"review", "inbox"}:
            raise HTTPException(422, "Choose TikTok inbox delivery or a Postiz draft for review.")
        # UPLOAD defers all privacy and disclosure decisions to TikTok. The gateway
        # requires placeholder fields even for UPLOAD. Review mode creates a draft.
        settings.update(
            title=title[:90],
            content_posting_method="UPLOAD",
            privacy_level="SELF_ONLY",
            duet=False,
            stitch=False,
            comment=False,
            autoAddMusic="no",
            brand_content_toggle=False,
            brand_organic_toggle=False,
        )
    elif platform not in PLATFORMS:
        raise HTTPException(422, "Unsupported posting platform.")
    return settings


def upload(session: httpx.Client, path: Path, mime: str) -> dict:
    with path.open("rb") as stream:
        result = request(
            session,
            "POST",
            "upload",
            files={"file": (path.name, stream, mime)},
            data={"adjust": "false"},
        )
    if (
        not isinstance(result, dict)
        or not result.get("id")
        or not result.get("path")
        or result.get("status", "ready") != "ready"
    ):
        raise HTTPException(502, "Postiz did not return ready media. Check the media library.")
    return {"id": result["id"], "path": result["path"]}


def build_post(
    channel_id: str, settings: dict, caption: str, media: dict, when: datetime, mode: str
) -> dict:
    return {
        "type": mode,
        "date": when.astimezone(UTC).isoformat(),
        "shortLink": False,
        "tags": [],
        "posts": [
            {
                "integration": {"id": channel_id},
                "settings": settings,
                "value": [{"content": caption, "image": [media]}],
            }
        ],
    }
