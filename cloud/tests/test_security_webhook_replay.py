"""Verified Stripe webhook replay, signature, and atomic journal tests.

These use a freshly provisioned, disposable local PostgreSQL cluster. The
Stripe signature is synthetic and no external provider calls are made.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from cloud import billing, store
from cloud.app import app


def signed_message(payload: dict, secret: str) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    signature = hmac.new(
        secret.encode("utf-8"), ts.encode("ascii") + b"." + raw, hashlib.sha256
    ).hexdigest()
    return raw, {
        "Stripe-Signature": f"t={ts},v1={signature}",
        "Content-Type": "application/json",
    }


def event(event_type: str = "invoice.paid") -> dict:
    return {
        "id": "evt_" + uuid4().hex,
        "type": event_type,
        "data": {"object": {"id": "in_synthetic", "customer": "cus_synthetic"}},
    }


def seen(event_id: str) -> int:
    with store.connection() as db:
        return db.execute(
            "select count(*) as n from autoclip_private.webhook_events where event_id=%s",
            (event_id,),
        ).fetchone()["n"]


def test_signed_webhook_replay_is_processed_once(tenants, monkeypatch):
    secret = "synthetic-secret-for-tests"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    calls = []

    def recognize(_db, value):
        calls.append(value["id"])

    monkeypatch.setattr(billing, "recognize", recognize)
    payload = event()
    body, headers = signed_message(payload, secret)
    with TestClient(app) as client:
        first = client.post("/v1/billing/webhook", content=body, headers=headers)
        replay = client.post("/v1/billing/webhook", content=body, headers=headers)
        assert first.status_code == 200
        assert replay.status_code == 200
    assert calls == [payload["id"]]
    assert seen(payload["id"]) == 1


def test_failed_processing_rolls_back_webhook_journal(tenants, monkeypatch):
    secret = "synthetic-secret-for-tests"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    payload = event()
    body, headers = signed_message(payload, secret)

    def fail(_db, _value):
        raise RuntimeError("Simulated post-signature transaction failure.")

    monkeypatch.setattr(billing, "recognize", fail)
    with TestClient(app, raise_server_exceptions=False) as client:
        rejected = client.post("/v1/billing/webhook", content=body, headers=headers)
        assert rejected.status_code == 500
    assert seen(payload["id"]) == 0

    attempts = []
    monkeypatch.setattr(billing, "recognize", lambda _db, value: attempts.append(value["id"]))
    with TestClient(app) as client:
        accepted = client.post("/v1/billing/webhook", content=body, headers=headers)
        assert accepted.status_code == 200
    assert attempts == [payload["id"]]
    assert seen(payload["id"]) == 1


def test_forged_signature_does_not_write_journal(tenants, monkeypatch):
    secret = "synthetic-secret-for-tests"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    payload = event()
    body, headers = signed_message(payload, "attacker-different-key")
    with TestClient(app) as client:
        response = client.post("/v1/billing/webhook", content=body, headers=headers)
    assert response.status_code == 400
    assert seen(payload["id"]) == 0


def test_unknown_signed_event_is_recorded_without_credit_mutation(tenants, monkeypatch):
    secret = "synthetic-secret-for-tests"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    payload = event("customer.created")
    body, headers = signed_message(payload, secret)
    # The disposable database is shared across the security suite. Verify
    # that this ignored event creates NO ADDITIONAL credit grants.
    with store.connection() as db:
        before = db.execute("select count(*) as n from autoclip_private.grants").fetchone()["n"]
    with TestClient(app) as client:
        response = client.post("/v1/billing/webhook", content=body, headers=headers)
    assert response.status_code == 200
    assert seen(payload["id"]) == 1
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from autoclip_private.grants",
            ).fetchone()["n"]
            == before
        )


def test_webhook_journal_is_not_readable_by_other_accounts(pg, tenants):
    owner, other = tenants
    with psycopg.connect(pg[0], autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(owner),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("select * from autoclip_private.webhook_events")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(other),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("select * from autoclip_private.webhook_events")


def test_webhook_bad_event_id_rejected_after_signature(tenants, monkeypatch):
    secret = "synthetic-secret-for-tests"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    payload = event()
    payload["id"] = "bad-identifier"
    body, headers = signed_message(payload, secret)
    with TestClient(app) as client:
        response = client.post("/v1/billing/webhook", content=body, headers=headers)
    assert response.status_code == 400
    assert "Invalid signed webhook event" in response.json()["detail"]
