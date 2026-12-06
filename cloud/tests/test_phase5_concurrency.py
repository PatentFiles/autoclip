"""Phase 5 transactional and retry concurrency tests against disposable PostgreSQL.

No live Supabase writes, RunPod calls, Stripe payments or real emails.
The only simulated dependencies are outbound third-party network receipts; all
business accounting, row locks, SQL constraints and API routes are real.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cloud import billing, integrations, publishing, store
from cloud.app import app
from cloud.core import Order


def _account(pg, balance=80):
    """Create an independent synthetic tenant in the disposable test database."""
    uid = uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute("insert into auth.users(id) values(%s)", (uid,))
    with store.connection() as db:
        store.account(db, uid)
        db.execute(
            "update public.autoclip_accounts set tier='pro',"
            "paid_until=now()+interval '15 days',"
            "credits_available=%s,credits_reserved=0 where user_id=%s",
            (balance, uid),
        )
    return uid


def test_simultaneous_identical_reservations_charge_only_once(pg, tenants, monkeypatch):
    monkeypatch.setenv("HIGGSFIELD_KEY", "synthetic-provider-key")
    monkeypatch.setenv("CREDITS_HIGGSFIELD_VIDEO", "1")
    uid = _account(pg)
    order = Order(
        request_id=uuid4(),
        capability="higgsfield-video",
        funding="company",
        prompt="Original abstract animation, privately generated",
        seconds=5,
    )
    n = 12
    barrier = threading.Barrier(n)

    def reserve(_):
        barrier.wait(timeout=10)
        with store.connection() as db:
            return store.reserve(db, uid, order, True)["id"]

    with ThreadPoolExecutor(max_workers=n) as pool:
        job_ids = list(pool.map(reserve, range(n)))

    assert len(set(job_ids)) == 1
    with store.connection() as db:
        jobs = db.execute(
            "select count(*) as n from public.autoclip_jobs where user_id=%s", (uid,)
        ).fetchone()["n"]
        account = store.account(db, uid)
    assert jobs == 1
    assert account["credits_available"] == 75
    assert account["credits_reserved"] == 5


def test_competing_new_jobs_respect_parallel_limit_and_account_balance(pg, tenants, monkeypatch):
    monkeypatch.setenv("HIGGSFIELD_KEY", "synthetic-provider-key")
    monkeypatch.setenv("CREDITS_HIGGSFIELD_VIDEO", "1")
    monkeypatch.setenv("PRO_PARALLEL", "2")
    uid = _account(pg, balance=20)
    orders = [
        Order(
            request_id=uuid4(),
            capability="higgsfield-video",
            funding="company",
            prompt="Five second original private video",
            seconds=5,
        )
        for _ in range(8)
    ]
    barrier = threading.Barrier(len(orders))

    def submit(order):
        barrier.wait(timeout=10)
        try:
            with store.connection() as db:
                return "ok", store.reserve(db, uid, order, True)["id"]
        except HTTPException as exc:
            return str(exc.status_code), None

    with ThreadPoolExecutor(max_workers=len(orders)) as pool:
        outcomes = list(pool.map(submit, orders))

    successful = [job_id for status, job_id in outcomes if status == "ok"]
    assert len(successful) == 2
    assert all(status in ("ok", "429") for status, _ in outcomes)
    with store.connection() as db:
        account = store.account(db, uid)
    assert (account["credits_available"], account["credits_reserved"]) == (10, 10)


def test_concurrent_oauth_callbacks_consume_state_exactly_once(pg, tenants, monkeypatch):
    owner = tenants[0]
    state = "phase5-strong-csrf-" + uuid4().hex
    with store.connection() as db:
        db.execute(
            "insert into autoclip_private.oauth_states "
            "(state_hash,user_id,provider,code_verifier,expires_at) "
            "values(%s,%s,'drive','pkce-verifier',now()+interval '10 minutes')",
            (integrations.secure_hash(state), owner),
        )
    calls = []
    barrier = threading.Barrier(6)

    def provider_down(*_args):
        calls.append(1)
        time.sleep(0.05)
        raise HTTPException(502, "Provider temporarily unavailable")

    monkeypatch.setattr(integrations, "exchange_code", provider_down)

    def consume(_):
        barrier.wait(timeout=10)
        try:
            integrations.finish_authorization(state, "authorization-code", None)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(consume, range(6)))

    assert statuses.count(502) == 1
    assert statuses.count(400) == 5
    assert len(calls) == 1


def test_concurrent_signed_stripe_events_have_exactly_one_side_effect(pg, tenants, monkeypatch):
    key = "phase5-only-hmac-test"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", key)
    evt_id = "evt_" + uuid4().hex
    evt = {
        "id": evt_id,
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in_test",
                "customer": "cus_never_real",
            }
        },
    }
    raw = json.dumps(evt, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    mac = hmac.new(key.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    headers = {"Stripe-Signature": f"t={ts},v1={mac}", "Content-Type": "application/json"}
    calls = []
    barrier = threading.Barrier(8)

    def recognize(_db, _payload):
        calls.append(1)
        time.sleep(0.05)

    monkeypatch.setattr(billing, "recognize", recognize)

    def deliver(_):
        barrier.wait(timeout=10)
        with TestClient(app) as client:
            return client.post("/v1/billing/webhook", headers=headers, content=raw).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(deliver, range(8)))

    assert statuses == [200] * 8
    assert len(calls) == 1
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from autoclip_private.webhook_events where event_id=%s",
                (evt_id,),
            ).fetchone()["n"]
            == 1
        )


def test_parallel_publishing_claims_never_claim_same_export_twice(pg, tenants):
    owner = tenants[0]
    project = uuid4()
    exports = [uuid4() for _ in range(4)]
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status) values(%s,%s,'Concurrence','clips','completed')",
            (project, owner),
        )
        for export in exports:
            admin.execute(
                "insert into public.autoclip_exports"
                "(id,user_id,project_id,storage_path) values(%s,%s,%s,%s)",
                (export, owner, project, f"{owner}/outputs/{export}.mp4"),
            )
    with store.connection() as db:
        for export in exports:
            db.execute(
                "insert into public.autoclip_upload_queue"
                "(user_id,export_id,platform,status,scheduled_at,privacy)"
                " values(%s,%s,'youtube','scheduled',now()-interval '1 minute','private')",
                (owner, export),
            )

    barrier = threading.Barrier(8)

    def take(_):
        barrier.wait(timeout=10)
        result = publishing.claim()
        return result["id"] if result else None

    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed = [x for x in pool.map(take, range(8)) if x]

    assert len(claimed) == 4
    assert len(set(claimed)) == 4
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_upload_queue "
                "where user_id=%s and status='publishing'",
                (owner,),
            ).fetchone()["n"]
            == 4
        )
