"""Tenant-owned production media, operator music catalog and immutable mix selection."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import PurePosixPath
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import gateway, music, store
from .core import live_tier

KINDS = ("intro", "outro", "music")
MEDIA = {".mp4", ".mov", ".mkv", ".webm", ".m4a", ".mp3", ".wav", ".aac", ".flac", ".aiff"}
LIMITS = {"music": 256 << 20, "intro": 128 << 20, "outro": 128 << 20}


class Media(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["music", "intro", "outro"]
    path: str = Field(max_length=250)
    name: str = Field(min_length=1, max_length=140)
    shared: bool = False
    profile_id: UUID | None = None


class Mix(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intro: UUID | None = None
    outro: UUID | None = None
    music: UUID | str | None = None
    gain_db: float = Field(default=-24, ge=-45, le=-12, allow_inf_nan=False)


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mix: Mix
    make_default: bool = False


def administrator(uid):
    return str(uid) in {
        v.strip().lower() for v in os.getenv("AUTOCLIP_CATALOG_ADMIN_IDS", "").split(",")
    }


def row_for(db, uid, aid):
    r = db.execute(
        """select id,kind,name,path,size_bytes,shared from autoclip_private.production_assets
        where id=%s and (user_id=%s or (shared and kind='music'))""",
        (aid, uid),
    ).fetchone()
    if not r:
        raise HTTPException(404, "Production media is unavailable.")
    return r


def safe_upload_path(path, uid):
    parts = path.split("/")
    if len(parts) != 3 or parts[:2] != [str(uid), "uploads"]:
        return False
    file = PurePosixPath(parts[2])
    try:
        return file.suffix in MEDIA and str(UUID(file.stem)) == file.stem
    except ValueError:
        return False


def resolve(db, uid, mix):
    result = {"gain_db": mix.gain_db}
    for kind in KINDS:
        aid = getattr(mix, kind)
        if aid is None:
            continue
        if kind == "music" and str(aid) in music.BEDS:
            tier = live_tier(
                store.account(db, uid),
                __import__("datetime").datetime.now(__import__("datetime").UTC),
            )
            if not music.included(tier):
                raise HTTPException(403, "The included music library requires Pro or higher.")
            result[kind] = {"builtin_id": str(aid)}
            continue
        try:
            aid = UUID(str(aid))
        except ValueError as exc:
            raise HTTPException(422, "Invalid production media selection.") from exc
        r = row_for(db, uid, aid)
        if r["kind"] != kind:
            raise HTTPException(422, "Choose media from the matching production category.")
        result[kind] = {"path": r["path"], "size_bytes": r["size_bytes"]}
    return result


def snapshot(db, uid, preset_id):
    if preset_id is None:
        return None
    item = db.execute(
        "select mix from autoclip_private.production_presets where id=%s and user_id=%s",
        (preset_id, uid),
    ).fetchone()
    if not item:
        raise HTTPException(404, "That production preset is unavailable.")
    return resolve(db, uid, Mix.model_validate(item["mix"]))


def worker_manifest(item, signer):
    """The worker receives read-only, time-limited URLs for this job's exact assets."""
    if not item:
        return None
    return {
        "gain_db": item["gain_db"],
        **{
            k: (
                {"builtin_id": item[k]["builtin_id"]}
                if "builtin_id" in item[k]
                else {
                    "url": signer(item[k]["path"], ttl=7200)[0],
                    "size_bytes": item[k]["size_bytes"],
                }
            )
            for k in KINDS
            if k in item
        },
    }


def build_router(user_dependency):
    router = APIRouter(prefix="/v1/production")
    uid_dep = Depends(user_dependency)

    @router.get("")
    def library(profile_id: UUID | None = None, uid: UUID = uid_dep):
        with store.connection() as db:
            row = store.account(db, uid)
            tier = store.require_plan(row)
            if profile_id:
                owned = db.execute(
                    "select 1 from public.autoclip_profiles where id=%s and user_id=%s",
                    (profile_id, uid),
                ).fetchone()
                if not owned:
                    raise HTTPException(404, "Artist profile not found.")
            rows = db.execute(
                """select id,kind,name,shared,profile_id from autoclip_private.production_assets
                where ((user_id=%s and (%s::uuid is null or profile_id=%s or profile_id is null))
                  or (shared and kind='music')) order by lower(name),id""",
                (uid, profile_id, profile_id),
            ).fetchall()
            rows = [*rows, *music.listings(tier)]
            default = db.execute(
                """select id,mix from autoclip_private.production_presets
                where user_id=%s and is_default""",
                (uid,),
            ).fetchone()
        return {
            "assets": rows,
            "default": default,
            "can_share": administrator(uid),
            "included_music": music.included(tier),
        }

    @router.post("/assets", status_code=201)
    def register(data: Media, uid: UUID = uid_dep):
        if not data.name.strip() or not safe_upload_path(data.path, uid):
            raise HTTPException(422, "Choose a media file you uploaded on this account.")
        if data.shared and (data.kind != "music" or not administrator(uid)):
            raise HTTPException(403, "Only catalog administrators can share backing tracks.")
        with store.connection() as db:
            store.require_plan(store.account(db, uid, True))
            if (
                data.profile_id
                and not db.execute(
                    "select 1 from public.autoclip_profiles where id=%s and user_id=%s",
                    (data.profile_id, uid),
                ).fetchone()
            ):
                raise HTTPException(404, "Artist profile was not found.")
            obj = db.execute(
                """select metadata from storage.objects where bucket_id='autoclip-media'
                                and name=%s""",
                (data.path,),
            ).fetchone()
            size = (obj or {}).get("metadata", {}).get("size")
            if not str(size).isdigit() or not 0 < int(size) <= LIMITS[data.kind]:
                raise HTTPException(
                    422, "Upload a backing track up to 256 MiB or an intro or outro up to 128 MiB."
                )
            existing = db.execute(
                """select id,kind,name,shared from autoclip_private.production_assets
                where path=%s and user_id=%s""",
                (data.path, uid),
            ).fetchone()
            if existing:
                if (existing["kind"], existing["name"], existing["shared"]) != (
                    data.kind,
                    data.name.strip(),
                    data.shared,
                ):
                    raise HTTPException(
                        409, "This file is already registered with different settings."
                    )
                return existing
            return db.execute(
                (
                    "insert into autoclip_private.production_assets"
                    "(user_id,kind,name,path,size_bytes,shared,profile_id) "
                    "values(%s,%s,%s,%s,%s,%s,%s) returning id,kind,name,shared,profile_id"
                ),
                (
                    uid,
                    data.kind,
                    data.name.strip(),
                    data.path,
                    int(size),
                    data.shared,
                    data.profile_id,
                ),
            ).fetchone()

    @router.get("/assets/{asset_id}/preview")
    def preview(asset_id: UUID, uid: UUID = uid_dep):
        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            asset = row_for(db, uid, asset_id)
        return {"url": gateway.signed(asset["path"], ttl=600)[0]}

    @router.post("/presets")
    def preset(data: Preset, uid: UUID = uid_dep):
        mix = data.mix.model_dump(mode="json")
        signature = hashlib.sha256(json.dumps(mix, sort_keys=True).encode()).hexdigest()
        with store.connection() as db:
            store.require_plan(store.account(db, uid, True))
            resolve(db, uid, data.mix)
            if data.make_default:
                db.execute(
                    (
                        "update autoclip_private.production_presets set is_default=false "
                        "where user_id=%s and is_default"
                    ),
                    (uid,),
                )
            item = db.execute(
                (
                    "insert into autoclip_private.production_presets(user_id,signature,mi"
                    "x,is_default) values(%s,%s,%s,%s)\n                on "
                    "conflict(user_id,signature) do update set "
                    "is_default=autoclip_private.production_presets.is_default or "
                    "excluded.is_default\n                returning id,mix,is_default"
                ),
                (uid, signature, Jsonb(mix), data.make_default),
            ).fetchone()
        return item

    return router
