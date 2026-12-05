"""Local campaign applications and submission reminders for confirmed public posts."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..db import connection
from . import rewards, studio

router = APIRouter(prefix="/api/studio/profiles/{pid}/rewards", tags=["campaign applications"])


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS campaign_requirements(
        campaign TEXT PRIMARY KEY REFERENCES reward_campaigns(id) ON DELETE CASCADE,
        required INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS campaign_applications(
        campaign TEXT REFERENCES reward_campaigns(id) ON DELETE CASCADE,
        target TEXT NOT NULL, status TEXT NOT NULL, answers TEXT NOT NULL,
        updated TEXT NOT NULL, PRIMARY KEY(campaign,target))""")
    db.execute("""CREATE TABLE IF NOT EXISTS campaign_publications(
        delivery TEXT PRIMARY KEY REFERENCES studio_deliveries(id) ON DELETE CASCADE,
        at TEXT NOT NULL, basis TEXT NOT NULL)""")


def require_approval(db, campaign, required):
    schema(db)
    db.execute(
        "INSERT OR REPLACE INTO campaign_requirements VALUES(?,?)", (campaign, int(required))
    )


def check(cid, target):
    with connection() as db:
        schema(db)
        row = db.execute(
            """SELECT r.required,a.status FROM campaign_requirements r
            LEFT JOIN campaign_applications a ON a.campaign=r.campaign AND a.target=?
            WHERE r.campaign=?""",
            (target, cid),
        ).fetchone()
    if row and row["required"] and row["status"] != "approved":
        raise HTTPException(
            409, "Record marketplace application approval for this publishing account in Campaigns."
        )


@router.get("/campaigns/{cid}/applications")
def list_apps(pid: str, cid: str):
    brief = rewards.get_campaign(pid, cid)
    with connection() as db:
        schema(db)
        req = db.execute(
            "SELECT required FROM campaign_requirements WHERE campaign=?", (cid,)
        ).fetchone()
        apps = list(
            map(
                dict,
                db.execute(
                    (
                        "SELECT target,status,answers,updated FROM campaign_applications WHERE "
                        "campaign=?"
                    ),
                    (cid,),
                ),
            )
        )
    choices = []
    for profile in studio.profiles():
        for d in studio.destinations(profile["id"]):
            platform = "instagram" if d["platform"].startswith("instagram") else d["platform"]
            if platform in brief["platforms"]:
                choices.append(
                    {"key": d["key"], "label": f"{profile['name']} · {platform} · {d['label']}"}
                )
    return {"required": bool(req and req[0]), "applications": apps, "destinations": choices}


class Requirement(BaseModel):
    required: bool


@router.put("/campaigns/{cid}/requirement")
def set_requirement(pid: str, cid: str, body: Requirement):
    rewards.get_campaign(pid, cid)
    with connection() as db:
        require_approval(db, cid, body.required)
    return {"required": body.required}


class Application(BaseModel):
    target: str = Field(min_length=1, max_length=500)
    status: Literal["draft", "applied", "approved", "declined"]
    answers: str = Field(default="", max_length=12000)


@router.put("/campaigns/{cid}/applications")
def save_application(pid: str, cid: str, body: Application):
    current = list_apps(pid, cid)
    known = {d["key"] for d in current["destinations"]}
    if body.target not in known:
        raise HTTPException(422, "Choose a connected publishing account allowed by this campaign.")
    with connection() as db:
        db.execute(
            """INSERT INTO campaign_applications VALUES(?,?,?,?,?)
            ON CONFLICT(campaign,target) DO UPDATE SET status=excluded.status,
            answers=excluded.answers,updated=excluded.updated""",
            (cid, body.target, body.status, body.answers.strip(), datetime.now(UTC).isoformat()),
        )
    return {"saved": True}


def observe(db, delivery_id, when):
    schema(db)
    db.execute(
        "INSERT OR IGNORE INTO campaign_publications VALUES(?,?,'observed')",
        (delivery_id, when.astimezone(UTC).isoformat()),
    )


class Publication(BaseModel):
    at: datetime
    url: str = Field(min_length=8, max_length=1800)


@router.put("/posts/{did}/publication")
def publication(pid: str, did: str, body: Publication):
    posts = rewards.receipt_rows(pid, did)
    if not posts:
        raise HTTPException(404, "Campaign delivery not found.")
    p = posts[0]
    if p["recorded_at"] or p["status"] in {
        "approval_hold",
        "queued",
        "sending",
        "cancelled",
        "archived",
        "missed_slot",
    }:
        raise HTTPException(409, "Choose an unsubmitted post that is already public.")
    url = rewards.post_link(p["platform"], body.url)
    if p["post_url"] and p["post_url"] != url:
        raise HTTPException(422, "Use the public link for this delivery.")
    if body.at.tzinfo is None or body.at > datetime.now(UTC) + timedelta(minutes=1):
        raise HTTPException(422, "Choose a publication time in the past with its time zone.")
    with connection() as db:
        schema(db)
        db.execute(
            "INSERT OR REPLACE INTO campaign_publications VALUES(?,?,'confirmed')",
            (did, body.at.astimezone(UTC).isoformat()),
        )
        db.execute("UPDATE studio_deliveries SET url=? WHERE id=?", (url, did))
    return {"saved": True}


@router.get("/deadlines")
def deadlines(pid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        rewards.schema(db)
        schema(db)
        rows = db.execute(
            """SELECT d.id,d.label,c.name,c.market,p.at,p.basis
            FROM studio_deliveries d JOIN campaign_publications p ON p.delivery=d.id
            JOIN reward_campaigns c ON c.id=json_extract(d.payload,'$.reward_id')
            LEFT JOIN reward_receipts r ON r.delivery_id=d.id
            WHERE d.profile_id=? AND c.profile_id=? AND r.delivery_id IS NULL ORDER BY p.at DESC""",
            (pid, pid),
        )
        return [
            dict(row)
            | {
                "deadline": (
                    datetime.fromisoformat(row["at"])
                    + timedelta(minutes=30 if row["market"] == "Content Rewards" else 1440)
                ).isoformat()
            }
            for row in rows
        ]
