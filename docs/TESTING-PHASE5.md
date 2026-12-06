# AutoClip Phase 5 — Complete Regression Test Report

**Date:** December 6, 2026
**Target repository:** `PatentFiles/autoclip`
**Audited starting commit:** `65d9512bcf55c7fa9cff87a3019136e30b920d04`
**Public test site:** https://autoclip.bolt.host
**Local host:** Authorized Windows desktop, Edge 158, Chromium 159, Firefox 159, WebKit 27.2
**Safety boundaries:** No user account, customer asset, production credit, webhook, Stripe payment or social post was modified. Database integration runs used **isolated disposable PostgreSQL**. Real browser smoke covered **unauthenticated** site surfaces; backends and external providers were not mocked into the actual product.

## Executive verdict

**Verified local tests pass, but end-to-end production signoff is not yet possible.**

- **Desktop Python unified full suite:** **452 passed, 0 skipped, 0 failed**, genuine recorded speech/face media enabled. A separate no-media baseline was 428 passed and 24 skipped.
- **Desktop application coverage, all 452 tests with real media:** **73% combined**, **77% statements**, **58% branches**. Cloud-only application remains at 56% combined.
- **Cloud API + worker Python**: 125 passed, including 19 additional Phase 5 API contract, migration and real transaction concurrency tests.
- **Cloud APPLICATION coverage (excluding test code)**: **56% combined**, **60% statement** and **44% branch**; critical publishing, studio, monitoring, and automation paths remain under-tested.
- **Real browser smoke**: 40 of 40 pass (compiled + public Bolt, Edge/Chromium/Firefox/WebKit, five viewport widths).
- **Repeatable CI-browser check**: 15 of 15 pass (local synthetic-public-auth build in Chromium/Firefox/WebKit, five widths).
- **Accessibility**: axe-core automated WCAG 2.0/2.1 A/AA checks on the unauthenticated sign-in and preview screens at 390 and 1440 pixels reported zero violations; not a substitute for manual or authenticated-page audits.
- **Desktop UI QA**: 4 of 4 current scripts pass after updating a stale assertion that demanded the removed Thumbnail tab.
- **Production bundles**: both desktop and Bolt builds, including TypeScript compilation, pass. One non-fatal oversized JS chunk warning persists.
- **Python style**: Ruff lint and formatter checks pass.
- **Supply chain**: npm audit and pinned cloud Python dependency scan report zero known vulnerabilities; high-confidence secret scan of tracked Git and history reports none.
- **Static types**: mypy reports **37 pre-existing typing errors across 24 desktop files**; the existing CI config treats this check as nonblocking.
- **API performance**: In-process FastAPI ASGI stress only; valid responses and throttling pass; external-service latency was not measured.
- **CI hosted execution**: No GitHub Actions runs were returned for the audited commit at the time of the check. New cross-engine and API-load jobs were added to the workflow but require a GitHub run to establish CI success.

## Test coverage matrix

| Area | Tests performed | Actual result | Status |
| --- | --- | --- | --- |
| Desktop unit/integration | `python -m pytest -q -ra` | 452 passed; zero skipped with genuine E2E media | **PASS** |
| Desktop application coverage | `pytest --cov=autoclip --cov-branch` | 73% combined; 77% statements; 58% branches | **BASELINE / gaps remain** |
| Hosted API / GPU workers | `pytest cloud/tests cloud/worker -q` | 125 passed | **PASS** |
| Cloud production code coverage | Branch + line coverage, excluding test modules | 56% combined; 60% statements; 44% branches | **RISK / insufficient for production claims** |
| Transaction concurrency | 12 duplicate reserves; 8 new jobs/parallel cap; 6 competing OAuth callbacks; 8 simultaneous signed Stripe deliveries; 8 publishing claims | 5 dedicated tests passed against isolated PostgreSQL | **PASS** |
| OpenAPI contracts | Desktop API and cloud OpenAPI inspected; 180 desktop and 40 cloud documented HTTP operations; authenticated route declarations and public exceptions checked | Schema checks pass | **PASS** |
| Input and negative API cases | Wrong UUIDs, bad capability, malicious extension, excess email addresses, invalid billing request, owner path validation | Rejected with expected 4xx responses | **PASS (isolated)** |
| Authentication expiry and outage | Synthetic Supabase Auth service returns 401 and raises transport timeout | 401 and sanitized 503 responses; no database activity | **PASS (controlled failure)** |
| Authorization and IDOR | Two-user tenant and private RLS tests, forbidden browser deletes, JWT bearer requirements | Cross-owner reads and unauthorized actions denied | **PASS (isolated)** |
| Database migration stack | 13 local SQL migrations applied from scratch to local PostgreSQL; versions compared with live Supabase migration history | All 13 versions match; constraints and RLS validated | **PASS** |
| Live database security | Read-only Supabase check | 36 of 36 application/private tables have RLS enabled | **PASS for inspected checks** |
| Billing and webhook | Signed HMAC, altered/expired signatures, duplicate concurrent events, double-charge prevention, refunds/reversal rules | Unit/integration and concurrent tests pass | **PASS in test harness** |
| Real provider bill/charge | Stripe test-mode payment + RunPod production job + real signed storage object + YouTube private upload | Not exercised without deployed, connected service credentials | **BLOCKED** |
| Worker media pipeline | Real FFmpeg-based clipping, separate private clip outputs, actual start/end metadata; local publisher receipt tests | Local worker and provider contract tests pass | **PASS (isolated transport)** |
| Full talking-head E2E | Genuine recorded talking-head speech, MediaPipe face tracking, faster-whisper, captions, vertical export, resume | **24/24 passed** with real source media | **PASS (local genuine media)** |
| Legacy UI QA | Hosted workspace + production scripts from the prior auth/preview UI | Both fail on obsolete selectors, not included as current acceptance tests | **HARNESS DEBT** |
| Current desktop UI QA | Navigation, sponsor review, cinema workflow, creative layout and no standalone Thumbnail tab | All 4 scripts passed in isolated fixture server | **PASS** |
| Real browser matrix | Edge, Chromium, Firefox and WebKit; compiled & public site; 320/390/430/768/1440 widths | 40/40, no horizontal overflow or browser JS errors | **PASS (public screens)** |
| CI browser matrix | Three open-source engines, local compilation with test-only PUBLIC Supabase config | 15/15, includes form validity and preview navigation | **PASS locally; CI run pending** |
| Automated WCAG A/AA | axe-core v4.14.1, sign-in + website-preview screens, mobile/desktop | Zero violations detected on tested screens | **PASS (limited scope)** |
| Desktop and cloud production builds | `npm run build`, TypeScript, Vite desktop and Bolt | Both passed | **PASS** |
| npm dependency audit | `npm audit`, including development packages | 0 vulnerabilities | **PASS** |
| Python cloud dependency audit | `pip-audit --strict -r cloud/requirements.txt` | No known vulnerabilities | **PASS** |
| Python source lint and format | `ruff check .`, `ruff format --check .` | Clean | **PASS** |
| Secret scan | Tracked files and committed Git diffs, patterns without outputting secrets | No high-confidence findings | **PASS (heuristic)** |
| Bandit static security | `bandit -r cloud` | 113 LOW, 1 MEDIUM heuristic. MEDIUM is fixed SQL text suffix in parameterized query, not demonstrated SQL injection. | **REVIEW ADVISED** |
| Desktop typing | `mypy backend/autoclip --no-incremental` | 37 errors across 24 files | **FAIL / existing CI nonblocking** |
| Local load and rate limits | 500 GET health at concurrency 30; 150 GET catalog at concurrency 20; 190 catalog requests | No unexpected statuses; limit enforced 180 allowed, 10 HTTP 429 | **PASS (local only)** |
| Production performance/load | Live API + multi-replica worker, GPU, S3, Stripe, Supabase & YouTube at scale | Not run; live processing path not verified | **BLOCKED** |
| Docker deployment | `docker info` | Docker Desktop engine not running/accessible on test machine | **BLOCKED** |
| GitHub CI matrix | Latest `main` commit run lookup | No GitHub Actions runs returned for starting commit; workflow updated for future run | **PENDING** |

## Genuine recorded speech-and-face E2E

**Run:** Existing complete face/speech end-to-end suite executed against real 22.70-second 1920?1080 H.264/AAC interview video featuring a visibly speaking human, not mock frames or a fabricated transcript.

- **Actual processing:** built-in faster-whisper recognizer, MediaPipe face detection, FFmpeg/libass portrait export, caption timing, saved clips and resumable stages.
- **Result:** 24 PASS, 428 deselected when running `pytest -m e2e -q -ra`. The original baseline skipped all 24 only because no `AUTOCLIP_E2E_MEDIA` file was set.
- **Source:** `https://github.com/az9713/chatgpt-video-edit`, sample-videos/burnie-burns-talking-head-improved.mp4, an edited excerpt from the real TSTV interview documented by the upstream creator.
- **Fixture location:** `C:\Users\Brit\Desktop\AutoClip Releases\phase5-genuine-talkinghead.mp4`
- **SHA256:** `f15edccb2f164819ad8d670143dbeaa64af49005d27e51f0df8a6b3fa5e6e256`. This checksum is enforced by the new GitHub media-e2e workflow.
- **CI reproducibility:** Linux `media-e2e` job downloads the same SHA-pinned genuine video and runs all 24 tests without using customer records or keys. GitHub Actions execution is still pending.
- **Scope:** Local real-media proof, NOT confirmation of online RunPod rendering, Stripe checkout or YouTube posting.

## Actual development-machine load metrics

ASGI in-process workload using real FastAPI routes and middleware, no remote provider/network, Windows desktop. Do not interpret these numbers as deployed throughput.

| Local endpoint | Requests | Concurrency | Throughput | p50 | p95 | p99 | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `GET /health` | 500 | 30 | 2,081.2 RPS | 7.76 ms | 19.63 ms | 35.31 ms | 500 × 200 |
| `GET /v1/catalog` | 150 | 20 | 1,002.9 RPS | 11.25 ms | 19.49 ms | 23.50 ms | 150 × 200 |
| Catalog throttle | 190 | Serial | Not benchmarked | — | — | — | 180 × 200, 10 × 429 |

Raw metrics: `C:\Users\Brit\Desktop\AutoClip Releases\phase5-api-load.json`.

## Actual application coverage (test modules excluded)

The initial raw coverage command included test source files and reported 69%; that value would misrepresent production coverage. A second report explicitly omitted `cloud/tests/*` and `cloud/worker/test_*.py`.

- **Application-only combined line+branch:** 55.64% (rounded 56%)
- **Statement coverage:** 60.07% (1,986 covered / 3,306 statements)
- **Branch coverage:** 44.09% (560 covered / 1,270 branches)
- **Critical weak spots:** `cloud/automation.py` 0%, `cloud/reconcile.py` 0%, `cloud/referrals.py` 14%, `cloud/monitoring.py` 16%, `cloud/worker/studio.py` 25%, `cloud/publishing.py` 30%, `cloud/studio.py` 33%, `cloud/integrations.py` 35%, `cloud/thumbnails.py` 39%.
- **Relatively well covered:** credit ledger `cloud/store.py` 92%, security middleware `cloud/security.py` 87%, `cloud/app.py` 85%, pricing 86%, receipts 80%.
- **Artifacts:** `phase5-app-coverage.json` (application only) and `phase5-cloud-coverage.xml` under Desktop > AutoClip Releases.

**Interpretation:** The real worker tests and ledger integrity tests are strong in their specific scope, but 56% is not enough to certify unattended production processing or publishing. Prioritize reconciliation, publishing state transitions, OAuth refresh/revoke, long-form studio edits and billing edge cases before accepting live workloads.

## Desktop application coverage

The final unified desktop suite (452 tests with genuine speaking-face media) was measured using `pytest --cov=autoclip --cov-branch`, excluding the test source code:

- **Application-only combined line+branch:** 72.86% (rounded 73%)
- **Statement coverage:** 77.05% (9,513 covered of 12,347 statements)
- **Branch coverage:** 58.08% (2,034 covered of 3,502 branches)
- Weakest components by combined coverage include the CLI 0%, speech highlight selection 15%, speaker reframing 16%, transcription pipeline 17%, provider adapters approximately 24?36%, scene detection 25%, face reframing 37%, and job queue 43%.
- Artifacts: baseline and full-media coverage XML/JSON, including phase5-desktop-coverage-full.xml and phase5-desktop-coverage-full.json, in Desktop > AutoClip Releases.

**Interpretation:** Genuine local face/speech E2E now passes. A high passing count still does not establish that external provider APIs, hosted payments, or actual customer workflows are deployed or healthy. Connected-service staging tests remain essential.

## Browser / accessibility artifacts

- Four engines, five widths, compiled local + public Bolt: **40/40 passed**.
- The separate local CI mode (Chromium/Firefox/WebKit) with explicit valid-looking test-only PUBLIC Supabase auth config: **15/15 passed**.
- The axe-core script executed and reported passes (12 rules on login, 16 on public tour) and zero violations in tested scans.
- No browser exceptions or horizontal overflow recorded.
- Evidence files are saved locally under `C:\Users\Brit\Desktop\AutoClip Releases`:
  - `phase5-cross-browser-results.json`
  - `phase5-ci-browser-local.json`
  - `phase5-browser-evidence\` (actual browser screenshots)
- The public Bolt site responded 200 and served a real sign-in screen in all engines. Website-preview controls were navigated in real browsers without authenticating or writing production data.

## CI changes

New repeatable checks added to `.github/workflows/ci.yml`:

1. **Cloud security job** continues running the isolated PostgreSQL and hosted worker tests and additionally performs the local ASGI load/rate-limit check, uploading a benchmark JSON artifact.
2. **Browser QA job** creates a static hosted build with **synthetic public configuration only**, installs pinned Playwright and browser engines on Linux, runs Chromium/Firefox/WebKit smoke at five widths, injects the pinned axe-core accessibility library, fails if sign-in, responsiveness or automated accessibility expectations break, and uploads screenshots/JSON.
3. **Genuine-media E2E job** on Linux downloads the 22.7-second spoken interview with SHA-256 verification, installs the actual audio/face/FFmpeg dependencies and executes the 24 full-pipeline tests with a JUnit artifact.
4. The `axe-core` dependency is pinned as a development-only package; the user-facing production bundle does not import it.

These are not simulated payments or media integrations: browser CI deliberately does not claim authenticated Stripe, RunPod, or YouTube workflows work. It checks real browser behavior on the built site without touching a customer account.

## Production distribution artifact smoke test

Built the actual Python release wheel from the repository using `uv build --wheel`. The artifact was validated using `zipfile.ZipFile`:

- `autoclip-0.1.0.dev0-py3-none-any.whl` generated successfully.
- **119 wheel members**, including **95 Python modules**, the compiled desktop HTML index and **two JavaScript chunks**.
- **Zero private .env files** included in the wheel.
- The wheel is saved outside the repository at `C:\Users\Brit\Desktop\AutoClip Releases\phase5-python-package\`.
- This does not replace running a Docker image, deploying the server, checking API readiness, or verifying the final service behind a reverse proxy. The local Docker engine is currently unavailable.

## Outstanding high-impact risks

**1. Missing live backend integration proof.** The test frontend loads and sign-in UI is real, but the local frontend environment shows `VITE_CLOUD_API_URL` empty. The Vite config uses root `envDir: '..'`, so a `frontend/.env.cloud.local` file is ignored unless its public keys are injected as process environment variables. The live Bolt bundle's backend URL could not be verified as a working authenticated API connection. Deploy the cloud API, dispatcher, automation and GPU RunPod workers and run an actual test-mode account journey.

**2. Incomplete live security headers.** `https://autoclip.bolt.host` returns HSTS, but no CSP, X-Content-Type-Options, X-Frame-Options, Referrer-Policy or Permissions-Policy were observed. This is a static host/Cloudflare/Bolt configuration concern and is not resolved by Python API middleware. Add and verify these at the actual serving edge.

**3. Genuine-media E2E now verified.** All 24 tests in `tests/test_pipeline_e2e.py` passed with a genuine 22.7-second spoken interview showing a visible person (not generated color bars, silent video, or fabricated dialogue). A new CI job downloads the checksum-pinned real video and runs the same tests. Those initial skips are no longer a blocker when the media fixture is supplied.

**4. Desktop mypy backlog.** 37 errors across 24 files (12 missing annotations, 8 assignment mismatches, 7 union/optional attributes, others). Not a current runtime test failure; resolve and remove `continue-on-error` when checked.

**5. Legacy hosted preview QA scripts.** `packaging/qa/hosted_workspace_qa.py` and `production_cloud_qa.py` expect the previous login/project UI and controlled backend stubs; they fail current selectors. Rebuild those as fully authenticated staging browser tests rather than silently converting old tests into fake passes. Current public browser coverage comes from `phase5_cross_browser.py` instead.

**6. Container and hosted CI.** Docker daemon unavailable; GitHub Actions run lookup returned no runs for the audited commit. This report does not claim successful GitHub Linux/macOS/Windows matrix jobs until actual Actions results are read.

**7. Production code coverage is too low.** Application-only cloud coverage is 56% combined, and 44% of branches. Focus next on remote-provider failure paths, OAuth refresh, publishing recovery, studio processing and operator reconciliation. Do not use inflated test-inclusive coverage as a release metric.

**7. Live load/third-party recovery.** Distributed rate limits, live streaming uploads, provider timeouts and recovery, Supabase capacity, Stripe test checkout/replay and YouTube private uploading need end-to-end staging data. Current controlled integration tests check handling logic but cannot prove remote credentials, provider quotas, or production operations.

## Reproduce the verified checks

```powershell
cd C:\Users\Brit\Desktop\autoclip

.\.venv\Scripts\python.exe -m pytest -q -ra
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q -ra
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase5_concurrency.py -q
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_phase5_contracts_migrations.py -q

npm ci --no-audit --no-fund
npm run build
npm audit --audit-level=moderate

.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pip_audit --strict -r cloud/requirements.txt
.\.venv\Scripts\python.exe scripts/security_scan.py --history

.\.venv\Scripts\python.exe packaging/qa/phase5_api_load.py --output "C:\Users\Brit\Desktop\AutoClip Releases\phase5-api-load.json"

# The real spoken interview is in the local user-owned QA releases folder.
$env:AUTOCLIP_E2E_MEDIA = "C:\Users\Brit\Desktop\AutoClip Releases\phase5-genuine-talkinghead.mp4"
.\.venv\Scripts\python.exe -m pytest -m e2e -q
```

For the cross-browser test, install the pinned `playwright` version and matching browsers (`python -m playwright install chromium firefox webkit`), then run:

```powershell
python packaging/qa/phase5_cross_browser.py --folder dist --axe node_modules/axe-core/axe.min.js --output "C:\Users\Brit\Desktop\AutoClip Releases\phase5-cross-browser-results.json"
```

## Risk classification

**Verified quality:** unit tests, isolated integration/auth/tenant/migration/concurrency, API contracts, rendering worker file outputs, public browser responsive rendering, automated unauthenticated WCAG checks, local API health and throttle behavior, reproducible builds, dependency and high-confidence secret scans.

**Not cleared:** real signed-in browser account through API and all production integrations, live billing, remote OAuth/publishing, production load, Docker image execution, CI Actions matrix, static-site security headers, existing mypy errors.

**Verdict:** Local release validation passed in its tested scope; full commercial production signoff is **blocked** by the explicit items above. Never use browser mock data or local ASGI performance as proof that external providers are live.
