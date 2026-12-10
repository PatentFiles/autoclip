"""CPU editing and account-owned desktop execution with renewable, scoped leases.

A desktop gets only signed URLs for a job belonging to its signed-in account.
No service-role key, database password or other customer's data leaves the API.
Expired renders fail safely and require an explicit new request; we never rerun
an old signed-output job while a disconnected process might still be writing it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import pricing, providers, store

EDITING = frozenset({"runpod-clip", "runpod-podcast", "runpod-music"})
GENERATION = frozenset({"runpod-video", "runpod-scene", "higgsfield-video", "higgsfield-edit"})
LEASE_SECONDS = 300


def backend() -> str:
    value = os.getenv("AUTOCLIP_EDITING_BACKEND", "cpu")
    if value not in {"cpu", "runpod"}:
        raise ValueError("AUTOCLIP_EDITING_BACKEND must be cpu or runpod.")
    return value


def generation_enabled() -> bool:
    return os.getenv("AUTOCLIP_ENABLE_GENERATION") == "1"


def cpu_token_configured() -> bool:
    value = os.getenv("AUTOCLIP_CPU_WORKER_TOKEN", "")
    return 32 <= len(value) <= 256 and value.isascii() and not any(c.isspace() for c in value)


def is_cpu_token(value: str) -> bool:
    expected = os.getenv("AUTOCLIP_CPU_WORKER_TOKEN", "")
    return cpu_token_configured() and hmac.compare_digest(value.encode(), expected.encode())


def cpu_enabled() -> bool:
    return (
        backend() == "cpu"
        and os.getenv("AUTOCLIP_CPU_WORKER_ENABLED") == "1"
        and cpu_token_configured()
    )


def cloud_available(capability: str) -> bool:
    """Readiness configuration and measured cost both gate paid CPU operations."""
    return capability in EDITING and cpu_enabled() and pricing.cost_guard(capability)


def device(db, uid, device_id, *, lock=False, online=False):
    row = db.execute(
        "select * from autoclip_private.compute_devices where id=%s and user_id=%s "
        "and revoked_at is null" + (" for update" if lock else ""),
        (device_id, uid),
    ).fetchone()
    if not row:
        raise HTTPException(404, "The linked computer was not found in your account.")
    if online and (datetime.now(UTC) - row["last_seen_at"]).total_seconds() > 90:
        raise HTTPException(409, "Open AutoClip on the selected computer before processing.")
    return row


class Selection(BaseModel):
    compute_target: Literal["cloud", "local"] = "cloud"
    device_id: UUID | None = None
    hardware: Literal["auto", "cpu", "gpu"] = "auto"


def selection(db, uid, compute_target="cloud", device_id=None, hardware="auto") -> dict:
    if (compute_target == "local") != (device_id is not None):
        raise HTTPException(
            422, "Local processing requires a linked computer; cloud processing does not."
        )
    try:
        clean = Selection(compute_target=compute_target, device_id=device_id, hardware=hardware)
    except ValueError as exc:
        raise HTTPException(
            422, "Choose cloud processing or one of your linked computers."
        ) from exc
    if compute_target == "local":
        local = device(db, uid, clean.device_id, online=True)
        if local["hardware"].get("cpu_available") is not True:
            raise HTTPException(409, "Install FFmpeg on the selected computer before processing.")
        if hardware == "gpu" and local["hardware"].get("gpu_available") is not True:
            raise HTTPException(
                409, "This computer has no verified GPU encoder. Choose CPU or Automatic."
            )
    return clean.model_dump()


class DeviceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID | None = None
    name: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=40)
    hardware: dict = Field(default_factory=dict, max_length=30)
    rotate_token: bool = False


class Lease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=32, max_length=128)


class Completion(Lease):
    result: dict


class Failure(Lease):
    error: str = Field(default="Media processing failed.", max_length=500)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _lease(db, jid, token, *, uid=None, device_id=None, cloud_only=False):
    # Always acquire account before job, matching reserve and settle lock order.
    owner = db.execute("select user_id from public.autoclip_jobs where id=%s", (jid,)).fetchone()
    if not owner or (uid is not None and owner["user_id"] != uid):
        raise HTTPException(404, "Processing job not found.")
    store.account(db, owner["user_id"], True)
    row = db.execute("select * from public.autoclip_jobs where id=%s for update", (jid,)).fetchone()
    if cloud_only and (
        row["capability"] not in EDITING
        or row["payload"].get("compute_target", "cloud") != "cloud"
        or row["payload"].get("_editing_backend") != "cpu"
    ):
        raise HTTPException(404, "CPU processing job not found.")
    if device_id is not None:
        device(db, uid, device_id)
        if row["payload"].get("compute_target") != "local" or row["payload"].get(
            "device_id"
        ) != str(device_id):
            raise HTTPException(404, "Processing job not found on this computer.")
    if not row.get("compute_lease_hash") or not hmac.compare_digest(
        row["compute_lease_hash"], _hash(token)
    ):
        raise HTTPException(409, "This processing lease is no longer valid.")
    if row["status"] not in {"completed", "failed"} and (
        row["status"] != "running"
        or not row["compute_lease_until"]
        or row["compute_lease_until"] <= datetime.now(UTC)
    ):
        raise HTTPException(409, "The processing lease expired. Submit a new render.")
    return row


def heartbeat(jid, token, *, uid=None, device_id=None, cloud_only=False):
    with store.connection() as db:
        row = _lease(db, jid, token, uid=uid, device_id=device_id, cloud_only=cloud_only)
        if row["status"] == "running":
            db.execute(
                "update public.autoclip_jobs set compute_lease_until=now()+interval '5 minutes',"
                "updated_at=now() where id=%s",
                (jid,),
            )
            if device_id:
                db.execute(
                    "update autoclip_private.compute_devices set last_seen_at=now() "
                    "where id=%s and user_id=%s",
                    (device_id, uid),
                )
    return {"status": row["status"], "lease_seconds": LEASE_SECONDS}


def finish(jid, token, *, result=None, error=None, uid=None, device_id=None, cloud_only=False):
    with store.connection() as db:
        row = _lease(db, jid, token, uid=uid, device_id=device_id, cloud_only=cloud_only)
        if row["status"] in {"completed", "failed"}:
            return store.public_job(row)
        if error is not None:
            # Do not persist native exception strings: they can contain signed media URLs.
            settled = store.settle(
                db,
                jid,
                False,
                error=(
                    "Media processing failed on the selected worker. "
                    "Check the source files and retry."
                ),
            )
        else:
            try:
                verified = providers.validate_worker_result(row, result)
            except (providers.Rejected, ValueError, TypeError, KeyError) as exc:
                raise HTTPException(
                    422, "The worker output did not match the approved edit."
                ) from exc
            paths = list(
                dict.fromkeys([verified["path"], *[c["path"] for c in verified.get("clips", [])]])
            )
            n = db.execute(
                "select count(distinct name) as n from storage.objects where "
                "bucket_id='autoclip-media' and name=any(%s)",
                (paths,),
            ).fetchone()["n"]
            if n != len(paths):
                raise HTTPException(409, "The rendered files have not finished uploading.")
            settled = store.settle(db, jid, True, result=verified)
        return store.public_job(settled)


def expire_leases(uid=None, *, cloud_only=False):
    with store.connection() as db:
        rows = db.execute(
            "select id,user_id from public.autoclip_jobs where status='running' and "
            "compute_lease_hash is not null "
            "and compute_lease_until<now()"
            + (" and user_id=%s" if uid else "")
            + (
                " and coalesce(payload->>'compute_target','cloud')='cloud' "
                "and payload->>'_editing_backend'='cpu'"
                if cloud_only
                else ""
            )
            + " limit 30",
            (uid,) if uid else (),
        ).fetchall()
    for item in rows:
        with store.connection() as db:
            store.account(db, item["user_id"], True)
            row = db.execute(
                "select id from public.autoclip_jobs where id=%s and status='running' "
                "and compute_lease_until<now() for update",
                (item["id"],),
            ).fetchone()
            if row:
                store.settle(
                    db,
                    row["id"],
                    False,
                    error=(
                        "The processing worker disconnected. Submit a new render; "
                        "reserved credits were released."
                    ),
                )


def claim(*, uid=None, device_id=None):
    expire_leases(uid, cloud_only=uid is None)
    token = secrets.token_urlsafe(32)
    with store.connection() as db:
        if uid is not None:
            store.require_plan(store.account(db, uid, True))
            device(db, uid, device_id, lock=True)
            db.execute(
                "update autoclip_private.compute_devices set last_seen_at=now() where "
                "id=%s and user_id=%s",
                (device_id, uid),
            )
            busy = db.execute(
                "select 1 from public.autoclip_jobs where user_id=%s and status='running' "
                "and payload->>'device_id'=%s and compute_lease_until>now()",
                (uid, str(device_id)),
            ).fetchone()
            if busy:
                return None
            where = "user_id=%s and payload->>'compute_target'='local' and payload->>'device_id'=%s"
            params = (uid, str(device_id))
        else:
            where = (
                "coalesce(payload->>'compute_target','cloud')='cloud' "
                "and payload->>'_editing_backend'='cpu'"
            )
            params = ()
        row = db.execute(
            "select * from public.autoclip_jobs where status='queued' and capability in "
            "('runpod-clip','runpod-podcast','runpod-music') and "
            + where
            + " order by created_at limit 1 for update skip locked",
            params,
        ).fetchone()
        if not row:
            return None
        db.execute(
            "update public.autoclip_jobs set "
            "status='running',compute_lease_hash=%s,compute_lease_until=now()+interval "
            "'5 minutes',"
            "updated_at=now() where id=%s",
            (_hash(token), row["id"]),
        )
    if uid is None:
        with store.connection() as db:
            current = store.account(db, row["user_id"])
        try:
            store.require_plan(current)
        except HTTPException:
            finish(row["id"], token, error="Subscription changed before processing started.")
            return None
    try:
        manifest = providers.worker_input(row)
    except Exception as exc:
        finish(row["id"], token, error="Input preparation failed.", uid=uid, device_id=device_id)
        raise HTTPException(503, "The source files could not be prepared for processing.") from exc
    return {
        "job_id": str(row["id"]),
        "lease_token": token,
        "input": manifest,
        "lease_seconds": LEASE_SECONDS,
    }


def build_router(user_dependency):
    router = APIRouter(prefix="/v1/compute", tags=["processing"])
    auth = Depends(user_dependency)

    device_bearer = HTTPBearer(
        scheme_name="DesktopWorkerToken",
        description="A scoped desktop token issued by account-authorized device registration.",
    )

    def worker_identity(
        device_id: UUID, credential: HTTPAuthorizationCredentials = Depends(device_bearer)
    ):
        token = credential.credentials
        if not token.startswith("acdevice_") or len(token) > 128:
            raise HTTPException(401, "Connect this computer to your account again.")
        with store.connection() as db:
            row = db.execute(
                "select user_id,worker_token_hash,worker_token_expires_at from "
                "autoclip_private.compute_devices where id=%s and revoked_at is null",
                (device_id,),
            ).fetchone()
        if (
            not row
            or not row["worker_token_hash"]
            or not row["worker_token_expires_at"]
            or row["worker_token_expires_at"] <= datetime.now(UTC)
            or not hmac.compare_digest(row["worker_token_hash"], _hash(token))
        ):
            raise HTTPException(
                401, "The computer connection expired or was removed. Connect again."
            )
        return row["user_id"]

    worker_auth = Depends(worker_identity)

    @router.get("")
    def status(uid: UUID = auth):
        with store.connection() as db:
            rows = db.execute(
                "select id,name,platform,hardware,last_seen_at from "
                "autoclip_private.compute_devices where user_id=%s and revoked_at is "
                "null order by name",
                (uid,),
            ).fetchall()
        return {
            "cloud": {
                "available": any(cloud_available(k) for k in EDITING)
                if backend() == "cpu"
                else bool(os.getenv("RUNPOD_API_KEY")),
                "backend": backend(),
            },
            "generation_enabled": generation_enabled(),
            "devices": [
                {**r, "online": (datetime.now(UTC) - r["last_seen_at"]).total_seconds() <= 90}
                for r in rows
            ],
        }

    @router.post("/devices")
    def register(data: DeviceRegistration, uid: UUID = auth):
        if len(json.dumps(data.hardware).encode()) > 16_384:
            raise HTTPException(422, "Hardware information is too large.")
        identifier = data.id or uuid4()
        worker_token = None
        expires_at = None
        with store.connection() as db:
            store.account(db, uid, True)
            existing = (
                db.execute(
                    "select user_id,revoked_at from autoclip_private.compute_devices where id=%s",
                    (identifier,),
                ).fetchone()
                if data.id
                else None
            )
            if existing:
                if existing["user_id"] != uid or existing["revoked_at"]:
                    raise HTTPException(404, "The linked computer was not found in your account.")
                db.execute(
                    "update autoclip_private.compute_devices set "
                    "name=%s,platform=%s,hardware=%s,last_seen_at=now() where id=%s and "
                    "user_id=%s",
                    (data.name, data.platform, Jsonb(data.hardware), identifier, uid),
                )
            else:
                count = db.execute(
                    "select count(*) as n from autoclip_private.compute_devices where "
                    "user_id=%s and revoked_at is null",
                    (uid,),
                ).fetchone()["n"]
                if count >= 10:
                    raise HTTPException(
                        429, "Remove an unused linked computer before adding another."
                    )
                inserted = db.execute(
                    "insert into "
                    "autoclip_private.compute_devices(id,user_id,name,platform,hardware) "
                    "values(%s,%s,%s,%s,%s) on conflict(id) do nothing returning id",
                    (identifier, uid, data.name, data.platform, Jsonb(data.hardware)),
                ).fetchone()
                if not inserted:
                    raise HTTPException(404, "The linked computer was not found in your account.")
            if not existing or data.rotate_token:
                worker_token = "acdevice_" + secrets.token_urlsafe(32)
                expires_at = datetime.now(UTC) + timedelta(days=30)
                db.execute(
                    "update autoclip_private.compute_devices set worker_token_hash=%s,"
                    "worker_token_expires_at=%s where id=%s and user_id=%s",
                    (_hash(worker_token), expires_at, identifier, uid),
                )
        return {
            "device_id": identifier,
            **({"worker_token": worker_token, "expires_at": expires_at} if worker_token else {}),
        }

    @router.delete("/devices/{device_id}")
    def revoke(device_id: UUID, uid: UUID = auth):
        with store.connection() as db:
            device(db, uid, device_id)
            db.execute(
                "update autoclip_private.compute_devices set revoked_at=now() where "
                "id=%s and user_id=%s",
                (device_id, uid),
            )
        return {"removed": True}

    @router.post("/devices/{device_id}/ping")
    def ping(device_id: UUID, uid: UUID = worker_auth):
        with store.connection() as db:
            device(db, uid, device_id)
            db.execute(
                "update autoclip_private.compute_devices set last_seen_at=now() "
                "where id=%s and user_id=%s",
                (device_id, uid),
            )
        return {"connected": True}

    @router.post("/devices/{device_id}/claim")
    def device_claim(device_id: UUID, uid: UUID = worker_auth):
        return claim(uid=uid, device_id=device_id) or {"job": None}

    @router.post("/devices/{device_id}/jobs/{jid}/heartbeat")
    def device_heartbeat(device_id: UUID, jid: UUID, data: Lease, uid: UUID = worker_auth):
        return heartbeat(jid, data.lease_token, uid=uid, device_id=device_id)

    @router.post("/devices/{device_id}/jobs/{jid}/complete")
    def complete(device_id: UUID, jid: UUID, data: Completion, uid: UUID = worker_auth):
        return finish(jid, data.lease_token, result=data.result, uid=uid, device_id=device_id)

    @router.post("/devices/{device_id}/jobs/{jid}/fail")
    def fail(device_id: UUID, jid: UUID, data: Failure, uid: UUID = worker_auth):
        return finish(jid, data.lease_token, error=data.error, uid=uid, device_id=device_id)

    return router


def build_internal_router():
    """The media worker can claim CPU edits, not read accounts or operate desktops.

    The API alone owns database access, object signing, billing and settlement.
    The dedicated token is separate from every Supabase and account credential.
    """
    router = APIRouter(prefix="/internal/compute", tags=["CPU worker"])
    bearer = HTTPBearer(scheme_name="CloudWorkerToken", description="Dedicated CPU worker token.")

    def authenticate(token: HTTPAuthorizationCredentials = Depends(bearer)):
        if not is_cpu_token(token.credentials):
            raise HTTPException(401, "CPU worker authentication failed.")
        if not cpu_enabled():
            raise HTTPException(503, "CPU processing is disabled.")

    router.dependencies.append(Depends(authenticate))

    @router.post("/ping")
    def ping():
        return {"ready": True, "backend": "cpu"}

    @router.post("/claim")
    def cpu_claim():
        return claim() or {"job": None}

    @router.post("/jobs/{jid}/heartbeat")
    def cpu_heartbeat(jid: UUID, data: Lease):
        return heartbeat(jid, data.lease_token, cloud_only=True)

    @router.post("/jobs/{jid}/complete")
    def cpu_complete(jid: UUID, data: Completion):
        return finish(jid, data.lease_token, result=data.result, cloud_only=True)

    @router.post("/jobs/{jid}/fail")
    def cpu_fail(jid: UUID, data: Failure):
        return finish(jid, data.lease_token, error=data.error, cloud_only=True)

    return router
