"""Local brand identities and delivery destinations. Profiles never require a login."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from ..db import connection
from ..db.models import new_id

router = APIRouter(prefix="/api/studio", tags=["local profiles"])
PLATFORMS = {"youtube", "instagram", "facebook", "tiktok", "x", "reddit", "threads", "bluesky"}


class Identity(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    handles: dict[str, str] = Field(default_factory=dict)
    hashtags: str = Field(default="", max_length=500)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if not value.strip():
            raise ValueError("Enter a profile name")
        return value.strip()

    @field_validator("handles")
    @classmethod
    def valid_handles(cls, values):
        handles = {}
        for platform, raw in values.items():
            handle = raw.strip().removeprefix("u/").lstrip("@")
            if platform not in PLATFORMS or (
                handle and not re.fullmatch(r"[\w.\-]{1,100}", handle)
            ):
                raise ValueError("Enter a platform username without a URL or spaces")
            if handle:
                handles[platform] = handle
        return handles


def profile_record(row):
    return {**dict(row), "handles": json.loads(row["handles"]), "active": bool(row["active"])}


def ensure_profile(profile_id: str) -> dict:
    with connection() as db:
        row = db.execute("SELECT * FROM studio_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Profile no longer exists")
    return profile_record(row)


def active_profile() -> str:
    with connection() as db:
        return db.execute("SELECT id FROM studio_profiles WHERE active=1").fetchone()[0]


@router.get("/profiles")
def profiles():
    with connection() as db:
        return [
            profile_record(r) for r in db.execute("SELECT * FROM studio_profiles ORDER BY rowid")
        ]


@router.post("/profiles", status_code=201)
def create_profile(body: Identity):
    pid = new_id()
    with connection() as db:
        db.execute(
            "INSERT INTO studio_profiles(id,name,handles,hashtags) VALUES(?,?,?,?)",
            (pid, body.name, json.dumps(body.handles), body.hashtags),
        )
    return ensure_profile(pid)


@router.put("/profiles/{pid}")
def edit_profile(pid: str, body: Identity):
    ensure_profile(pid)
    with connection() as db:
        db.execute(
            "UPDATE studio_profiles SET name=?,handles=?,hashtags=? WHERE id=?",
            (body.name, json.dumps(body.handles), body.hashtags, pid),
        )
    return ensure_profile(pid)


@router.post("/profiles/{pid}/activate")
def activate(pid: str):
    ensure_profile(pid)
    with connection() as db:
        db.execute("UPDATE studio_profiles SET active=0 WHERE active=1")
        db.execute("UPDATE studio_profiles SET active=1 WHERE id=?", (pid,))
    return ensure_profile(pid)


@router.get("/profiles/{pid}/destinations")
def destinations(pid: str):
    from . import direct, google, social

    ensure_profile(pid)
    result = []
    for item in google.list_connections(pid):
        result.append(
            {
                "id": item["id"],
                "platform": item["service"],
                "label": item["label"],
                "external": item["remote_id"],
                "connector": "google",
            }
        )
    for item in social.bound_channels(pid):
        result.append(
            {
                "id": item["id"],
                "platform": item["platform"],
                "label": item["name"],
                "external": item["id"],
                "connector": "postiz",
            }
        )
    result.extend(direct.destinations(pid))
    return [
        {**item, "profile_id": pid, "key": f"{pid}:{item['connector']}:{item['id']}"}
        for item in result
    ]
