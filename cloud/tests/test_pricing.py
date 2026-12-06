"""Pricing catalog, cost controls and verified credit-pack billing contracts."""

from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cloud import billing, pricing, store
from cloud.app import app
from cloud.core import Order, quote, rate_configured


def test_catalog_is_single_authority_for_pricing():
    plans = {plan["id"]: plan for plan in pricing.plans()}
    assert [
        (plans[p]["price_usd"], plans[p]["credits"])
        for p in (
            "free",
            "regular",
            "pro",
            "business",
            "enterprise_launch",
            "enterprise_agency",
            "enterprise_network",
        )
    ] == [
        (0, 0),
        (12, 200),
        (25, 500),
        (100, 2100),
        (499, 11000),
        (1199, 28500),
        (2999, 78000),
    ]
    assert [(pack["price_usd"], pack["credits"]) for pack in pricing.packs()] == [
        (9, 100),
        (19, 300),
        (45, 800),
        (99, 2000),
        (229, 5000),
    ]
    assert plans["business"]["parallel"] == 8
    assert plans["enterprise_agency"]["storage_gib"] == 1500
    assert len(
        {
            pricing.catalog()["rates"][i]["capability"]
            for i in range(len(pricing.catalog()["rates"]))
        }
    ) == len(pricing.catalog()["rates"])
    for offer in pricing.plans() + pricing.packs():
        if offer["credits"]:
            assert offer["price_usd"] > 0


def test_public_catalog_is_available_without_auth():
    c = TestClient(app)
    response = c.get("/v1/catalog")
    assert response.status_code == 200
    data = response.json()
    assert data["monthly"][2]["credits"] == 500
    assert data["packs"][-1]["credits"] == 5000
    assert "cost_model" not in data
    assert "stripe" not in response.text.lower()


def test_pricing_floor_pessimistic_and_guards_optional(monkeypatch):
    floor = pricing.floor_net_revenue_per_credit()
    assert Decimal(".03") < floor < Decimal(".04")
    monkeypatch.setenv("ENFORCE_UNIT_ECONOMICS", "1")
    monkeypatch.setenv("TARGET_GROSS_MARGIN", "0.60")
    monkeypatch.delenv("COST_USD_RUNPOD_CLIP", raising=False)
    assert not rate_configured("runpod-clip")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", "0.012875")
    assert rate_configured("runpod-clip")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", "0.025")
    assert not rate_configured("runpod-clip")


def test_gpu_quote_uses_visible_rate(monkeypatch):
    monkeypatch.delenv("CREDITS_RUNPOD_CLIP", raising=False)
    task = Order(
        request_id=uuid4(),
        capability="runpod-clip",
        funding="company",
        seconds=3600,
        youtube_video_id="12345678901",
    )
    assert quote(task) == 60
    monkeypatch.delenv("CREDITS_RUNPOD_VIDEO", raising=False)
    generated = Order(
        request_id=uuid4(),
        capability="runpod-video",
        funding="company",
        seconds=5,
        prompt="Five second abstract animation",
    )
    assert quote(generated) == 100
    monkeypatch.delenv("CREDITS_OPENAI_THUMBNAIL", raising=False)
    thumbnail = Order(
        request_id=uuid4(),
        capability="openai-thumbnail",
        funding="company",
        seconds=1,
        prompt="A crisp vertical cover",
    )
    assert quote(thumbnail) == 10


def test_price_must_match_stripe_even_with_credentials(tenants, monkeypatch):
    owner = tenants[0]
    monkeypatch.setenv("STRIPE_API_KEY", "test")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test")
    monkeypatch.setenv("STRIPE_PRICE_REGULAR", "price_low")
    monkeypatch.setenv("WEB_ORIGIN", "https://studio.example")
    monkeypatch.setattr(
        billing,
        "stripe",
        lambda method, route, **kw: {
            "id": "price_low",
            "active": True,
            "currency": "usd",
            "unit_amount": 900,
            "recurring": {"interval": "month", "interval_count": 1},
        },
    )
    with store.connection() as db:
        with pytest.raises(HTTPException) as err:
            billing.checkout(db, owner, "regular", uuid4())
        assert err.value.status_code == 409


def test_credit_pack_requires_ownership_and_paid_plan(tenants, monkeypatch):
    owner = tenants[0]
    monkeypatch.setenv("STRIPE_API_KEY", "test")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test")
    monkeypatch.setenv("STRIPE_PRICE_PACK_300", "price_pack_300")
    monkeypatch.setenv("WEB_ORIGIN", "https://studio.example")
    monkeypatch.setattr(
        billing,
        "stripe",
        lambda method, route, **kw: (
            {"active": True, "currency": "usd", "unit_amount": 1900, "recurring": None}
            if route.startswith("prices/")
            else {"id": "cus_test"}
        ),
    )
    assert billing.enabled("pack_300")
    with store.connection() as db:
        db.execute("update public.autoclip_accounts set paid_until=null where user_id=%s", (owner,))
        with pytest.raises(HTTPException) as err:
            billing.checkout(db, owner, "pack_300", uuid4())
        assert err.value.status_code == 402


def test_credit_pack_invoice_grants_exact_catalog_credits_once(tenants, monkeypatch):
    owner = tenants[0]
    monkeypatch.setenv("STRIPE_API_KEY", "test")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test")
    monkeypatch.setenv("STRIPE_PRICE_PACK_300", "price_pack_300")
    cid = "cus_" + owner.hex
    monkeypatch.setattr(
        billing,
        "stripe",
        lambda method, route, **kw: {"data": [{"price": {"id": "price_pack_300"}, "quantity": 1}]},
    )
    with store.connection() as db:
        db.execute(
            "update public.autoclip_accounts set stripe_customer=%s where user_id=%s", (cid, owner)
        )
        event = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_paid_pack_300",
                    "customer": cid,
                    "mode": "payment",
                    "payment_status": "paid",
                    "payment_intent": "pi_test",
                    "amount_total": 1900,
                }
            },
        }
        billing.recognize(db, event)
        billing.recognize(db, event)
        assert store.account(db, owner)["credits_available"] == 320
        assert (
            db.execute(
                "select count(*) as n from autoclip_private.grants "
                "where user_id=%s and source_id='pack:cs_paid_pack_300'",
                (owner,),
            ).fetchone()["n"]
            == 1
        )


def test_channel_owner_quotas_and_enterprise_leads_rls(pg, tenants):
    a, b = tenants
    admin, _restricted = pg
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(a),))
        db.execute(
            "insert into public.autoclip_enterprise_inquiries("
            "user_id,company_name,contact_name,contact_email,estimate_plan,"
            "estimated_monthly_usd,estimated_credits) values("
            "%s,'Acme Agency','Creator','creator@example.com','enterprise_launch',499,11000)",
            (a,),
        )
        assert (
            db.execute("select count(*) from public.autoclip_enterprise_inquiries").fetchone()[0]
            == 1
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("update public.autoclip_enterprise_inquiries set estimated_credits=1")
        for i in range(10):
            db.execute(
                "insert into public.autoclip_channels(user_id,platform,handle,enabled)"
                " values(%s,'youtube',%s,false)",
                (a, "@test" + str(i)),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(
                "insert into public.autoclip_channels(user_id,platform,handle,enabled)"
                " values(%s,'youtube','@tooMany',false)",
                (a,),
            )
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(b),))
        assert (
            db.execute("select count(*) from public.autoclip_enterprise_inquiries").fetchone()[0]
            == 0
        )
