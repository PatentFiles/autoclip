"""Real PostgreSQL queue monitoring tests; never assume a shared test DB is empty."""

from __future__ import annotations

from uuid import uuid4

import psycopg

from cloud import watchdog


def test_readonly_snapshot_is_safe_without_worker_heartbeat(tenants):
    result = watchdog.queue_snapshot()
    assert result["service"] == "autoclip-queues"
    assert result["status"] in ("ok", "warning", "critical")
    assert all(isinstance(v, int) and v >= 0 for v in result["counts"].values())
    assert "user_id" not in result and "job_id" not in result


def test_old_processing_job_is_an_operator_alert_not_an_automatic_retry(pg, tenants):
    owner = tenants[0]
    baseline = watchdog.queue_snapshot()["counts"]["overdue_queued"]
    jid = uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_jobs "
            "(id,user_id,request_id,signature,capability,funding,payload,"
            "status,created_at,updated_at,reserved_credits)"
            " values(%s,%s,%s,'queue-health','runpod-clip','company','{}',"
            "'queued',now()-interval '1 hour',now()-interval '1 hour',0)",
            (jid, owner, uuid4()),
        )
    result = watchdog.queue_snapshot()
    assert result["status"] == "critical"
    assert result["counts"]["overdue_queued"] == baseline + 1
    with psycopg.connect(pg[0]) as admin:
        status = admin.execute(
            "select status from public.autoclip_jobs where id=%s", (jid,)
        ).fetchone()[0]
    assert status == "queued", "Monitoring must never resubmit or release paid jobs"
    # Synthetic cleanup only in the disposable test cluster.
    with psycopg.connect(pg[0]) as admin:
        admin.execute("update public.autoclip_jobs set status='completed' where id=%s", (jid,))


def test_review_rows_increment_warning_count_without_customer_identifiers(pg, tenants):
    owner = tenants[0]
    baseline = watchdog.queue_snapshot()["counts"]["pending_review"]
    with psycopg.connect(pg[0]) as admin:
        jid = admin.execute(
            "insert into public.autoclip_jobs "
            "(user_id,request_id,signature,capability,funding,payload,"
            "status,reserved_credits) "
            "values(%s,%s,'review-health','runpod-clip','company','{}','review',0)"
            " returning id",
            (owner, uuid4()),
        ).fetchone()[0]
    result = watchdog.queue_snapshot()
    assert result["status"] in ("warning", "critical")
    assert result["counts"]["pending_review"] == baseline + 1
    assert str(owner) not in str(result)
    with psycopg.connect(pg[0]) as admin:
        admin.execute("update public.autoclip_jobs set status='completed' where id=%s", (jid,))
