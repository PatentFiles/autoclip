"""Keep local campaign briefs and link published delivery receipts to them."""

from __future__ import annotations

import json
import re
from contextlib import suppress
from datetime import UTC, datetime
from sqlite3 import IntegrityError
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..db import connection
from ..db.models import new_id
from .studio import ensure_profile

router = APIRouter(prefix="/api/studio/profiles/{pid}/rewards", tags=["campaigns"])
SUPPORTED = {
    "Content Rewards": {"youtube", "facebook", "instagram", "x", "tiktok"},
    "Clipster": {"youtube", "instagram", "x", "tiktok"},
}
MARKETS = {
    "contentrewards.com": "Content Rewards",
    "www.contentrewards.com": "Content Rewards",
    "clipster.com": "Clipster",
    "www.clipster.com": "Clipster",
    "app.clipster.gg": "Clipster",
    "clipster.gg": "Clipster",
    "app.clipster.com": "Clipster",
}


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reward_campaigns(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, name TEXT NOT NULL,
        url TEXT NOT NULL, market TEXT NOT NULL, platforms TEXT NOT NULL, approval INTEGER NOT NULL,
        UNIQUE(profile_id,url))""")
    db.execute("""CREATE TABLE IF NOT EXISTS reward_receipts(
        delivery_id TEXT PRIMARY KEY, market TEXT NOT NULL, url TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        UNIQUE(market,url))""")


def campaign(row):
    return dict(row) | {
        "platforms": json.loads(row["platforms"]),
        "approval": bool(row["approval"]),
    }


class Brief(BaseModel):
    name: str = Field(min_length=1, max_length=140)
    url: str = Field(min_length=5, max_length=1500)
    platforms: list[str] = Field(min_length=1, max_length=5)
    approval: bool = False
    application_required: bool = False
    market: str = Field(default="", max_length=40)


def split_link(url):
    try:
        u = urlsplit(url.strip())
        if (
            u.scheme == "https"
            and u.hostname
            and not u.username
            and not u.password
            and u.port in (443, None)
        ):
            return u
    except ValueError:
        pass
    raise HTTPException(422, "Enter a full HTTPS link.")


@router.post("/campaigns")
def create_campaign(pid: str, brief: Brief):
    ensure_profile(pid)
    u = split_link(brief.url)
    market = MARKETS.get(u.hostname)
    name = brief.name.strip()
    if not name or not market or not u.path.strip("/"):
        raise HTTPException(
            422, "Enter a name and the campaign page from Content Rewards or Clipster."
        )
    if brief.market and brief.market != market:
        raise HTTPException(
            422, "The link belongs to a different marketplace. Check the selected marketplace."
        )
    platforms = sorted(set(brief.platforms))
    if not set(platforms) <= SUPPORTED[market]:
        raise HTTPException(422, "Select platforms supported by the campaign and marketplace.")
    url = u._replace(fragment="").geturl()
    with connection() as db:
        schema(db)
        try:
            cid = new_id()
            db.execute(
                "INSERT INTO reward_campaigns VALUES(?,?,?,?,?,?,?)",
                (cid, pid, name, url, market, json.dumps(platforms), brief.approval),
            )
            from .applications import require_approval

            require_approval(db, cid, brief.application_required)
        except IntegrityError as exc:
            raise HTTPException(409, "This profile already has that campaign.") from exc
    return {"id": cid}


@router.get("/campaigns")
def list_campaigns(pid: str):
    ensure_profile(pid)
    with connection() as db:
        schema(db)
        return [
            campaign(r)
            for r in db.execute(
                "SELECT * FROM reward_campaigns WHERE profile_id=? ORDER BY name COLLATE NOCASE",
                (pid,),
            )
        ]


def get_campaign(pid, cid):
    with connection() as db:
        schema(db)
        r = db.execute(
            "SELECT * FROM reward_campaigns WHERE id=? AND profile_id=?", (cid, pid)
        ).fetchone()
    if not r:
        raise HTTPException(409, "Choose a campaign saved to this profile.")
    return campaign(r)


def link_for_delivery(brief, platform, options, export_id, target, approvals):
    if not brief or platform in {"drive", "dropbox"}:
        return ""
    platform = "instagram" if platform.startswith("instagram") else platform
    from .applications import check

    check(brief["id"], target)
    if platform not in brief["platforms"]:
        raise HTTPException(
            422,
            f"{platform} is outside the campaign. Schedule this destination separately.",
        )
    if platform == "youtube" and options.get("privacy") != "public":
        raise HTTPException(422, "Reward campaigns require a public YouTube post.")
    if brief["approval"] and f"{brief['id']}/{export_id}/{target}" not in approvals:
        raise HTTPException(
            422, "Record the campaign team's draft approval for this export and destination first."
        )
    return brief["id"]


def post_link(platform, url):
    u = split_link(url)
    host, path = u.hostname.removeprefix("www.").removeprefix("m."), u.path.rstrip("/")
    if platform == "youtube":
        ident = (
            parse_qs(u.query).get("v", [""])[0]
            if host == "youtube.com" and path == "/watch"
            else path.removeprefix("/shorts/")
            if host == "youtube.com" and path.startswith("/shorts/")
            else path.lstrip("/")
            if host == "youtu.be"
            else ""
        )
        if re.fullmatch(r"[a-zA-Z0-9_-]{11}", ident):
            return "https://www.youtube.com/watch?v=" + ident
    candidates = {
        "instagram": ({"instagram.com"}, r"/(?:p|reel|reels)/[\w-]+"),
        "tiktok": ({"tiktok.com"}, r"/@[\w.-]+/video/\d+"),
        "x": ({"x.com", "twitter.com"}, r"/\w+/status/\d+"),
        "facebook": ({"facebook.com"}, r"/(?:reel/\d+|[\w.-]+/(?:videos|posts)/[\w.-]+)"),
    }
    expected = candidates.get("instagram" if platform.startswith("instagram") else platform)
    if expected and host in expected[0] and re.fullmatch(expected[1], path):
        return (
            "https://"
            + ("x.com" if host == "twitter.com" else host)
            + path.replace("/reels/", "/reel/")
        )
    raise HTTPException(
        422, "Paste the public link to the individual video on the destination platform."
    )


def receipt_rows(pid, delivery_id=None):
    ensure_profile(pid)
    with connection() as db:
        schema(db)
        from .applications import schema as app_schema

        app_schema(db)
        sql = """SELECT d.id,d.platform,d.status,d.label,d.url,d.due,d.payload,
                 c.name,c.url AS campaign_url,
                 c.market,s.url AS recorded_url,s.recorded_at
                 FROM studio_deliveries d JOIN reward_campaigns c
                 ON c.id=json_extract(d.payload,'$.reward_id') AND c.profile_id=d.profile_id
                 LEFT JOIN reward_receipts s ON s.delivery_id=d.id WHERE d.profile_id=?"""
        args = [pid]
        if delivery_id:
            sql += " AND d.id=?"
            args.append(delivery_id)
        rows = db.execute(sql + " ORDER BY d.due DESC,d.rowid DESC", args)
        result = []
        for r in rows:
            link = r["recorded_url"]
            metadata = json.loads(r["payload"])["metadata"]
            eligible = r["status"] == "published" or (
                r["status"] == "uploaded"
                and r["platform"] == "youtube"
                and metadata.get("privacy") == "public"
            )
            if (
                not link
                and r["url"]
                and (
                    eligible
                    or db.execute(
                        (
                            "SELECT 1 FROM campaign_publications WHERE delivery=? AND "
                            "basis='confirmed'"
                        ),
                        (r["id"],),
                    ).fetchone()
                )
            ):
                with suppress(HTTPException):
                    link = post_link(r["platform"], r["url"])
            result.append(
                {
                    k: r[k]
                    for k in (
                        "id",
                        "platform",
                        "label",
                        "status",
                        "name",
                        "market",
                        "campaign_url",
                        "due",
                        "recorded_at",
                    )
                }
                | {"post_url": link or "", "title": metadata["title"]}
            )
        return result


@router.get("/posts")
def list_posts(pid: str):
    return receipt_rows(pid)


class Submission(BaseModel):
    url: str = Field(min_length=8, max_length=1800)


@router.post("/posts/{did}/submitted")
def submitted(pid: str, did: str, body: Submission):
    rows = receipt_rows(pid, did)
    if not rows:
        raise HTTPException(404, "Campaign delivery not found.")
    row = rows[0]
    if row["status"] in {
        "queued",
        "sending",
        "cancelled",
        "archived",
        "missed_slot",
        "approval_hold",
    }:
        raise HTTPException(409, "Publish the post and complete the marketplace submission first.")
    url = post_link(row["platform"], body.url)
    if row["post_url"] and row["post_url"] != url:
        raise HTTPException(409, "Use the public URL for this delivery.")
    with connection() as db:
        try:
            db.execute(
                """INSERT INTO reward_receipts VALUES(?,?,?,?)
                ON CONFLICT(delivery_id) DO NOTHING""",
                (did, row["market"], url, datetime.now(UTC).isoformat()),
            )
            saved = db.execute(
                "SELECT url FROM reward_receipts WHERE delivery_id=?", (did,)
            ).fetchone()
            if not saved or saved[0] != url:
                raise HTTPException(
                    409, "A different public link was already recorded for this delivery."
                )
        except IntegrityError as exc:
            raise HTTPException(
                409, "This public post is already recorded on this marketplace."
            ) from exc
    return {"recorded": True}
