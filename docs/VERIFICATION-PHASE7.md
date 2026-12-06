# AutoClip — Phase 7 Final Verification and Mobile/Podcast Repair

**Date:** December 6, 2026
**Repository:** `PatentFiles/autoclip`
**Starting commit:** `407ca9a0d22527cf6518446be152df796471dde7`
**Public test frontend:** https://autoclip.bolt.host
**Audit screenshot:** User-provided 442×762 portrait capture of compressed logged-in workspace on mobile.
**Verdict:** Local code/UI/backend regressions addressed below are verified; **enterprise readiness and live paid processing remain unverified**.

## Requested fixes — root causes, actual corrections and verification

| Defect | Root cause in source | Implemented correction | Verification |
| --- | --- | --- | --- |
| Always-visible sidebar on mobile | Workspace CSS retained a 46–48px fixed sidebar and compressed account controls into a narrow header | Mobile (<=720px) gets a header hamburger, off-canvas navigation with actual labels, backdrop, Close and Escape actions, route-change closure, keyboard focus handling and hidden/inert state. Desktop sidebar unchanged. | Real Chromium, Firefox and WebKit at 320/390px; Chromium 768/1280px desktop/tablet preserved; no horizontal overflow or header action collisions. |
| Header/profile/credits/Upgrade overlap | Desktop profile label and top actions shared insufficient horizontal space | Two-row 102px phone header (144px with search); profile/sign-out moved to the mobile drawer; credit/Upgrade remain usable. | Browser DOM bounding-box tests at 320px and 390px; no overlapping action hit boxes. |
| Clicking Add microphone did not open a local/phone file browser | Add action inserted an empty Supabase input slot, not a native file chooser | Clicking `+ Add microphone` or `+ Add camera` now activates a real `<input type=file>` synchronously. After file selection, the app creates/reuses the appropriate owner-scoped slot and uses existing signed upload and recording registration routes. An explicit `Add empty ... slot` control preserves the original slot-first workflow. | Real Playwright `expect_file_chooser` and set_files for 2 audio recordings + camera footage. |
| Existing mic Upload button was dead | Input was `hidden disabled={busy || !configured}`; when the hosted API was unavailable the button was impossible to activate | Full-size visually transparent native file input overlays its button with a 44–48px touch target; disabled only while busy. Choosing the same file again works. | Native file chooser verified across Chromium, Firefox and WebKit and mobile widths. |
| Picking a file while API is unavailable gave no actionable indication | Disabled control hid dependency rather than explaining it | Device picker still opens. After selection a visible `role=alert` explains that the secure cloud API and `VITE_CLOUD_API_URL` are required. No synthetic project, storage object or fake success is written. | Actual isolated browser test with build containing `VITE_CLOUD_API_URL=''`: Chromium 320px and WebKit 390px both open OS chooser, then display truthful error and make zero processing/upload requests. |
| Existing audio recording could be incorrectly linked to camera slot with unhandled Postgres exception | `cloud/studio.py` existing-recording branch linked before checking requested camera/mic media type | Media-type comparison returns HTTP 422 for mismatched slot before attempting SQL update; normal audio-only microphone registration still accepted. | 2 disposable PostgreSQL/FastAPI tests with an actual valid generated WAV file and actual FFprobe duration; foreign-user and missing-storage cases checked. |
| Accessibility issues in new upload/header | Primary upload labels inherited pale text over orange buttons; credit button ARIA name did not include visible credit count | Contrasting dark upload text and credit ARIA label matching the visible amount. | Automated axe-core WCAG 2.0/2.1 A/AA on authenticated podcast page: zero detected violations in checked Chromium/Firefox/WebKit mobile and Chromium desktop runs. |

## Actual test results

| Test | Execution | Status |
| --- | --- | --- |
| Desktop full Python suite with real recorded talking-head media | `pytest -q` with `AUTOCLIP_E2E_MEDIA` pointing to verified genuine audio/video | **452 passed, 0 failed, 0 skipped** |
| Cloud API and worker suite | `pytest cloud/tests cloud/worker -q`, including Phase 7 backend tests | **148 passed, 0 failed, 0 skipped** (includes three CI configuration regressions) |
| New real PostgreSQL audio upload contract | 1 real WAV/FFprobe + owner auth, private upload ticket/recording, missing object and camera type guards | **2 passed**, included above |
| Native browser upload flows | Real file choosers, 2 mics + camera, navigation+layout; Chromium 320/390/768/1280, Firefox 320/390, WebKit 320/390 | **8 browser/viewport cases passed** in isolated frontend transport |
| API-not-configured picker | Native chooser still opens + truthful error/no storage or project upload, Chromium 320 and WebKit 390 | **2 cases passed** |
| Authenticated podcast WCAG automated audit | axe-core A/AA at Chromium 320/390, Firefox 390, WebKit 390, Chromium 1280 | **0 violations detected**, 26–27 checks passed per screen |
| Desktop UI feature smoke | `packaging/qa/creative_layout_qa.py`: 14 sections, keyboard tabs, project/media/library flows at 390 and 1280 | **Passed** |
| Production frontend builds + TypeScript | `npm run build` (desktop and Bolt) | **Passed**, bundle chunk size warning remains |
| Security scans | `npm audit --audit-level=moderate`, `pip-audit --strict -r cloud/requirements.txt`, tracked-history secret scan | **No known dependency vulnerabilities/credential patterns** in the scanned scope |
| Python lint/format | `ruff check .`; `ruff format --check .` | **Passed** |
| GitHub hosted Actions for new commit | Run lookup | **Pending/unverified**, no local test substitutes for hosted CI |
| Actual live Supabase Storage file upload from public domain | Requires HTTPS API deployment, server auth, paid user account and signed Storage ticket | **Not tested; blocked** |
| Live Stripe/RunPod/YouTube and multireplica scaling | Requires configured paid services and production-like staging | **Not tested; blocked** |

**Testing boundaries:** Browser QA uses actual Chromium, Firefox and WebKit UI controls and native file choosers. Outbound Supabase Auth/Storage and hosted API requests are intercepted with an isolated stateful fixture to prove order and correctness of the frontend protocol, *not* live storage success. Separately, backend tests use actual isolated PostgreSQL and real WAV/FFprobe, without production customer modifications.

## Regression protection and user-data safety

- New browser QA script `packaging/qa/phase7_mobile_podcast_qa.py` covers phone/desktop navigation, toggling and closing hamburger menu, navigating to projects, header layout, all three native picker paths, server request ordering, WCAG and offline-API behavior.
- New backend test `cloud/tests/test_phase7_podcast_upload.py` covers user ownership, valid audio, missing storage and wrong camera slot type. The actual production API and Supabase storage permissions are unchanged.
- CI browser-qa job now builds a synthetic-public-config fixture, runs mobile/desktop picker interactions in three browser engines and then separately builds with no API URL to keep the original regression from recurring.
- Existing camera/microphone names, mix roles, links, manual offsets, optional thumbnail, editing settings, credits and external integration permissions remain unchanged.
- No changes to live Supabase schemas, credits, billing or customer media. No production deployment or secret rotation.

## Coverage and security findings (last measured Phase 5 and 6)

- **Desktop application:** 73% combined statement/branch coverage, 77% statements, 58% branches with genuine-media tests.
- **Cloud application:** 56% combined coverage, 60% statements, 44% branches; low-covered publishing/studio/integrations/automation still require more tests.
- **Desktop mypy baseline:** 37 previously reported type-checker errors across 24 files, not fixed as part of this targeted UI repair.
- Supabase previously reported 2 authenticated SECURITY DEFINER referral function warnings and one overlapping permissive SELECT policy. These require review.
- Static hosted response previously lacked CSP and several recommended security headers; HSTS was present. The code changes in this phase do not change CDN/hosting headers.
- JavaScript bundle warning for >500KB chunks remains, despite successful builds.

## Live deployment blockers and operational reality

**The code is not automatically published to Bolt when GitHub main changes.** Republish the current commit to the actual site only with explicit production-deployment authorization. Verify that the mobile hamburger and file picker work on the real device and that the live bundle hash matches the tested source.

**A native file picker opening is not the same as media successfully uploading.** The hosted environment requires `VITE_CLOUD_API_URL` pointing to a real HTTPS API, along with Supabase publishable configuration, secure server credentials, a restricted database login and live media processing workers. Earlier inspections found the local `VITE_CLOUD_API_URL` empty and no AutoClip service in the connected Railway account. Until real API and Storage integration is deployed and tested, the app shows the truthful error after selection.

Existing unimplemented/disabled features (for example certain non-YouTube social publishers, full hosted music video rendering and analytics) remain outside this specific repair and are not represented as functional. Real production backup, alerting, hosted CI, worker uptime, payment and publisher E2E checks remain open under Phase 6.

**Release assessment:** Targeted Phase 7 UI and backend fixes are locally verified; **not enterprise-ready** until full staging deployment and operational signoff.

## Reproduce

```powershell
cd C:\Users\Brit\Desktop\autoclip
$env:AUTOCLIP_E2E_MEDIA = "C:\Users\Brit\Desktop\AutoClip Releases\phase5-genuine-talkinghead.mp4"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q
npm run build
npm audit --audit-level=moderate
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .

# The following browser tests use synthetic public origins and intercepted
# EXTERNAL API calls — never real customer accounts. Configure public QA
# VITE_ values in this shell, then run npm run build:bolt.
python packaging/qa/phase7_mobile_podcast_qa.py --browser chromium --width 320
python packaging/qa/phase7_mobile_podcast_qa.py --browser firefox --width 390
python packaging/qa/phase7_mobile_podcast_qa.py --browser webkit --width 390
# Rebuild without a cloud API URL and run --api-offline to verify truthful
# native file-selection behavior in the missing-backend case.
```

**Evidence:** PNG screenshots and browser run logs saved on the authorized desktop in `C:\Users\Brit\Desktop\AutoClip Releases\phase7-mobile\`.


## Hosted GitHub Actions findings and follow-up repairs

The first Actions run for the Phase 7 commit was actually observed at
https://github.com/PatentFiles/autoclip/actions/runs/47690035680.

- **Cross-browser / WCAG QA:** all hosted steps succeeded, including the live
  browser file chooser, camera/microphone slot interactions, and the missing
  API URL regression cases, in Playwright browser engines on Linux.
- **Frontend:** hosted TypeScript/Vite job succeeded.
- **Cloud security tests:** the runner invoked the `pytest` console script,
  leaving the repository root off `sys.path` in Linux. Test collection failed
  with `ModuleNotFoundError: No module named 'cloud'`. Corrected the workflow
  to use `python -m pytest`, which preserves root import semantics. No
  application or database behavior was altered to cover up this failure.
- **Genuine-media E2E:** Linux MediaPipe failed to load `libEGL.so.1` in
  its headless GitHub runner. Added `libegl1`, `libgles2`, `libgl1`,
  `libglib2.0-0`, and `libgomp1` to Linux CI prerequisite installation.
  Added corresponding EGL/GLES loader packages to the desktop Docker image
  and CPU/GPU worker images so actual face detection has its runtime libraries.
- **Docker image:** the frontend build stage did not copy the authoritative
  `catalog/pricing.json` into its build context, causing TypeScript imports
  to fail while normal checkout builds succeeded. Added the `catalog/` copy
  to the Docker frontend stage before compiling.

**The first hosted CI workflow did not pass as a whole.** The above
environment/container corrections require a **new** hosted CI run before the
Docker and media jobs can be marked green. Linux image availability and remote
provider deployments have not been validated by local Windows builds.


## Hosted CI follow-up: real failures beyond the initial smoke tests

Second hosted GitHub Actions run for commit `d0bca3f`:
https://github.com/PatentFiles/autoclip/actions/runs/47690728043

- **Frontend, hosted browser/WCAG, Ubuntu Python 3.11/3.12, real-media E2E**: passed in GitHub. The media-E2E run validates actual faster-whisper and MediaPipe processing against the pinned interview sample on Linux.
- **Cloud security test job** failed setting up the disposable PostgreSQL test cluster under Linux. Ubuntu's unversioned `postgresql` package selected PostgreSQL 18 instead of production PostgreSQL 17. The fixture also relied on the system Unix-socket location, which can be unwritable to a non-root runner. The workflow now installs `postgresql-17` explicitly; the fixture puts its Unix socket in its own writable temp directory and prints the test server log on startup failures. No live Supabase writes were involved.
- **Docker** failed again after the catalog fix, because the Profiles page also imports `docs/social-connections.md?raw` into the frontend. The Docker frontend build stage now copies `docs/` as well as `catalog/` before building. A static regression checks both imports.
- **macOS backend** had FFmpeg with `ass` properly installed, but a `printf | grep -q` pipeline produced SIGPIPE under GitHub `pipefail`. The workflow now checks the captured FFmpeg filter list using Bash `[[ string =~ regex ]]` without a pipe, preserving strict validation without false failures.

The second run **was not green overall**. Corrections above are source changes awaiting a fresh actual hosted CI run; only that new run can verify Linux startup, the Docker container and macOS completion. The live public Bolt site still serves the older client and has not been deployed in this phase.

Third hosted GitHub CI attempt (commit `be7c5bd`):
https://github.com/PatentFiles/autoclip/actions/runs/47691796585

- Genuine-media Linux E2E passed, as did the frontend job.
- Cloud security stopped at package installation because the current
  `ubuntu-latest` runner used Ubuntu 26.04 (resolute), where the default apt
  repositories did not offer a `postgresql-17` package. This was a runner
  packaging failure before any cloud test could execute.
- Follow-up CI configuration installs the runner's available PostgreSQL
  metapackage, discovers `initdb` dynamically, prints its version and runs
  the **disposable** RLS/migration tests. The authorized Windows test host
  continues to test directly against PostgreSQL 17; the actual Supabase
  project remains on PostgreSQL 17. The `-k` temporary socket fix is retained.
- The updated disposable Windows startup test also avoids collecting pipes
  from `pg_ctl`, because the forked PostgreSQL server inherited them and
  caused `subprocess.communicate` to wait for the server indefinitely.
  Focused local regression testing of Docker inputs, database restoration
  and microphone registration passed **6/6** after that correction.

This third cloud failure does not establish a failure in an actual
production database, and does not grant evidence of a passing hosted cloud
security test. A subsequent CI run must confirm it.

Fourth hosted GitHub CI attempt (commit `963dc1e`):
https://github.com/PatentFiles/autoclip/actions/runs/47692084618

- Hosted cloud tests now launch the disposable PostgreSQL cluster with the
  installed runner version and run **134 tests successfully**. The 11 tests
  exercising genuine FFmpeg and FFprobe media paths failed only because the
  cloud-security job lacked the `ffmpeg` system package. Three tests skipped
  their optional external prerequisites. The workflow now installs FFmpeg and
  the supporting Linux media libraries **without mocking or disabling tests**.
- Authenticated mobile browser and real-media CI remain separate jobs. Their
  success is not substituted for a complete CI run.
- The follow-up FFmpeg installation requires verification in a new hosted CI
  run. No claim of 100% passing CI is made until that run completes.
