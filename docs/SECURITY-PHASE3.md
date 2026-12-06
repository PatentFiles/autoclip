# AutoClip — Phase 3 Security Hardening

**Audit date:** December 6, 2026
**Repository:** PatentFiles/autoclip
**Test frontend:** https://autoclip.bolt.host
**Supabase project:** AutoClip, us-west-1 (project reference: ensljgpzjicdasoljrsj)
**Scope:** Hosted Python API, browser, OAuth, Stripe, private Postgres/Storage, provider worker receipts, CI dependencies and secret hygiene.

## Executive assessment

This phase implements controls against unauthorized record deletion, foreign-account job links, webhook replays, unbounded API request bodies, local request bursts, malicious worker metadata, token replay after OAuth failures, unsafe third-party redirect locations and sensitive logging. The changes are tested in disposable local PostgreSQL, not by modifying customer records.

**Do not treat the product as security-certified or production-ready solely from these checks.** The Bolt frontend is hosted separately from the Python API. API hardening is activated only when the updated cloud API and worker services are deployed. Edge-level defenses, real-world provider tests and a production-readiness review remain necessary.

## Changes implemented

| Area | Behavior and safeguards | Files |
| --- | --- | --- |
| Browser dependencies | React Router DOM pinned to patched 7.18.7; npm audit returns zero vulnerabilities. | frontend/package.json; package-lock.json |
| API request limits | ASGI request guard with per-client/global rolling limits, requests grouped by sensitive action, 429 Retry-After. | cloud/security.py; cloud/app.py |
| Request size | JSON limited to 256 KiB; Stripe webhook requests to 512 KiB. Checks actual chunked content before JSON parsing. | cloud/security.py |
| API security headers | X-Content-Type-Options nosniff, X-Frame-Options DENY, Referrer-Policy no-referrer, restrictive Permissions-Policy, no-store on /v1 routes. | cloud/security.py |
| Webhook signature | Stripe HMAC-SHA256 and timestamp check retained; malformed signed JSON returns 400 with generic detail. | cloud/billing.py; cloud/app.py |
| Webhook replay | Durable, private event-id journal with primary key; journal insert and credit mutation commit atomically, failure rolls both back. | cloud/app.py; supabase/migrations/*webhook_event_audit_v1.sql |
| Unknown Stripe event | Unrecognized valid signed events are safely journaled without requiring invoice object fields or modifying credit balances. | cloud/billing.py |
| Least-privilege media access | Browser cannot directly delete projects, sources, recordings or clips; only empty input slots may be deleted without the hosted media-cleanup API. | supabase/migrations/*security_hardening_v1.sql |
| Tenant job links | Composite foreign keys enforce matching user_id for render and thumbnail job references. | supabase/migrations/*security_hardening_v1.sql |
| Indexes | Five targeted FK-side indexes added without altering data. | supabase/migrations/*security_hardening_v1.sql |
| OAuth replay | One-time state deleted and committed before external token exchange; replay after failed exchange rejected. | cloud/integrations.py |
| OAuth and billing redirects | Browser checks exact HTTPS provider/payment hosts and rejects custom ports and credentials. | frontend/src/cloud/CloudIntegrations.tsx; frontend/src/cloud/client.ts |
| Private token storage | Existing AES-GCM owner/provider associated-data binding preserved; encrypted refresh tokens tested. | cloud/core.py; cloud/integrations.py |
| Podcast worker receipt integrity | Validate finite times, owner-approved recording IDs, segments, captions, waveforms, size before settling and saving results. | cloud/receipts.py; cloud/providers.py |
| Project finalization | Removed shadowed Jsonb import causing successful settled podcast job path to fail; retained metadata for timeline. | cloud/studio.py; cloud/providers.py |
| Sensitive logging | Provider exceptions logged by type rather than by exception message, reducing signed-URL/token leakage. | cloud/publishing.py; cloud/automation.py; cloud/monitoring.py; cloud/thumbnails.py |
| Automated security checks | Cloud unit/RLS/worker test job, npm audit, pinned Python package audit and tracked/history secret scan in CI. | .github/workflows/ci.yml; scripts/security_scan.py |

## Live database modifications and verification

Two additive/restrictive changes were applied to the connected Supabase project, after local PostgreSQL tests:

1. `security_hardening_v1`: composite job owner FKs, browser DELETE restrictions and targeted indexes.
2. `webhook_event_audit_v1`: private `autoclip_private.webhook_events` table; backend-only RLS and grants; only event IDs, event types and timestamps saved.

Verification confirmed both job-ownership FKs VALIDATED, direct authenticated DELETE revoked on project/clip/source/recording tables, filled podcast slots protected, webhook journal inaccessible to anon/authenticated but readable by backend, and no pre-existing user rows deleted. The webhook journal started empty.

**No Stripe or Supabase secret keys appear in the frontend source, and secret values were never printed during this audit.** Secret scan detection is a heuristic and is not proof that every possible credential form has been checked.

## Verification baseline

- Desktop Python suite: **428 passed, 24 skipped**.
- Hosted cloud API and worker suite: **91 passed**, including additional security regressions.
- Desktop and hosted React + TypeScript builds: **passed**.
- npm audit (including development packages): **0 vulnerabilities** after React Router upgrade.
- `pip-audit --strict -r cloud/requirements.txt`: **no known vulnerabilities**.
- Developer Python environment: old setuptools upgraded locally; `pip-audit --local` found no known vulnerabilities.
- Secret pattern scan of tracked files and git commit diffs: **no high-confidence findings**.
- Ruff checks for newly added security code: **passed**.
- Bandit heuristic scan of cloud code: **0 high-severity**, one medium-severity warning for fixed-string `FOR UPDATE` SQL construction (parameterized query; not a confirmed injection vulnerability), numerous low-level subprocess and style advisories.
- Live Supabase RLS: existing tenant-isolation read checks passed; two authenticated `SECURITY DEFINER` referral RPCs still trigger adviser warnings but use explicit `auth.uid()` checks.

## Security testing coverage

| Threat | Verified evidence | Remaining validation |
| --- | --- | --- |
| Authentication / sessions | Hosted API gets verified Supabase user identity; forged cookies cannot replace Bearer; Supabase client auto-refreshes the session. | Live sign-in/sign-out, expired session, MFA and revoked-session behavior under target hosting. |
| Authorization / IDOR | Per-user SQL filters, RLS and composite ownership relationships; isolated two-user DB tests. | Full cross-account API workflow with real Supabase sessions in staging. |
| SQL injection | Parameterized psycopg SQL and Pydantic UUID/media paths; invalid inputs rejected in tests. | Automated SAST/DAST and review of remaining non-security-related desktop endpoints. |
| XSS | React escapes displayed values; no `dangerouslySetInnerHTML`/manual HTML insertion found in cloud views. | Actual CSP response header from Bolt/CDN and dynamic link sanitization regression suite. |
| CSRF | Authenticated mutations require Bearer headers, not cookies; Stripe webhook HMAC; OAuth state+PKCE. | Cross-origin tests against the final configured WEB_ORIGIN, edge proxy and real account. |
| SSRF | Fixed supplier API hosts, signed Supabase owned storage URLs, Higgsfield media host allowlist, no arbitrary user URL accepted by ffmpeg. | DNS resolution / redirects and media parser fuzzing; review approved CDN domains. |
| Uploads | Extension allowlist, private signed tickets, one-gigabyte bucket ceiling, owner storage prefix, FFprobe checks, thumbnail 2-MiB post-conversion bound. | File magic/malware scanning, decompression bombs, archive/codec fuzzing and extended multipart uploader. |
| Payment replay | Constant-time Stripe HMAC and five-minute window; DB event journal; key-based idempotency for reserves and grants; replay tests. | Stripe test-mode checkout, refunds, disputed payments and repeated webhook deliveries with production-like latency. |
| Secrets / audit trail | AES-GCM provider tokens, backend-only tables, webhook event journal, sanitized exception logging, git history scan. | Centralized encrypted key management, retention policy, restricted log access and key rotation dry run. |

## Remaining risks and operational prerequisites

**P0 — Host the actual control plane.** The deployed Bolt static frontend is a separate release from the Python API. The local site build previously lacked `VITE_CLOUD_API_URL`; verify live frontend env and a real `/health` response from deployed Python API. Publishing React alone does not deploy the API, dispatcher, automation worker or RunPod workers.

**P1 — Shared edge rate limits.** The new in-process limiter protects one Python process; it is not a distributed lock or multi-replica abuse gate. Deploy a WAF/reverse proxy rate limiter with proper client IP forwarding, JWT-aware quotas, slow-body timeouts and request count limits. Test behind actual Bolt/proxy topology to avoid a shared NAT IP penalizing unrelated users.

**P1 — Static host security headers.** The public Bolt response was observed with HSTS but missing CSP, nosniff, frame-protection, Referrer-Policy and Permissions-Policy. Configure these at the static host/Cloudflare edge and verify with `curl -I`. Set `connect-src` to actual Supabase and cloud API domains; define `img-src` and `media-src` to match private signed media. A CSP `frame-ancestors` directive requires HTTP response headers, not an HTML meta tag.

**P1 — Keep payment/OAuth/media HTTP outside database locks.** Several Stripe checkout, provider refresh, upload deletion, referral delivery and thumbnail upload paths still call external services while a DB transaction is open. Use a durable outbox/state machine and short transactions to avoid provider delay, deadlock pressure and ambiguous retries. OAuth authorization-code exchange was already extracted from the state transaction in this phase; access-token refresh remains a follow-up.

**P1 — Verify signed media + worker content.** Underlying media processing contains FFmpeg and yt-dlp. Keep patching media parsers and verify provider allowlists, URL redirects, total storage use, content-type and stream count during both registration and actual worker dispatch.

**P2 — Review two privileged referral RPCs.** Supabase warns that `public.autoclip_claim_referral` and `public.autoclip_referral_stats` run as `SECURITY DEFINER` and may be executed by authenticated users. Both explicitly read `auth.uid()`, check eligibility/owner, and contain fixed SQL. Do not blindly revoke execution without migrating the referral UI; ideally move internals to a private schema behind audited wrappers.

**P2 — Resolve pre-existing full-repository Python lint failures.** Ruff previously reported ~97 violations, and the existing broad backend lint CI may remain red. The new cloud-security CI job is independent and guards the new hosted security paths; CI success is not assumed until GitHub Actions finishes.

**P2 — Security operations.** Establish account-level MFA strategy, login abuse controls through Supabase Auth, short token lifetime, formal incident response and secret rotation, request ID logs, telemetry, replay dashboards, signed media retention, and backups/restore drills.

## Deployment / verification checklist

1. Deploy code at the Phase 3 hardening commit into the hosted API/dispatcher/automation worker; no provider credentials in frontend `VITE_` variables.
2. Confirm Supabase has both migrations installed with matching local version names and all RLS/privileges intact.
3. Configure `WEB_ORIGIN=https://autoclip.bolt.host` until the custom domain is ready; set actual `CLOUD_API_PUBLIC_URL` and `VITE_CLOUD_API_URL` to HTTPS API origin.
4. On the static host, apply CSP, nosniff, anti-framing, referrer and permissions headers. Avoid broad wildcards for authorization or frame sources.
5. Enforce central per-IP/user/action rate limits with a trustworthy proxy/client IP configuration.
6. In staging, test two accounts, signed upload, film thumbnail, podcast render, timeline editing, credits, Stripe test-mode checkout and webhook replay, Google/Dropbox OAuth, YouTube private upload and publishing.
7. Audit operational logging and webhook event counts, ensure no PII or signed URLs in logs, verify incident alerts and rollback plan.
8. Do not accept customers' paid processing jobs until end-to-end provider, cost and billing ledger results are validated.

## Core commands

```powershell
npm ci
npm run build
npm audit --audit-level=moderate
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/security_scan.py --history
.\.venv\Scripts\python.exe -m pip_audit --strict -r cloud/requirements.txt
```

## Notes on reversibility

The two migrations add a private table, FKs/indexes, and revoke limited DELETE privileges. They do not delete or overwrite customer records. Do not roll back by dropping the webhook journal or tenant constraints; create and test a new forward-fix migration if behavior needs adjustment. Preserve billing replay markers until all Stripe and refund reconciliation is complete.
