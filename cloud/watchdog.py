"""Read-only queue health snapshot for a supervised operations/alerting job.

Do not publish job IDs, customers, titles or provider receipts to monitoring
systems. A zero-queue status does NOT prove the worker process is alive; use
platform process uptime and external HTTP readiness monitoring as well.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from . import store
from .operations import require_deployment_configuration


def queue_snapshot() -> dict:
    with store.connection() as db:
        jobs = db.execute(
            "select "
            "count(*) filter (where status='queued' "
            "and created_at<now()-interval '30 minutes') as overdue_queued,"
            "count(*) filter (where status='submitting' "
            "and updated_at<now()-interval '20 minutes') as stale_submitting,"
            "count(*) filter (where status='running' "
            "and updated_at<now()-interval '90 minutes') as stale_running,"
            "count(*) filter (where status='review') as pending_review "
            "from public.autoclip_jobs"
        ).fetchone()
        uploads = db.execute(
            "select "
            "count(*) filter (where status='publishing' "
            "and claimed_at<now()-interval '4 hours') as stalled_uploads,"
            "count(*) filter (where status='review') as upload_review,"
            "count(*) filter (where status='scheduled' "
            "and scheduled_at<now()-interval '30 minutes') as overdue_scheduled "
            "from public.autoclip_upload_queue"
        ).fetchone()

    metrics = {key: int(value or 0) for result in (jobs, uploads) for key, value in result.items()}
    critical = (
        "overdue_queued",
        "stale_submitting",
        "stale_running",
        "stalled_uploads",
        "overdue_scheduled",
    )
    warnings = ("pending_review", "upload_review")
    state = (
        "critical"
        if any(metrics[k] for k in critical)
        else ("warning" if any(metrics[k] for k in warnings) else "ok")
    )
    return {
        "service": "autoclip-queues",
        "status": state,
        "timestamp": datetime.now(UTC).isoformat(),
        "counts": metrics,
    }


def main() -> int:
    require_deployment_configuration()
    try:
        result = queue_snapshot()
    except Exception as exc:
        # Type only, never database connection strings or error details.
        result = {
            "service": "autoclip-queues",
            "status": "critical",
            "error_type": type(exc).__name__,
        }
    print(json.dumps(result, separators=(",", ":")))
    return {"ok": 0, "warning": 1, "critical": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
