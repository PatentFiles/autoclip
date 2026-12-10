"""Postgres transaction boundaries for reservations, settlements, and payment grants."""

import hashlib
import json
import math
import os
from datetime import UTC, datetime
from decimal import Decimal

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import pricing
from .core import CAPS, live_tier, production_surcharge, quote


def connection():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=6)


def account(db, uid, lock=False):
    db.execute(
        "insert into public.autoclip_accounts(user_id) values(%s) on conflict do nothing", (uid,)
    )
    return db.execute(
        "select * from public.autoclip_accounts where user_id=%s" + (" for update" if lock else ""),
        (uid,),
    ).fetchone()


def require_plan(row):
    tier = live_tier(row, datetime.now(UTC))
    if row["credit_debt"] > 0:
        raise HTTPException(402, "A reversed payment must be resolved before starting more jobs.")
    if tier == "free":
        raise HTTPException(402, "An active Regular or Pro subscription is required.")
    return tier


def public_job(row):
    return {
        k: row[k]
        for k in (
            "id",
            "status",
            "reserved_credits",
            "charged_credits",
            "capability",
            "funding",
            "result",
            "error",
            "created_at",
        )
    }


def reserve(db, uid, order, enabled):
    # Take the account lock before all balance operations. Multiple API replicas are safe.
    row = account(db, uid, True)
    data = order.model_dump(mode="json")
    signature = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    prior = db.execute(
        "select * from public.autoclip_jobs where user_id=%s and request_id=%s",
        (uid, order.request_id),
    ).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise HTTPException(409, "A different job used this request ID.")
        return prior
    tier = require_plan(row)
    from . import compute

    if order.compute_target == "local":
        compute.selection(db, uid, order.compute_target, order.device_id, order.hardware)
    elif order.capability in compute.EDITING:
        data["_editing_backend"] = compute.backend()
    if order.production_preset_id:
        from .production import snapshot

        data["production"] = snapshot(db, uid, order.production_preset_id)
    if not enabled:
        raise HTTPException(409, "This provider or its pricing has not been configured.")
    cap = CAPS[order.capability]
    if (
        order.funding == "byok"
        and not db.execute(
            "select 1 as found from autoclip_private.credentials where user_id=%s and provider=%s",
            (uid, cap.provider),
        ).fetchone()
    ):
        raise HTTPException(409, "Connect your own provider API key first.")
    if order.source_path:
        # A completed, owner-scoped export can be passed straight into the
        # clipping worker; copying multi-GB podcasts to another bucket is wasteful.
        uploads = order.source_path.startswith(str(uid) + "/uploads/")
        exports = order.source_path.startswith(str(uid) + "/outputs/")
        exported = (
            exports
            and db.execute(
                "select 1 from public.autoclip_exports where user_id=%s and storage_path=%s",
                (uid, order.source_path),
            ).fetchone()
        )
        exists = db.execute(
            "select name from storage.objects where bucket_id='autoclip-media' and name=%s",
            (order.source_path,),
        ).fetchone()
        if (not (uploads or exported)) or not exists:
            raise HTTPException(404, "Source file is unavailable.")
    count = db.execute(
        (
            "select count(*) as n from public.autoclip_jobs\n                        "
            "where user_id=%s and status in ('queued','submitting','running','review')"
        ),
        (uid,),
    ).fetchone()["n"]
    if count >= int(os.getenv(tier.upper() + "_PARALLEL", str(pricing.plan(tier)["parallel"]))):
        raise HTTPException(429, "Your plan already has the maximum number of active jobs.")
    if order.funding == "byok":
        daily = db.execute(
            (
                "select count(*) as n from public.autoclip_jobs\n                         "
                "   where user_id=%s and funding='byok' and created_at>=now()-interval "
                "'24 hours'"
            ),
            (uid,),
        ).fetchone()["n"]
        if daily >= int(
            os.getenv(tier.upper() + "_BYOK_DAILY", str(pricing.plan(tier)["byok_daily"]))
        ):
            raise HTTPException(429, "Your plan reached its daily bring-your-own-key job limit.")
    if not order.capability.endswith("-copy"):
        storage_capacity(db, uid, tier, 2**30)
    amount = quote(order, data.get("production"))
    if (
        order.compute_target != "local"
        and order.funding == "company"
        and order.capability in ("runpod-clip", "runpod-podcast")
    ):
        data["_mix_surcharge"] = production_surcharge(order, data.get("production"))
        data["_clip_surcharge"] = order.max_clips - 1 if order.capability == "runpod-clip" else 0
        data["_rate_per_minute"] = str(pricing.rate(order.capability))
    if order.max_credits is not None and amount > order.max_credits:
        raise HTTPException(409, "The estimate changed. Review a fresh quote.")
    if row["credits_available"] < amount:
        raise HTTPException(402, "Insufficient credit balance.")
    db.execute(
        (
            "update public.autoclip_accounts set credits_available=credits_available-%s, "
            "credits_reserved=credits_reserved+%s where user_id=%s"
        ),
        (amount, amount, uid),
    )
    return db.execute(
        (
            "insert into public.autoclip_jobs(user_id,request_id,signature,capability,fun"
            "ding,payload,reserved_credits)\n                         "
            "values(%s,%s,%s,%s,%s,%s,%s) returning *"
        ),
        (uid, order.request_id, signature, order.capability, order.funding, Jsonb(data), amount),
    ).fetchone()


def settle(db, jid, success, *, result=None, error=None):
    job = db.execute("select user_id from public.autoclip_jobs where id=%s", (jid,)).fetchone()
    if not job:
        raise KeyError(jid)
    account(db, job["user_id"], True)
    row = db.execute("select * from public.autoclip_jobs where id=%s for update", (jid,)).fetchone()
    if row["status"] in ("completed", "failed"):
        return row
    reserved = row["reserved_credits"]
    charge = reserved if success else 0
    if success and result and "source_seconds" in result and row["payload"].get("_rate_per_minute"):
        seconds = Decimal(str(result["source_seconds"]))
        if not seconds.is_finite() or seconds <= 0:
            raise ValueError("Invalid measured source duration")
        rate = Decimal(row["payload"]["_rate_per_minute"])
        requested = int(row["payload"].get("max_clips", 1))
        actual = result.get("clip_count", 1) if row["capability"] == "runpod-clip" else 1
        if (
            isinstance(actual, bool)
            or not isinstance(actual, int)
            or not 1 <= actual <= requested
            or (row["capability"] == "runpod-clip" and requested > 1 and "clip_count" not in result)
        ):
            raise ValueError("Invalid actual highlight count for billing.")
        # The user approved a maximum. Release unused candidate and
        # per-clip production surcharges when fewer highlights are possible.
        clip_surcharge = (
            actual - 1
            if row["capability"] == "runpod-clip"
            else int(row["payload"].get("_clip_surcharge", 0))
        )
        mix = math.ceil(int(row["payload"].get("_mix_surcharge", 0)) * actual / requested)
        studio = math.ceil(int(row["payload"].get("_studio_surcharge", 0)) * actual / requested)
        if row["capability"] == "runpod-music":
            from . import music_video

            charge = min(
                reserved,
                music_video.render_estimate(
                    float(seconds),
                    row["payload"]["music_resolution"],
                    captions=bool(row["payload"].get("music_caption")),
                    auto_grade=bool(row["payload"].get("music_grade")),
                    style=row["payload"]["music_style"],
                    base_credits_per_minute=float(rate),
                )["total"],
            )
        else:
            charge = min(
                reserved,
                math.ceil(rate * math.ceil(seconds / 60)) + mix + clip_surcharge + studio,
            )
    balance_change(db, row["user_id"], reserved - charge)
    db.execute(
        "update public.autoclip_accounts set credits_reserved=credits_reserved-%s where user_id=%s",
        (reserved, row["user_id"]),
    )
    settled = db.execute(
        (
            "update public.autoclip_jobs set "
            "status=%s,charged_credits=%s,result=%s,error=%s,updated_at=now()\n           "
            "              where id=%s returning *"
        ),
        (
            "completed" if success else "failed",
            charge,
            Jsonb(result) if result else None,
            error,
            jid,
        ),
    ).fetchone()
    # Projects, long-form exports, and first-pass edit timelines are updated
    # only from a trusted, settled worker result in the same transaction.
    from .studio import finalize_project

    finalize_project(db, jid, success, result)
    return settled


def balance_change(db, uid, delta):
    # Debt occurs only when a payment is reversed after its credits were used/reserved.
    # Credits subsequently returned from a failed job or top-up repay this balance first.
    db.execute(
        """update public.autoclip_accounts set
                  credits_available=greatest(0,credits_available-credit_debt+%s),
                  credit_debt=greatest(0,credit_debt-credits_available-%s) where user_id=%s""",
        (delta, delta, uid),
    )


def apply_adjustment(db, uid, payment_id):
    item = db.execute(
        "select * from autoclip_private.grants where user_id=%s and payment_id=%s for update",
        (uid, payment_id),
    ).fetchone()
    change = db.execute(
        "select * from autoclip_private.payment_adjustments where user_id=%s and payment_id=%s",
        (uid, payment_id),
    ).fetchone()
    if not item or not change or not item["amount_paid"]:
        return
    # Round partial reversals up to a whole credit; duplicate events apply only the delta.
    part = min(item["amount_paid"], change["refunded"] + change["disputed"])
    target = (item["credits"] * part + item["amount_paid"] - 1) // item["amount_paid"]
    balance_change(db, uid, item["reversed"] - target)
    db.execute(
        "update autoclip_private.grants set reversed=%s where source_id=%s",
        (target, item["source_id"]),
    )
    if not item["entitlement_end"]:
        return
    acct = account(db, uid, True)
    if acct["entitlement_source"] == item["source_id"] and target == item["credits"]:
        prior = db.execute(
            (
                "select * from autoclip_private.grants where user_id=%s and "
                "entitlement_end>now() and reversed<credits\n                            "
                "order by entitlement_end desc limit 1"
            ),
            (uid,),
        ).fetchone()
        db.execute(
            (
                "update public.autoclip_accounts set "
                "tier=%s,paid_until=%s,entitlement_source=%s where user_id=%s"
            ),
            (
                prior["product"] if prior else "free",
                prior["entitlement_end"] if prior else None,
                prior["source_id"] if prior else None,
                uid,
            ),
        )
    elif target < item["credits"] and (
        not acct["paid_until"] or item["entitlement_end"] > acct["paid_until"]
    ):
        db.execute(
            (
                "update public.autoclip_accounts set "
                "tier=%s,paid_until=%s,entitlement_source=%s where user_id=%s"
            ),
            (item["product"], item["entitlement_end"], item["source_id"], uid),
        )


def grant(db, uid, source, units, product, end=None, *, payment_id=None, amount_paid=0):
    row = account(db, uid, True)
    added = db.execute(
        (
            "insert into autoclip_private.grants(source_id,user_id,credits,product,entitl"
            "ement_end,payment_id,amount_paid)\n                        "
            "values(%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning source_id"
        ),
        (source, uid, units, product, end, payment_id, amount_paid),
    ).fetchone()
    if not added:
        return False
    if end and (not row["paid_until"] or end > row["paid_until"]):
        db.execute(
            (
                "update public.autoclip_accounts set "
                "tier=%s,paid_until=%s,entitlement_source=%s where user_id=%s"
            ),
            (product, end, source, uid),
        )
    balance_change(db, uid, units)
    if payment_id:
        apply_adjustment(db, uid, payment_id)
    return True


def storage_capacity(db, uid, tier, new_bytes):
    """Account row must already be locked. Include provisional uploads and rendered media."""
    used = db.execute(
        """select coalesce(sum(coalesce((metadata->>'size')::bigint,1073741824)),0) as bytes
                       from storage.objects where bucket_id='autoclip-media' and name like %s""",
        (f"{uid}/%",),
    ).fetchone()["bytes"]
    tickets = db.execute(
        """select count(*) as n from autoclip_private.upload_tickets t where t.user_id=%s
                      and t.expires_at>now() and not exists (select 1 from storage.objects o
                      where o.bucket_id='autoclip-media' and o.name=t.path)""",
        (uid,),
    ).fetchone()["n"]
    active = db.execute(
        (
            "select count(*) as n from public.autoclip_jobs where user_id=%s\n            "
            "             and status in ('queued','submitting','running','review') and "
            "capability not like '%%-copy'"
        ),
        (uid,),
    ).fetchone()["n"]
    gib = 2**30
    limit = (
        int(os.getenv(tier.upper() + "_STORAGE_GIB", str(pricing.plan(tier)["storage_gib"]))) * gib
    )
    if used + (tickets + active) * gib + new_bytes > limit:
        raise HTTPException(409, "Storage allowance reached.")
