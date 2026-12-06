"""Stripe Checkout and raw signed webhooks. A paid eligible item is the credit authority."""

import hashlib
import hmac
import os
import time
from datetime import UTC, datetime

import httpx
from fastapi import HTTPException

from . import pricing, store
from .core import PRODUCTS


def enabled(product):
    if product not in PRODUCTS:
        return False
    # Enterprise always starts with a quote and explicit approval.
    if product.startswith("enterprise_") and os.getenv("ALLOW_ENTERPRISE_SELF_CHECKOUT") != "1":
        return False
    if not (
        os.getenv("STRIPE_API_KEY")
        and os.getenv("STRIPE_WEBHOOK_SECRET")
        and os.getenv("STRIPE_PRICE_" + product.upper())
    ):
        return False
    if product == "topup":
        return int(os.getenv("GRANT_TOPUP") or 0) > 0
    offer = pricing.product(product)
    # The operator cannot configure a grant that contradicts the advertised plan.
    return bool(
        offer
        and int(os.getenv("GRANT_" + product.upper(), str(offer["credits"]))) == offer["credits"]
    )


def stripe(method, route, *, data=None, idem=None):
    hdr = {
        "Authorization": "Bearer " + os.environ["STRIPE_API_KEY"],
        "Stripe-Version": "2025-06-30.basil",
    }
    if idem:
        hdr["Idempotency-Key"] = idem
    res = httpx.request(
        method, "https://api.stripe.com/v1/" + route, data=data, headers=hdr, timeout=12
    )
    if not res.is_success:
        raise HTTPException(502, "Stripe could not complete this request.")
    return res.json()


def checkout(db, uid, product, rid):
    if not enabled(product):
        raise HTTPException(409, "This checkout item is not enabled.")
    # Verify live Stripe Price against the catalog before opening Checkout.
    # Never charge a different amount, term or currency than the page advertised.
    if product != "topup":
        offer = pricing.product(product)
        price = stripe("GET", "prices/" + os.environ["STRIPE_PRICE_" + product.upper()])
        is_monthly = pricing.is_subscription(product)
        cadence = price.get("recurring") or {}
        if (
            price.get("active") is not True
            or price.get("currency") != "usd"
            or price.get("unit_amount") != offer["price_usd"] * 100
            or (cadence.get("interval") == "month") != is_monthly
            or (is_monthly and cadence.get("interval_count", 1) != 1)
            or (not is_monthly and cadence)
        ):
            raise HTTPException(409, "Stripe Price does not match the published catalog.")
    account = store.account(db, uid, True)
    now = datetime.now(UTC)
    if product == "topup" or pricing.is_pack(product):
        if not account["paid_until"] or account["paid_until"] <= now:
            raise HTTPException(402, "Top-ups require an active plan.")
    elif account["paid_until"] and account["paid_until"] > now:
        raise HTTPException(409, "Manage your existing subscription in the billing portal.")
    recent = db.execute(
        "select * from autoclip_private.checkouts where user_id=%s", (uid,)
    ).fetchone()
    if recent and recent["expires_at"] > now:
        if recent["product"] != product:
            raise HTTPException(409, "Finish your current checkout or wait until it expires.")
        return {"url": recent["url"]}
    customer = account["stripe_customer"]
    if not customer:
        customer = stripe(
            "POST",
            "customers",
            data={"metadata[autoclip_user]": str(uid)},
            idem=f"autoclip-customer-{uid}",
        )["id"]
        db.execute(
            "update public.autoclip_accounts set stripe_customer=%s where user_id=%s",
            (customer, uid),
        )
    base = os.environ["WEB_ORIGIN"].rstrip("/")
    data = {
        "customer": customer,
        "mode": "payment" if (product == "topup" or pricing.is_pack(product)) else "subscription",
        "line_items[0][price]": os.environ["STRIPE_PRICE_" + product.upper()],
        "line_items[0][quantity]": "1",
        "client_reference_id": str(uid),
        "success_url": base + "/?checkout=complete",
        "cancel_url": base + "/?checkout=cancelled",
    }
    session = stripe("POST", "checkout/sessions", data=data, idem=f"autoclip-{uid}-{product}-{rid}")
    expiry = datetime.fromtimestamp(session["expires_at"], UTC)
    db.execute(
        (
            "insert into autoclip_private.checkouts values (%s,%s,%s,%s,%s,%s) on "
            "conflict(user_id)\n                  do update set "
            "product=excluded.product,request_id=excluded.request_id,url=excluded.url,exp"
            "ires_at=excluded.expires_at,session_id=excluded.session_id"
        ),
        (uid, product, rid, session["url"], expiry, session["id"]),
    )
    return {"url": session["url"]}


def portal(db, uid):
    account = store.account(db, uid)
    if not account["stripe_customer"]:
        raise HTTPException(409, "No billing account yet.")
    return {
        "url": stripe(
            "POST",
            "billing_portal/sessions",
            data={"customer": account["stripe_customer"], "return_url": os.environ["WEB_ORIGIN"]},
        )["url"]
    }


def verify_signature(raw, header, now=None):
    if not os.getenv("STRIPE_WEBHOOK_SECRET"):
        raise HTTPException(503, "Webhook is not configured.")
    values = [s.split("=", 1) for s in header.split(",") if "=" in s]
    timestamps = [v for k, v in values if k == "t"]
    if len(timestamps) != 1 or not timestamps[0].isdigit():
        raise HTTPException(400, "Invalid webhook signature.")
    ts = timestamps[0]
    if abs((time.time() if now is None else now) - int(ts)) > 300:
        raise HTTPException(400, "Webhook signature expired.")
    expected = hmac.new(
        os.environ["STRIPE_WEBHOOK_SECRET"].encode(), ts.encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    if not any(hmac.compare_digest(expected, v) for k, v in values if k == "v1"):
        raise HTTPException(400, "Invalid webhook signature.")


def adjustment(db, event):
    obj = event["data"]["object"]
    typ = event["type"]
    event_time = int(event["created"])
    refund = typ == "charge.refunded"
    charge = obj if refund else stripe("GET", "charges/" + obj["charge"])
    payment = charge.get("payment_intent")
    customer = charge.get("customer")
    if not payment or not customer:
        return
    account = db.execute(
        "select user_id from public.autoclip_accounts where stripe_customer=%s for update",
        (customer,),
    ).fetchone()
    if not account:
        return
    uid = account["user_id"]
    db.execute(
        (
            "insert into autoclip_private.payment_adjustments(payment_id,user_id) "
            "values(%s,%s) on conflict do nothing"
        ),
        (payment, uid),
    )
    previous = db.execute(
        (
            "select * from autoclip_private.payment_adjustments where payment_id=%s and "
            "user_id=%s for update"
        ),
        (payment, uid),
    ).fetchone()
    if not previous:
        raise ValueError("Payment and tenant mismatch")
    if refund:
        amount = int(charge.get("amount_refunded", 0))
        if event_time > previous["refund_time"] or (
            event_time == previous["refund_time"] and amount > previous["refunded"]
        ):
            db.execute(
                (
                    "update autoclip_private.payment_adjustments set "
                    "refunded=%s,refund_time=%s where payment_id=%s"
                ),
                (amount, event_time, payment),
            )
    else:
        restored = typ == "charge.dispute.funds_reinstated"
        if event_time > previous["dispute_time"] or (
            event_time == previous["dispute_time"] and restored
        ):
            db.execute(
                (
                    "update autoclip_private.payment_adjustments set "
                    "disputed=%s,dispute_time=%s,restored=%s where payment_id=%s"
                ),
                (0 if restored else int(obj["amount"]), event_time, restored, payment),
            )
    store.apply_adjustment(db, uid, payment)


def invoice_intent(obj):
    if not obj.get("amount_paid", 0):
        return None
    payments = obj.get("payments") or stripe(
        "GET", f"invoice_payments?invoice={obj['id']}&limit=100"
    )
    rows = [p for p in payments.get("data", []) if p.get("status") == "paid"]
    if payments.get("has_more") or len(rows) != 1:
        raise HTTPException(503, "Multi-payment invoice requires reconciliation.")
    item = rows[0].get("payment") or {}
    return item.get("payment_intent") if item.get("type") == "payment_intent" else None


def recognize(db, event):
    typ = event["type"]
    # Stripe sends many informational events; only the explicit signed
    # payment types below may affect credits. Unknown events are logged
    # once to the private event journal and otherwise safely ignored.
    supported = {
        "charge.refunded",
        "charge.dispute.funds_withdrawn",
        "charge.dispute.funds_reinstated",
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
        "invoice.paid",
    }
    if typ not in supported:
        return
    obj = event["data"]["object"]
    if typ in (
        "charge.refunded",
        "charge.dispute.funds_withdrawn",
        "charge.dispute.funds_reinstated",
    ):
        return adjustment(db, event)
    if typ not in (
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
        "invoice.paid",
    ):
        return
    customer = obj.get("customer")
    if not isinstance(customer, str):
        return
    account = db.execute(
        "select * from public.autoclip_accounts where stripe_customer=%s for update", (customer,)
    ).fetchone()
    if not account:
        return
    uid = account["user_id"]
    if typ.startswith("checkout.session."):
        # A delayed event for a previous session must not clear a newer checkout.
        db.execute(
            "delete from autoclip_private.checkouts where user_id=%s and session_id=%s",
            (uid, obj["id"]),
        )
        if obj.get("mode") != "payment" or obj.get("payment_status") != "paid":
            return
        items = stripe("GET", f"checkout/sessions/{obj['id']}/line_items?limit=100")["data"]
        if len(items) == 1 and items[0].get("quantity") == 1:
            paid_price = items[0]["price"]["id"]
            matching = next(
                (
                    p["id"]
                    for p in pricing.packs()
                    if enabled(p["id"])
                    and os.getenv("STRIPE_PRICE_" + p["id"].upper()) == paid_price
                ),
                None,
            )
            if not matching and paid_price == os.getenv("STRIPE_PRICE_TOPUP") and enabled("topup"):
                matching = "topup"  # Legacy packs already bought by users.
            if matching:
                units = (
                    int(os.environ["GRANT_TOPUP"])
                    if matching == "topup"
                    else pricing.product(matching)["credits"]
                )
                store.grant(
                    db,
                    uid,
                    "pack:" + obj["id"],
                    units,
                    matching,
                    payment_id=obj.get("payment_intent"),
                    amount_paid=int(obj.get("amount_total", 0)),
                )
        return
    # Credit full cycles only. Portal changes should take effect at the next renewal.
    if (
        obj.get("billing_reason") not in ("subscription_create", "subscription_cycle")
        or obj.get("status") != "paid"
    ):
        return
    lines = obj.get("lines", {})
    if lines.get("has_more"):
        raise ValueError("Unexpected invoice length; reconcile manually.")
    for line in lines.get("data", []):
        price = line.get("pricing", {}).get("price_details", {}).get("price") or (
            line.get("price") or {}
        ).get("id")
        product = next(
            (
                p
                for p in (item["id"] for item in pricing.plans() if item["price_usd"] > 0)
                if os.getenv("STRIPE_PRICE_" + p.upper()) == price and price
            ),
            None,
        )
        if not product or line.get("quantity") != 1:
            continue
        end = datetime.fromtimestamp(line["period"]["end"], UTC)
        # Replayed webhook or a second invoice for the same cycle can never grant twice.
        source = f"sub:{uid}:{line['period']['start']}:{line['period']['end']}"
        sub = (obj.get("parent") or {}).get("subscription_details") or {}
        if sub.get("subscription"):
            live = stripe("GET", "subscriptions/" + sub["subscription"])
            if live.get("customer") != customer:
                raise ValueError("Subscription customer did not match invoice")
            if live.get("status") not in ("active", "trialing", "past_due", "canceled"):
                return
        newly_granted = store.grant(
            db,
            uid,
            source,
            pricing.product(product)["credits"],
            product,
            end,
            payment_id=invoice_intent(obj),
            amount_paid=int(obj.get("amount_paid", 0)),
        )
        # Only a verified first-cycle paid Stripe invoice may qualify a
        # referral. Replayed invoices and renewals never award it again.
        if newly_granted and obj.get("billing_reason") == "subscription_create":
            from .referrals import reward_paid_referral

            reward_paid_referral(db, uid)
        break
