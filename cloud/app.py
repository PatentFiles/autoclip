"""Standalone hosted API for the Bolt frontend. Never import the desktop server."""

import json
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import PurePath
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr

from . import (
    billing,
    compute,
    gateway,
    integrations,
    monitoring,
    music_video_api,
    pricing,
    publishing,
    referrals,
    store,
    studio,
    thumbnails,
)
from .core import CAPS, PRODUCTS, SECRET_ENV, Order, envelope, live_tier, quote, rate_configured
from .operations import (
    RequestObservabilityMiddleware,
    check_readiness,
    configure_logging,
    require_deployment_configuration,
)
from .production import build_router
from .security import CloudSecurityMiddleware


@asynccontextmanager
async def production_lifecycle(_app: FastAPI):
    # Uvicorn's actual ASGI lifespan (not an optional manual runbook).
    # Never start a production HTTP listener with missing private secrets,
    # incorrect HTTPS origins or disabled pricing-cost safeguards.
    require_deployment_configuration()
    if os.getenv("AUTOCLIP_ENV") in ("production", "staging"):
        configure_logging("autoclip-api")
    yield


app = FastAPI(title="AutoClip Cloud", version="1.0", lifespan=production_lifecycle)
# Enforce byte limits and request budgets before authentication, parsing or
# external vendor calls. The hosting edge must ALSO enforce shared limits.
app.add_middleware(CloudSecurityMiddleware)


def browser_origins():
    """Exact configured sites plus the two shipped loopback desktop addresses."""
    values = [os.getenv("WEB_ORIGIN", ""), *os.getenv("WEB_ORIGINS", "").split(",")]
    origins = [value.strip().rstrip("/") for value in values if value.strip()]
    if os.getenv("AUTOCLIP_DESKTOP_ENABLED", "1") == "1":
        origins += ["http://127.0.0.1:8000", "http://localhost:8000"]
    return list(dict.fromkeys(origins))


if browser_origins():
    app.add_middleware(
        CORSMiddleware,
        allow_origins=browser_origins(),
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
# This outermost middleware owns correlation IDs; it NEVER logs path queries,
# authorization headers, user IDs, OAuth callback tokens or media ticket URLs.
app.add_middleware(RequestObservabilityMiddleware)
bearer = HTTPBearer()


def user(token: HTTPAuthorizationCredentials = Depends(bearer)):
    if token.credentials.startswith(("acdevice_", "accpu_")) or compute.is_cpu_token(
        token.credentials
    ):
        raise HTTPException(401, "Sign in to use account and project features.")
    return UUID(gateway.identity(token.credentials))


@app.exception_handler(RequestValidationError)
def invalid(_request, error):
    # FastAPI's default error detail includes the submitted value, including invalid secrets.
    return JSONResponse(
        status_code=422, content={"detail": "; ".join(str(e["msg"])[:140] for e in error.errors())}
    )


def available(name, funding):
    cap = CAPS[name]
    if name in compute.GENERATION and not compute.generation_enabled():
        return False
    if name in compute.EDITING and compute.backend() == "cpu":
        return funding == "company" and compute.cloud_available(name)
    if not cap.configured():
        return False
    if funding == "byok":
        return cap.provider != "runpod" and bool(os.getenv("CREDENTIAL_KEK"))
    return bool(os.getenv(SECRET_ENV[cap.provider])) and rate_configured(name)


@app.get("/health")
def health():
    # Liveness: the API process is running. Do not perform network I/O here.
    return {"status": "ok", "service": "autoclip-cloud"}


@app.get("/ready")
def readiness():
    # Readiness: the API has valid deployment configuration and can reach DB.
    # Never ask the payment or GPU providers to perform a paid operation.
    return check_readiness()


@app.get("/v1/catalog")
def get_catalog():
    """Public retail terms, never secret provider prices or keys."""
    return pricing.public_catalog()


@app.get("/v1/account")
def get_account(uid: UUID = Depends(user)):
    with store.connection() as db:
        row = store.account(db, uid)
        keys = db.execute(
            "select provider from autoclip_private.credentials where user_id=%s", (uid,)
        ).fetchall()
        grants = db.execute(
            "select coalesce(sum(credits-reversed),0) as granted_total "
            "from autoclip_private.grants where user_id=%s",
            (uid,),
        ).fetchone()
    return {
        "user_id": uid,
        "tier": live_tier(row, datetime.now(UTC)),
        "paid_until": row["paid_until"],
        "credits_available": row["credits_available"],
        "credits_reserved": row["credits_reserved"],
        # Verified lifetime credits issued including packs and rollover, less reversals.
        "credits_granted_total": max(0, int(grants["granted_total"])),
        "credit_debt": row["credit_debt"],
        # The displayed offer must agree with the verified Stripe grant.
        "offers": pricing.plans() + pricing.packs(),
        "pricing": pricing.public_catalog(),
        "current_allowance": pricing.plan(live_tier(row, datetime.now(UTC))),
        "providers": [k["provider"] for k in keys],
        "capabilities": [
            {
                "id": name,
                "provider": c.provider,
                "company": available(name, "company"),
                "byok": available(name, "byok"),
                "input": c.input,
                "min_seconds": c.minimum,
                "max_seconds": c.maximum,
            }
            for name, c in CAPS.items()
        ],
        "checkout_options": [p for p in PRODUCTS if billing.enabled(p)],
        "has_billing_account": bool(row["stripe_customer"]),
    }


class Key(BaseModel):
    api_key: SecretStr = Field(min_length=8, max_length=4096)


@app.put("/v1/keys/{provider}")
def save_key(provider: str, data: Key, uid: UUID = Depends(user)):
    if provider not in SECRET_ENV or provider == "runpod":
        raise HTTPException(404, "Unsupported provider.")
    if not os.getenv("CREDENTIAL_KEK"):
        raise HTTPException(503, "Credential storage is not configured.")
    secret = data.api_key.get_secret_value().strip()
    if (
        len(secret) < 8
        or not secret.isascii()
        or any(ch.isspace() or not ch.isprintable() for ch in secret)
    ):
        raise HTTPException(422, "Enter a valid provider API key.")
    with store.connection() as db:
        store.require_plan(store.account(db, uid, True))
        blob = envelope(uid, provider, raw=secret)
        db.execute(
            (
                "insert into autoclip_private.credentials(user_id,provider,ciphertext) "
                "values(%s,%s,%s)\n                      on conflict(user_id,provider) do "
                "update set ciphertext=excluded.ciphertext"
            ),
            (uid, provider, blob),
        )
    return {"provider": provider, "saved": True}


@app.delete("/v1/keys/{provider}")
def delete_key(provider: str, uid: UUID = Depends(user)):
    with store.connection() as db:
        db.execute(
            "delete from autoclip_private.credentials where user_id=%s and provider=%s",
            (uid, provider),
        )
    return {"provider": provider, "saved": False}


class Product(BaseModel):
    product: str
    request_id: UUID


@app.post("/v1/checkout")
def checkout(data: Product, uid: UUID = Depends(user)):
    with store.connection() as db:
        return billing.checkout(db, uid, data.product, data.request_id)


@app.post("/v1/billing/portal")
def portal(uid: UUID = Depends(user)):
    with store.connection() as db:
        return billing.portal(db, uid)


@app.post("/v1/billing/webhook")
async def webhook(request: Request):
    raw = await request.body()
    billing.verify_signature(raw, request.headers.get("Stripe-Signature", ""))
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "Invalid signed webhook JSON.") from exc
    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid signed webhook event.")
    event_id = event.get("id")
    event_type = event.get("type")
    if (
        not isinstance(event_id, str)
        or not re.fullmatch(r"evt_[A-Za-z0-9]{8,128}", event_id)
        or not isinstance(event_type, str)
        or not 1 <= len(event_type) <= 180
    ):
        raise HTTPException(400, "Invalid signed webhook event.")

    with store.connection() as db:
        # Journal and all billing mutations occur in ONE DB transaction.
        # A replayed Stripe event returns success without duplicating grants.
        # A failed payment operation rolls back the event journal too, so
        # Stripe may safely retry after an actual processing failure.
        first_seen = db.execute(
            "insert into autoclip_private.webhook_events(event_id,event_type) "
            "values(%s,%s) on conflict(event_id) do nothing returning event_id",
            (event_id, event_type),
        ).fetchone()
        if first_seen:
            billing.recognize(db, event)
    return {"received": True}


@app.get("/v1/integrations/status")
def integration_status(uid: UUID = Depends(user)):
    return integrations.status()


@app.post("/v1/integrations/{provider}/authorize")
def integration_authorize(provider: str, uid: UUID = Depends(user)):
    return integrations.start_authorization(uid, provider)


@app.get("/v1/integrations/oauth/callback")
def integration_callback(state: str, code: str | None = None, error: str | None = None):
    destination = integrations.finish_authorization(state, code, error)
    return RedirectResponse(destination, status_code=303)


@app.delete("/v1/integrations/{provider}")
def integration_disconnect(provider: str, uid: UUID = Depends(user)):
    return integrations.disconnect(uid, provider)


@app.get("/v1/integrations/{provider}/files")
def integration_files(provider: str, cursor: str | None = None, uid: UUID = Depends(user)):
    return integrations.list_files(uid, provider, cursor)


@app.post("/v1/channels/{channel_id}/scan")
def channel_scan(channel_id: UUID, uid: UUID = Depends(user)):
    return monitoring.scan(uid, channel_id)


@app.post("/v1/referrals/invite")
def referral_invite(data: referrals.Invitations, uid: UUID = Depends(user)):
    return referrals.send_invitations(uid, data.emails)


@app.post("/v1/publishing/youtube/schedule", status_code=202)
def schedule_youtube_upload(data: publishing.PublishRequest, uid: UUID = Depends(user)):
    return publishing.schedule(uid, data)


class Upload(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@app.post("/v1/uploads")
def upload(data: Upload, uid: UUID = Depends(user)):
    ext = PurePath(data.name).suffix.lower()
    if ext not in (
        ".mp4",
        ".mov",
        ".mkv",
        ".webm",
        ".m4a",
        ".mp3",
        ".wav",
        ".aac",
        ".flac",
        ".aiff",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
    ):
        raise HTTPException(422, "Unsupported media extension.")
    path = f"{uid}/uploads/{uuid4()}{ext}"
    with store.connection() as db:
        row = store.account(db, uid, True)
        tier = store.require_plan(row)
        # Signed upload URLs allow files up to the bucket ceiling. Reserve the entire ceiling
        # for each outstanding URL until it is consumed or expires, independent of client metadata.
        db.execute(
            "delete from autoclip_private.upload_tickets where user_id=%s and expires_at<=now()",
            (uid,),
        )
        store.storage_capacity(db, uid, tier, 2**30)
        _, token = gateway.signed(path, upload=True)
        db.execute(
            (
                "insert into autoclip_private.upload_tickets values(%s,%s,now()+interval "
                "'2 hours 5 minutes')"
            ),
            (path, uid),
        )
    return {"bucket": "autoclip-media", "path": path, "token": token}


@app.post("/v1/quote")
def quote_job(data: Order, uid: UUID = Depends(user)):
    local = data.compute_target == "local"
    if not local and not available(data.capability, data.funding):
        raise HTTPException(409, "Configure this provider and pricing first.")
    if local:
        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            compute.selection(db, uid, data.compute_target, data.device_id, data.hardware)
    mix = None
    if data.production_preset_id:
        from .production import snapshot

        with store.connection() as db:
            store.require_plan(store.account(db, uid))
            mix = snapshot(db, uid, data.production_preset_id)
    return {"credits": quote(data, mix)}


@app.post("/v1/jobs", status_code=202)
def create_job(data: Order, uid: UUID = Depends(user)):
    if data.capability == "runpod-music":
        raise HTTPException(403, "Use Music Video Studio to render an owned edit.")
    with store.connection() as db:
        return store.public_job(
            store.reserve(
                db,
                uid,
                data,
                data.compute_target == "local" or available(data.capability, data.funding),
            )
        )


@app.get("/v1/jobs")
def jobs(uid: UUID = Depends(user)):
    with store.connection() as db:
        return [
            store.public_job(r)
            for r in db.execute(
                (
                    "select * from public.autoclip_jobs where user_id=%s order by "
                    "created_at desc limit 100"
                ),
                (uid,),
            )
        ]


@app.get("/v1/jobs/{jid}")
def job(jid: UUID, uid: UUID = Depends(user)):
    with store.connection() as db:
        row = db.execute(
            "select * from public.autoclip_jobs where id=%s and user_id=%s", (jid, uid)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Job not found.")
    return store.public_job(row)


app.include_router(compute.build_internal_router())
app.include_router(compute.build_router(user))
app.include_router(build_router(user))
app.include_router(studio.build_router(user, available))
app.include_router(music_video_api.build_router(user))
app.include_router(thumbnails.build_router(user, available))
