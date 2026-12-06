# AutoClip — Phase 6 Production Readiness Audit

**Audit date:** December 6, 2026
**Starting commit:** `dfa5382`, repository `PatentFiles/autoclip`
**Temporary site:** https://autoclip.bolt.host
**Final verdict:** **NO-GO for commercial paid processing.** Local service checks and database restore are tested; the public backend, vendor integrations, active backup retention, operational alerts, and real paid end-to-end flows remain unverified.

## Verified infrastructure

| Requirement | Evidence | Result |
|---|---|---|
| Public site | Bolt hostname returns 200 and a real sign-in screen | Public frontend reachable |
| Database | Supabase AutoClip `ensljgpzjicdasoljrsj`, us-west-1, Postgres 17.12 | ACTIVE_HEALTHY |
| Migration ordering | 13 applied versions match local migration names | Pass |
| DB load snapshot | 13 MB, 60 maximum connections, 9 observed sessions, no idle transactions | Very small workload |
| Media / jobs | 0 Storage objects, 0 jobs and 0 upload queue records | No actual production media load to assess |
| Database advisors | 2 authenticated SECURITY DEFINER referral RPC warnings and 1 overlapping export SELECT policy | Outstanding |
| Railway | Connected account has Content Connect X and Strata, **no AutoClip project** | API deployment unverified |
| Container runtime | Docker daemon unavailable on authorized Windows desktop | Local Docker build blocked |
| Backups | No accessible backup-plan, latest-backup, PITR or retention evidence | Unverified |
| CI | No commit-specific GitHub Actions run found before this phase | Hosted gates unverified |

## New operational hardening (code only, not yet deployed)

- `cloud/operations.py` checks `AUTOCLIP_ENV`, exact private/public key separation, TLS-only PostgreSQL URL, HTTPS origins, stable 32-byte encryption KEK, and `ENFORCE_UNIT_ECONOMICS=1`. The actual API ASGI lifespan rejects invalid production/staging settings on startup. Staging cannot use the published production frontend origin.
- `GET /health` remains fast **liveness**; new `GET /ready` verifies configuration and a real read-only `SELECT 1` against PostgreSQL. It returns generic HTTP 503 on missing configuration or database outage. This is *not* proof that Stripe/RunPod/YouTube are healthy.
- `cloud/Dockerfile` sets `AUTOCLIP_ENV=production`, retains non-root UID 10001, exposes port 8080, adds a Docker `HEALTHCHECK` against `/ready` and suppresses Uvicorn raw URL access logs.
- Safe JSON request logs include timestamp, severity, correlation ID, HTTP method, matched route **template**, response status and duration; raw Authorization, query strings, signed Storage URLs, OAuth codes, user identifiers and webhook bodies are deliberately excluded. Dispatcher and automation share this logger in production.
- `cloud/gateway.py` retries **read-only Supabase Auth GET** at most once for transient transport/429/502/503/504 failures, with 8-second per-attempt timeout. 401/403 fails immediately. Never blindly retry Stripe charges, provider renders or YouTube uploads with ambiguous receipts.
- `cloud/watchdog.py` queries overdue jobs, stale submissions, publishing claims and manual-review backlog, returning aggregate counts and exit codes 0/1/2. It does not change jobs, re-post media or grant credits.
- `packaging/qa/phase6_uptime.py` and `.github/workflows/uptime.yml` provide a five-minute supplemental external HTTPS `/`, `/health` and `/ready` probe. **Not active until repository variable `AUTOCLIP_API_ORIGIN` is set and GitHub Actions actually runs.** This is not a paging or regional HA monitor.
- `.github/workflows/ci.yml` now validates a synthetic production preflight and builds/inspects the real cloud API image in addition to existing tests. Execution on GitHub still requires confirmation.

## Backup and restore (tested locally, not production)

A real `pg_dump -Fc` and `pg_restore` drill was executed against *disposable local PostgreSQL*, restoring a separate database and checking the synthetic owner, project record, composite foreign key, RLS and private webhook schema. No live Supabase rows were exported, changed or deleted.

**Production next steps:** In Supabase Dashboard → Database → Backups, verify actual latest successful backup, retention and PITR entitlement. Restore a real backup into a **new staging/restore project**, never over production. Verify roles and role password restoration, RLS, credits, customer data, OAuth key decryptability and billing reconciliation. Run a documented restore drill quarterly and set realistic, measured RPO/RTO.

**Critical:** Supabase's DB backups include Storage *metadata* but not the actual video/image bytes. Configure separate bucket versioning, off-site object backup or replication and test restoring those files before accepting customer media. Source: https://supabase.com/docs/guides/platform/backups

## Deployment blueprint and scaling

1. **Bolt frontend:** `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`, `VITE_CLOUD_API_URL` injected at actual build time. The Vite config uses root `envDir: '..'`; local `frontend/.env.cloud.local` by itself is not picked up.
2. **Cloud API:** Public HTTPS, secure `WEB_ORIGIN` and `CLOUD_API_PUBLIC_URL`, non-root image, valid restricted DB credentials. Deploy 2 API replicas *after* connection-pooling testing. Use `/ready` for readiness.
3. **Dispatcher:** Supervised `python -m cloud.dispatch`, initially one replica, private provider keys, durable PostgreSQL leases.
4. **Automation:** Supervised `python -m cloud.automation`, initially one replica, publishing queue/manual-review safeguards.
5. **RunPod workers:** Separate CPU/GPU endpoints with spend limits, concurrency ceilings and private time-limited Storage tickets.
6. **Database:** Actual 60-connection limit and new `psycopg.connect` per service operation create exhaustion risk. Add bounded session-pooler/PgBouncer or `psycopg_pool`, then load-test connection usage before horizontal scaling. Per-process rate limiting also requires distributed edge/WAF enforcement.
7. **Static security:** Bolt currently responds with HSTS but missing CSP, nosniff, frame, referrer and permissions response headers. Configure those at the actual CDN/hosting edge, not just the Python API.

## Monitoring and alerts that must still be configured

Connect centralized restricted-access JSON log ingestion, error traces and a real incident destination. Poll every five minutes from more than one region. Page on failed `/ready` probes, payment webhook 5xx, delayed queues, provider timeouts, spending anomalies, missing worker process heartbeat, and repeated manual-review uploads. An empty queue **does not establish that automation is alive**. Set retention and on-call escalation ownership. The GitHub supplemental monitor is not active and cannot substitute for professional uptime and alert routing.

Suggested *targets only, not verified SLAs*: RPO ≤15 minutes, RTO ≤2 hours for paid data, API p95 under 500 ms for lightweight endpoints (excluding GPU work), alert within 10 minutes of sustained outage.

## Dependencies and releases

- Verified in Phase 5: 452 desktop tests with genuine talking-head media, 125 cloud/worker tests, both builds, Ruff, npm audit and pinned cloud Python dependency audit. New Phase 6 operational tests, restore drill and readiness checks must be included in CI.
- **Partially reproducible:** `cloud/requirements.txt` pins direct versions and `npm ci` uses a lockfile, but `python:3.11-slim` and worker base images are mutable tags, worker indirect dependencies/ComfyUI requirements are not fully locked, and GPU models are external. Produce pinned digests, worker lock/constraints, SBOM and container CVE scans before release.
- CI includes a nonblocking mypy step with 37 previously observed desktop typing errors. The frontend and GPU worker were not end-to-end deployed by this audit.
- Promote only a tagged, tested, immutable image with rollback plan. Do not make database destructive changes during rollout. Validate migration versions and prepared backup before any migration.

## Production gate checklist

| Gate | Assessment |
|---|---|
| API config fail-closed, liveness/readiness, redacted JSON logging | Implemented and locally tested; deploy pending |
| Local database logical backup/restore | Passed, isolated test database |
| Actual live DB and Storage backups + measured RTO | Unverified / blocked |
| GitHub CI, Docker cloud image and required branch checks | Configured in repo; hosted runs unverified |
| Monitoring, on-call alerts, dispatcher heartbeat | Code prepared; provider/recipient not configured |
| Database pool, global rate limit, traffic load, capacity | Needs implementation and staging verification |
| Production dependency digests and GPU build lockfiles | Incomplete |
| Full Stripe → private upload → RunPod → private YouTube upload | Not run with real connected services |
| Actual API deployment in connected Railway | Not found |
| Public commercial release | **NO-GO** |

**Highest-leverage next action:** deploy an isolated staging API + dispatcher + automation with securely configured production-like secrets; verify DB and media backups; connect a real alert destination; then run the complete Stripe test-mode and private YouTube rendering/publishing workflow. Only promote when the real staging service is healthy under load.

## Reproduce safely

```powershell
cd C:\Users\Brit\Desktop\autoclip
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase6_backup_restore.py -q
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase6_operations.py -q
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase6_watchdog.py -q
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase6_uptime.py -q
npm run build
npm audit --audit-level=moderate
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

No live payments, provider charges, customer projects or customer media were modified as part of this readiness audit.
