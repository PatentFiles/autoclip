"""YouTube channel polling with baseline-on-first-check and per-video deduplication.

Scan uses the public YouTube Data API, not a customer's YouTube OAuth token.
Only the backend can write discovered video IDs, poll timestamps and alerts.
"""

import logging
import os
import re
import time
from uuid import UUID

import httpx
from fastapi import HTTPException

from . import store

log = logging.getLogger("autoclip.channel-monitor")
HANDLE = re.compile(r"^@[A-Za-z0-9_.-]{3,100}$")
CHANNEL = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
VIDEO = re.compile(r"^[A-Za-z0-9_-]{11}$")


def api_get(client, path, params):
    key = os.getenv("YOUTUBE_DATA_API_KEY")
    if not key:
        raise HTTPException(503, "YouTube Data API monitoring is not configured.")
    try:
        response = client.get(
            "https://www.googleapis.com/youtube/v3/" + path,
            params={**params, "key": key},
            timeout=15,
        )
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 429):
            raise HTTPException(503, "YouTube API quota or access is unavailable.") from exc
        raise HTTPException(502, "YouTube could not resolve this channel.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, "YouTube is temporarily unreachable.") from exc


def lookup(client, handle):
    if CHANNEL.fullmatch(handle):
        params = {"id": handle}
    elif HANDLE.fullmatch(handle):
        params = {"forHandle": handle}
    else:
        raise HTTPException(422, "Enter a YouTube channel ID or @handle.")
    data = api_get(
        client,
        "channels",
        {
            **params,
            "part": "contentDetails",
            "maxResults": 1,
        },
    )
    items = data.get("items", [])
    if not items:
        raise HTTPException(404, "YouTube channel not found. Check the handle or channel ID.")
    item = items[0]
    return item["id"], item["contentDetails"]["relatedPlaylists"]["uploads"]


def latest(client, playlist):
    data = api_get(
        client,
        "playlistItems",
        {
            "playlistId": playlist,
            "part": "snippet,contentDetails",
            "maxResults": 15,
        },
    )
    result = []
    for item in data.get("items", []):
        video_id = item.get("contentDetails", {}).get("videoId") or item.get("snippet", {}).get(
            "resourceId", {}
        ).get("videoId")
        if video_id and VIDEO.fullmatch(video_id):
            result.append(
                {
                    "id": video_id,
                    "title": item.get("snippet", {}).get("title", "New video")[:250],
                    "published_at": item.get("contentDetails", {}).get("videoPublishedAt")
                    or item.get("snippet", {}).get("publishedAt"),
                }
            )
    return result


def scan(uid: UUID, channel_row: UUID):
    """Perform one checked scan for a signed-in owner."""
    with store.connection() as db:
        row = db.execute(
            "select * from public.autoclip_channels where id=%s and user_id=%s for update",
            (channel_row, uid),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Channel not found.")
        if row["platform"] != "youtube":
            raise HTTPException(422, "Only YouTube monitoring is configured.")
        if not os.getenv("YOUTUBE_DATA_API_KEY"):
            raise HTTPException(503, "YouTube Data API key is not configured.")
        try:
            with httpx.Client(timeout=15) as http:
                resolved_id, playlist = lookup(http, row["handle"])
                videos = latest(http, playlist)
        except HTTPException as exc:
            # No provider stack trace or token data stored in customer-visible metadata.
            db.execute(
                "update public.autoclip_channels set last_checked_at=now(),last_error=%s "
                "where id=%s and user_id=%s",
                (str(exc.detail)[:250], channel_row, uid),
            )
            return {"checked": False, "discovered": 0, "message": str(exc.detail)}
        first_scan = row["last_checked_at"] is None or row["last_video_id"] is None
        discovered = 0
        if not first_scan and videos:
            # Only notify about videos newer than the last seen video.
            unseen = []
            for item in videos:
                if item["id"] == row["last_video_id"]:
                    break
                unseen.append(item)
            # If the previous ID fell off the 15-item window, do not alert
            # on the whole history: use actual publish time as an additional gate.
            from datetime import datetime

            checked_at = row["last_checked_at"]
            for item in reversed(unseen):
                published = item.get("published_at")
                if checked_at and published:
                    try:
                        if datetime.fromisoformat(published.replace("Z", "+00:00")) <= checked_at:
                            continue
                    except ValueError:
                        continue
                inserted = db.execute(
                    "insert into public.autoclip_monitored_uploads"
                    "(user_id,channel_row_id,video_id,title,published_at)"
                    " values(%s,%s,%s,%s,%s) on conflict do nothing returning id",
                    (uid, channel_row, item["id"], item["title"], published),
                ).fetchone()
                if inserted:
                    discovered += 1
        newest = videos[0] if videos else None
        db.execute(
            "update public.autoclip_channels set channel_id=%s,"
            "last_video_id=coalesce(%s,last_video_id),last_video_published_at=%s,"
            "last_checked_at=now(),last_error=null where id=%s and user_id=%s",
            (
                resolved_id,
                newest["id"] if newest else None,
                newest.get("published_at") if newest else None,
                channel_row,
                uid,
            ),
        )
        return {"checked": True, "discovered": discovered, "channel_id": resolved_id}


def poll_once(limit: int = 20):
    """Run from a single scheduled worker; per-owner scans use row locks."""
    with store.connection() as db:
        channels = db.execute(
            "select id,user_id from public.autoclip_channels where platform='youtube'"
            " and enabled=true and (last_checked_at is null"
            " or last_checked_at<now()-interval '15 minutes')"
            " order by last_checked_at asc nulls first limit %s",
            (limit,),
        ).fetchall()
    results = {"checked": 0, "new_videos": 0, "errors": 0}
    for row in channels:
        try:
            result = scan(row["user_id"], row["id"])
            results["checked"] += 1
            results["new_videos"] += result["discovered"]
            if not result["checked"]:
                results["errors"] += 1
        except Exception as exc:
            results["errors"] += 1
            log.warning("Monitor scan failed for row %s (%s)", row["id"], type(exc).__name__)
        time.sleep(0.2)
    return results
