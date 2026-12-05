import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cloud import app as api
from cloud import billing, dispatch, gateway, providers, store
from cloud.core import Order, envelope


def order(**replacement):
    params = {
        "request_id": uuid4(),
        "capability": "higgsfield-video",
        "funding": "company",
        "prompt": "Paper moon",
        "seconds": 5,
    }
    return Order(**{**params, **replacement})


def test_row_policies_and_secrets(pg, tenants):
    a, b = tenants
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            (
                "insert into storage.objects "
                "values('autoclip-media',%s,'{}'),('autoclip-media',%s,'{}')"
            ),
            (f"{a}/uploads/a.mp4", f"{b}/uploads/b.mp4"),
        )
    with store.connection() as db:
        for uid in tenants:
            store.reserve(db, uid, order(), True)
    with psycopg.connect(pg[0], autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(a),))
        assert db.execute("select user_id from public.autoclip_accounts").fetchall() == [(a,)]
        assert db.execute("select user_id from public.autoclip_jobs").fetchall() == [(a,)]
        assert db.execute("select name from storage.objects").fetchall() == [
            (f"{a}/uploads/a.mp4",)
        ]
        for q in (
            "select * from autoclip_private.credentials",
            "select stripe_customer from public.autoclip_accounts",
            "select payload from public.autoclip_jobs",
            "update public.autoclip_accounts set credits_available=8888",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(q)


def test_api_auth_ownership_and_byok(tenants, monkeypatch):
    a, b = tenants
    monkeypatch.setattr(gateway, "identity", lambda t: str(a if t == "alice" else b))
    client = TestClient(api.app)
    ha = {"Authorization": "Bearer alice"}
    hb = {"Authorization": "Bearer bob"}
    assert client.get("/v1/account").status_code in (401, 403)
    assert client.get("/v1/account", headers=ha).json()["tier"] == "regular"
    o = order(funding="byok").model_dump(mode="json")
    assert client.post("/v1/jobs", headers=ha, json=o).status_code == 409
    secret = "test-token-higgsfield"
    assert (
        secret not in client.put("/v1/keys/higgsfield", headers=ha, json={"api_key": secret}).text
    )
    assert client.get("/v1/account", headers=ha).json()["providers"] == ["higgsfield"]
    r = client.post("/v1/jobs", headers=ha, json=o)
    assert r.status_code == 202, r.text
    j = r.json()
    assert j["reserved_credits"] == 0
    assert client.get("/v1/jobs/" + j["id"], headers=hb).status_code == 404
    assert client.get("/v1/jobs", headers=hb).json() == []
    with store.connection() as db:
        row = db.execute(
            "select * from autoclip_private.credentials where user_id=%s", (a,)
        ).fetchone()
        assert secret.encode() not in bytes(row["ciphertext"])
        assert envelope(a, "higgsfield", blob=row["ciphertext"]) == secret
        with pytest.raises(InvalidTag):
            envelope(b, "higgsfield", blob=row["ciphertext"])
        with pytest.raises(InvalidTag):
            envelope(a, "openai", blob=row["ciphertext"])
    assert client.delete("/v1/keys/higgsfield", headers=ha).status_code == 200


def test_retries_contention_and_settlement(tenants, monkeypatch):
    uid = tenants[0]
    original = order()

    def submit(o):
        with store.connection() as db:
            return store.reserve(db, uid, o, True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = [j["id"] for j in pool.map(submit, [original] * 6)]
    assert len(set(ids)) == 1
    with pytest.raises(HTTPException, match="different job"):
        submit(original.model_copy(update={"prompt": "changed"}))
    monkeypatch.setenv("REGULAR_PARALLEL", "12")

    def attempt(_):
        try:
            return submit(order())["id"]
        except HTTPException as e:
            assert e.status_code == 402
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        accepted = [x for x in pool.map(attempt, range(4)) if x]
    assert len(accepted) == 1
    with store.connection() as db:
        store.settle(db, ids[0], True, result={"text": "ok"})
        store.settle(db, ids[0], True)
        store.settle(db, accepted[0], False, error="cancelled")
        store.settle(db, accepted[0], False)
        row = store.account(db, uid)
        assert (row["credits_available"], row["credits_reserved"]) == (10, 0)


def test_webhooks_signed_and_deduplicated(tenants, monkeypatch):
    a, _ = tenants
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "sandbox")
    raw = b'{"test":1}'
    ts = "2000"
    sig = hmac.new(b"sandbox", ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    billing.verify_signature(raw, f"t={ts},v1={sig}", now=2000)
    for altered, now in [(raw + b" ", 2000), (raw, 2600)]:
        with pytest.raises(HTTPException):
            billing.verify_signature(altered, f"t={ts},v1={sig}", now=now)
    monkeypatch.setenv("STRIPE_PRICE_PRO", "price_pro")
    monkeypatch.setenv("GRANT_PRO", "200")
    cust = "cus_" + a.hex
    event = {
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in1",
                "customer": cust,
                "status": "paid",
                "billing_reason": "subscription_cycle",
                "lines": {
                    "data": [
                        {
                            "quantity": 1,
                            "pricing": {"price_details": {"price": "price_pro"}},
                            "period": {"start": 2200000000, "end": 2202900000},
                        }
                    ]
                },
            }
        },
    }
    with store.connection() as db:
        db.execute(
            "update public.autoclip_accounts set stripe_customer=%s where user_id=%s", (cust, a)
        )
        billing.recognize(db, event)
        billing.recognize(db, event)
        acct = store.account(db, a)
        assert acct["credits_available"] == 220 and acct["tier"] == "pro"


def test_paid_submit_lost_receipt_is_not_replayed(tenants, monkeypatch):
    uid = tenants[0]
    monkeypatch.setenv("HIGGSFIELD_KEY", "sandbox")
    with store.connection() as db:
        j = store.reserve(db, uid, order(), True)
        # Isolate this worker tick from earlier fixture jobs without changing
        # anything outside the test database.
        db.execute(
            "update public.autoclip_jobs set status='review' where id<>%s and status='queued'",
            (j["id"],),
        )
    calls = []

    def lost(*args):
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(providers, "submit", lost)
    assert dispatch.tick(None)
    assert not dispatch.tick(None)
    with store.connection() as db:
        row = db.execute("select * from public.autoclip_jobs where id=%s", (j["id"],)).fetchone()
        assert (
            row["status"] == "review"
            and len(calls) == 1
            and store.account(db, uid)["credits_reserved"] == 10
        )


def test_upload_ownership_and_validation(tenants, monkeypatch):
    a, b = tenants
    monkeypatch.setattr(gateway, "identity", lambda _: str(a))
    monkeypatch.setattr(
        gateway, "signed", lambda *args, **kwargs: ("https://storage.example/test", "fake-ticket")
    )
    monkeypatch.setenv("REGULAR_STORAGE_GIB", "1")
    c = TestClient(api.app)
    h = {"Authorization": "Bearer alice"}
    file = c.post("/v1/uploads", json={"name": "podcast.mov"}, headers=h)
    assert file.status_code == 200 and file.json()["path"].startswith(str(a) + "/uploads/")
    assert c.post("/v1/uploads", json={"name": "2.mov"}, headers=h).status_code == 409
    monkeypatch.setenv("RUNPOD_API_KEY", "test")
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "testing")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "4")
    invalid = order(
        capability="runpod-clip", prompt="", seconds=100, source_path=f"{b}/uploads/b.mp4"
    )
    assert c.post("/v1/jobs", headers=h, json=invalid.model_dump(mode="json")).status_code == 404
    good = order(
        capability="runpod-clip",
        prompt="",
        seconds=100,
        youtube_video_id="01234567890",
        sponsor_ranges=[{"start": 10, "end": 20}],
    )
    assert c.post("/v1/quote", headers=h, json=good.model_dump(mode="json")).json()["credits"] == 8
    for args in (
        {"youtube_video_id": "not-a-real-url.com"},
        {"sponsor_ranges": [{"start": 19, "end": 10}]},
    ):
        assert (
            c.post(
                "/v1/quote", headers=h, json={**good.model_dump(mode="json"), **args}
            ).status_code
            == 422
        )


def test_price_ceiling_expired_tier_and_private_source(tenants, monkeypatch):
    a, b = tenants
    with store.connection() as db:
        with pytest.raises(HTTPException, match="estimate changed"):
            store.reserve(db, a, order(max_credits=2), True)
        assert store.account(db, a)["credits_available"] == 20
        db.execute(
            (
                "update public.autoclip_accounts set paid_until=now()-interval '1 day' "
                "where user_id=%s"
            ),
            (b,),
        )
        with pytest.raises(HTTPException, match="subscription"):
            store.reserve(db, b, order(funding="byok"), True)


def test_async_provider_receipts_and_worker_contract(tenants, monkeypatch):
    import httpx

    a, _ = tenants
    monkeypatch.setenv("RUNPOD_GENERATION_ENDPOINT_ID", "wan-test")
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "clip-test")
    monkeypatch.setattr(
        gateway, "signed", lambda path, **opts: ("https://storage.example/" + path, "test")
    )
    cases = [
        (
            "runpod-video",
            {"prompt": "A clay airplane", "aspect": "9:16", "seconds": 5},
            "generate-video",
        ),
        (
            "runpod-scene",
            {"source_path": f"{a}/uploads/a.mp4", "seconds": 5, "aspect": "16:9", "prompt": "clay"},
            "animate-scene",
        ),
        (
            "runpod-clip",
            {
                "youtube_video_id": "abcdefghijk",
                "seconds": 60,
                "aspect": "9:16",
                "prompt": "",
                "sponsor_ranges": [{"start": 2, "end": 8}],
            },
            "clip",
        ),
    ]
    for kind, data, op in cases:
        seen = []

        def deliver(req, seen=seen):
            import json

            seen.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "receipt-1"})

        job = {"id": uuid4(), "user_id": a, "capability": kind, "payload": data}
        with httpx.Client(transport=httpx.MockTransport(deliver)) as client:
            receipt, res = providers.submit(client, job, "test")
        body = seen[0]["input"]
        assert receipt == "receipt-1" and res is None and body["operation"] == op
        assert body["output_path"] == providers.outpath(job) and "test" not in body
        if op == "clip":
            assert "source_url" not in body and body["sponsor_ranges"] == data["sponsor_ranges"]
        else:
            assert body["output_seconds"] == 5


def test_checkout_and_topup_replay(tenants, monkeypatch):
    a = tenants[0]
    calls = []
    for name, value in {
        "STRIPE_API_KEY": "sandbox",
        "STRIPE_WEBHOOK_SECRET": "secret",
        "WEB_ORIGIN": "https://studio.example",
        "STRIPE_PRICE_TOPUP": "price_bundle",
        "GRANT_TOPUP": "35",
    }.items():
        monkeypatch.setenv(name, value)
    cust = "cus_" + a.hex
    sid = "cs_" + a.hex

    def fake(method, route, **opts):
        calls.append(route)
        if route == "customers":
            return {"id": cust}
        if route == "checkout/sessions":
            return {
                "id": sid,
                "url": "https://checkout.stripe.com/c/pay/" + sid,
                "expires_at": 2220000000,
            }
        if route.startswith("checkout/sessions/"):
            return {"data": [{"price": {"id": "price_bundle"}, "quantity": 1}]}
        if route == "billing_portal/sessions":
            return {"url": "https://billing.stripe.com/session/test"}
        raise AssertionError(route)

    monkeypatch.setattr(billing, "stripe", fake)
    with store.connection() as db:
        c = billing.checkout(db, a, "topup", uuid4())
        assert c == billing.checkout(db, a, "topup", uuid4())
        assert calls.count("checkout/sessions") == 1
        assert billing.portal(db, a)["url"].startswith("https://billing.stripe.com/")
        received = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": sid,
                    "mode": "payment",
                    "payment_status": "unpaid",
                    "customer": cust,
                }
            },
        }
        billing.recognize(db, received)
        assert store.account(db, a)["credits_available"] == 20
        received["data"]["object"]["payment_status"] = "paid"
        billing.recognize(db, received)
        billing.recognize(db, received)
        assert store.account(db, a)["credits_available"] == 55


def test_provider_text_image_and_video_edit_contracts(tenants, monkeypatch, tmp_path):
    import base64
    import json
    import subprocess

    import httpx

    a = tenants[0]
    for name, value in {
        "OPENAI_IMAGE_MODEL": "gpt-image-1",
        "OPENAI_TEXT_MODEL": "demo",
        "ANTHROPIC_TEXT_MODEL": "demo",
        "GEMINI_TEXT_MODEL": "demo",
    }.items():
        monkeypatch.setenv(name, value)
    source = tmp_path / "source.mp4"
    image = tmp_path / "source.png"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-frames:v", "1", str(image)], check=True
    )
    monkeypatch.setattr(
        providers, "source_file", lambda client, job, dest: dest.write_bytes(source.read_bytes())
    )
    recorded = []
    captured = []

    def call(req):
        recorded.append((req.url.host, req.url.path))
        route = req.url.path
        if route.endswith("/responses"):
            data = {"output": [{"content": [{"type": "output_text", "text": "a title"}]}]}
        elif route.endswith("/messages"):
            data = {"content": [{"type": "text", "text": "a title"}]}
        elif route.endswith(":generateContent"):
            data = {"candidates": [{"content": {"parts": [{"text": "a title"}]}}]}
        elif route.endswith("/images/edits"):
            assert b"image/png" in req.content
            data = {"data": [{"b64_json": base64.b64encode(image.read_bytes()).decode()}]}
        elif route.endswith("/generate-upload-url"):
            data = {
                "upload_url": "https://upload.example/media",
                "public_url": "https://cdn.example/muted.mp4",
            }
        elif req.url.host == "upload.example":
            assert "Authorization" not in req.headers
            mute = tmp_path / "muted.mp4"
            mute.write_bytes(req.content)
            info = subprocess.check_output(
                ["ffprobe", "-v", "quiet", "-show_streams", "-of", "json", str(mute)]
            )
            assert [s["codec_type"] for s in json.loads(info)["streams"]] == ["video"]
            data = {}
        elif route.endswith("/video-edit"):
            data = {"request_id": "render-123"}
            assert json.loads(req.content)["video_url"] == "https://cdn.example/muted.mp4"
        else:
            raise AssertionError(req.url)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(gateway, "store_image", lambda path, raw: captured.append((path, raw)))
    for kind in (
        "openai-copy",
        "anthropic-copy",
        "gemini-copy",
        "openai-thumbnail-edit",
        "higgsfield-edit",
    ):
        job = {
            "id": uuid4(),
            "user_id": a,
            "capability": kind,
            "payload": {"seconds": 3, "prompt": "paper cut", "aspect": "16:9"},
        }
        with httpx.Client(transport=httpx.MockTransport(call)) as client:
            receipt, result = providers.submit(client, job, "mock")
        if kind.endswith("copy"):
            assert result == {"text": "a title"}
        if kind == "openai-thumbnail-edit":
            assert result["path"] == captured[-1][0]
            # PNG IHDR width and height.
            assert (
                int.from_bytes(captured[-1][1][16:20], "big"),
                int.from_bytes(captured[-1][1][20:24], "big"),
            ) == (1280, 720)
        if kind == "higgsfield-edit":
            assert receipt == "render-123"


def test_refund_before_grant_dispute_reinstatement_and_spent_balance(tenants, monkeypatch):
    from datetime import UTC, datetime, timedelta

    a = tenants[0]
    cust = "cus_" + a.hex
    payment = "pi_" + a.hex

    def refund(cents, t):
        return {
            "type": "charge.refunded",
            "created": t,
            "data": {
                "object": {"customer": cust, "payment_intent": payment, "amount_refunded": cents}
            },
        }

    def dispute(kind, t, cents=800):
        return {
            "type": "charge.dispute." + kind,
            "created": t,
            "data": {"object": {"charge": "ch_test", "amount": cents}},
        }

    def mockstripe(method, route, **kw):
        assert route == "charges/ch_test"
        return {"customer": cust, "payment_intent": payment}

    monkeypatch.setattr(billing, "stripe", mockstripe)
    with store.connection() as db:
        db.execute(
            (
                "update public.autoclip_accounts set "
                "stripe_customer=%s,credits_available=0,tier='free',paid_until=null "
                "where user_id=%s"
            ),
            (cust, a),
        )
        billing.recognize(db, refund(200, 1))
        billing.recognize(db, refund(200, 1))
        store.grant(
            db,
            a,
            "invoice:" + payment,
            100,
            "pro",
            datetime.now(UTC) + timedelta(days=30),
            payment_id=payment,
            amount_paid=1000,
        )
        assert store.account(db, a)["credits_available"] == 80
        store.balance_change(db, a, -70)
        billing.recognize(db, dispute("funds_withdrawn", 3))
        account = store.account(db, a)
        assert (account["credits_available"], account["credit_debt"], account["tier"]) == (
            0,
            70,
            "free",
        )
        billing.recognize(db, dispute("funds_reinstated", 4))
        billing.recognize(db, dispute("funds_withdrawn", 3))
        account = store.account(db, a)
        assert (account["credits_available"], account["credit_debt"], account["tier"]) == (
            10,
            0,
            "pro",
        )
        billing.recognize(db, refund(1000, 6))
        billing.recognize(db, refund(200, 2))
        account = store.account(db, a)
        assert (account["credit_debt"], account["tier"]) == (70, "free")
        store.grant(db, a, "new-purchase", 120, "topup")
        account = store.account(db, a)
        assert (account["credits_available"], account["credit_debt"]) == (50, 0)


def test_queued_expired_entitlement_never_submits(tenants, monkeypatch):
    a = tenants[0]
    calls = []
    monkeypatch.setattr(providers, "submit", lambda *args: calls.append(1))
    with store.connection() as db:
        job = store.reserve(db, a, order(), True)
        db.execute(
            "update public.autoclip_jobs set status='review' where id<>%s and status='queued'",
            (job["id"],),
        )
        db.execute(
            (
                "update public.autoclip_accounts set paid_until=now()-interval '1 hour' "
                "where user_id=%s"
            ),
            (a,),
        )
    assert dispatch.tick(None) and not calls
    with store.connection() as db:
        acc = store.account(db, a)
        assert (acc["credits_available"], acc["credits_reserved"]) == (20, 0)
        assert (
            db.execute(
                "select status from public.autoclip_jobs where id=%s", (job["id"],)
            ).fetchone()["status"]
            == "failed"
        )


def test_runpod_actual_minutes_use_reserved_rate_and_release_difference(tenants, monkeypatch):
    a = tenants[0]
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1.5")
    original = order(
        capability="runpod-clip",
        seconds=600,
        youtube_video_id="12345678901",
        prompt="",
        max_credits=15,
    )
    with store.connection() as db:
        hold = store.reserve(db, a, original, True)
        assert hold["reserved_credits"] == 15
        monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "99")
        job = store.settle(
            db, hold["id"], True, result={"path": providers.outpath(hold), "source_seconds": 62.5}
        )
        assert job["charged_credits"] == 3
        row = store.account(db, a)
        assert (row["credits_available"], row["credits_reserved"]) == (17, 0)
        repeated = store.settle(db, hold["id"], True, result={"source_seconds": 600})
        assert repeated["charged_credits"] == 3


def test_accepted_receipt_polls_without_resubmitting_and_requires_owned_output(
    pg, tenants, monkeypatch
):
    import httpx

    a = tenants[0]
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "testclip")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "2")
    monkeypatch.setenv("RUNPOD_API_KEY", "test")
    with store.connection() as db:
        row = store.reserve(
            db,
            a,
            order(capability="runpod-clip", seconds=180, youtube_video_id="12345678901", prompt=""),
            True,
        )
        db.execute(
            (
                "update public.autoclip_jobs set status='review' where id<>%s and status "
                "in ('queued','running')"
            ),
            (row["id"],),
        )
    calls = []

    def accepted(req):
        calls.append(req.method)
        return httpx.Response(
            200,
            json={"id": "paid-receipt"}
            if req.method == "POST"
            else {
                "status": "COMPLETED",
                "output": {"path": providers.outpath(row), "source_seconds": 60.0},
            },
        )

    monkeypatch.setattr(
        gateway, "signed", lambda *args, **kwargs: ("https://test.invalid/media", "ticket")
    )
    with httpx.Client(transport=httpx.MockTransport(accepted)) as client:
        assert dispatch.tick(client)

        def ready():
            with store.connection() as db:
                db.execute(
                    (
                        "update public.autoclip_jobs set updated_at=now()-interval '1 "
                        "minute' where id=%s"
                    ),
                    (row["id"],),
                )

        ready()
        assert dispatch.tick(client)
        with store.connection() as db:
            r = db.execute(
                "select * from public.autoclip_jobs where id=%s", (row["id"],)
            ).fetchone()
            assert (
                r["status"] == "running"
                and r["charged_credits"] == 0
                and r["provider_id"] == "paid-receipt"
            )
            db.execute(
                (
                    "update public.autoclip_accounts set paid_until=now()-interval '1 "
                    "hour' where user_id=%s"
                ),
                (a,),
            )
        with psycopg.connect(pg[0]) as db:
            db.execute(
                "insert into storage.objects values('autoclip-media',%s,'{}')",
                (providers.outpath(row),),
            )
        ready()
        assert dispatch.tick(client)
    with store.connection() as db:
        r = db.execute("select * from public.autoclip_jobs where id=%s", (row["id"],)).fetchone()
        assert r["status"] == "completed" and r["charged_credits"] == 2
        assert calls == ["POST", "GET", "GET"]


def test_frozen_brand_mix_surcharge_and_duration(pg, tenants, monkeypatch):
    from cloud import production

    a = tenants[0]
    p = uuid4()
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "test")
    monkeypatch.setenv("RUNPOD_API_KEY", "test")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1.5")
    monkeypatch.setenv("CREDITS_RUNPOD_PRODUCTION", "3")
    monkeypatch.setattr(gateway, "identity", lambda _: str(a))
    count = []

    def snap(db, uid, pid):
        assert uid == a and pid == p
        count.append(1)
        return {"intro": {"path": f"{uid}/uploads/test.mp4", "size_bytes": 150}, "gain_db": -22}

    monkeypatch.setattr(production, "snapshot", snap)
    o = order(
        capability="runpod-clip",
        seconds=120,
        youtube_video_id="abcdefghijk",
        prompt="",
        production_preset_id=p,
    )
    c = TestClient(api.app)
    h = {"Authorization": "Bearer test"}
    assert c.post("/v1/quote", headers=h, json=o.model_dump(mode="json")).json()["credits"] == 6
    with store.connection() as db:
        before = store.reserve(db, a, o, True)
        assert before["reserved_credits"] == 6
        retry = store.reserve(db, a, o, True)
        assert retry["id"] == before["id"]
        assert len(count) == 2
        monkeypatch.setenv("CREDITS_RUNPOD_PRODUCTION", "8")
        done = store.settle(
            db, before["id"], True, result={"path": providers.outpath(before), "source_seconds": 30}
        )
        assert done["charged_credits"] == 5
