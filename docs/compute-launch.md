# CPU cloud processing and desktop companion: launch runbook

## Scope and status

Launch workflows edit existing recordings: highlight clips, synchronized podcasts, and music video arrangements. Hosted processing defaults to CPU. Local GPU acceleration depends on detected hardware and installed codecs; it must never silently redirect a job to a paid cloud provider. AI-generated video remains disabled.

**This runbook is not a record of a completed production launch.** Fill in the release evidence at the end with observed results.

### Initial audit on December 10, 2026, before provisioning

| Component | Observed state |
|---|---|
| Source | `PatentFiles/autoclip`; pre-change main `ef942543b3bb54d3f6875ba2c43925de8fb38f1c` |
| Frontend | `https://autoclip.bolt.host` reachable; this alone does not prove processing |
| Supabase | `ensljgpzjicdasoljrsj`, ACTIVE_HEALTHY, us-west-1 |
| Railway | No AutoClip project in the inspected account; existing projects are unrelated |
| Database login | Restricted group `autoclip_backend` exists; `autoclip_app` login absent |
| Local public env | `frontend/.env.cloud.local` contains project URL/public key, empty API origin; Vite loads env from the repository root instead |
| Server secrets | No AutoClip DB DSN, Supabase server key, or encryption key in inspected application env files/process environment |
| Production renders | Not verified by this audit |

Re-read live configuration after a subsequent deployment. Preserve already configured secrets.

### Resources provisioned during this change

An AutoClip Railway project and empty services have been created. The API domain is reserved. **No successful deployment or health check has yet been recorded here.**

| Resource | Identifier |
|---|---|
| Railway project | `6cfeb5d9-00d7-4630-b341-5e30044e6522` |
| Production environment | `003ac3cf-71d7-4879-ad0d-376eacf686d8` |
| API service | `6d3f92fd-5ce3-4484-b4f1-a7db1ec7a266` |
| CPU worker service | `15547f60-2a97-4e84-967f-8104f93033ed` |
| Frontend service | `6beaec72-48c2-4f2f-ae22-c85afaff6ca5` |
| Reserved API origin | `https://autoclip-api-production.up.railway.app` |
| Reserved frontend origin | `https://autoclip-web-production-33387855.up.railway.app` |

The original Bolt website remains the published origin until a separately verified frontend deployment is ready. A reserved Railway domain must not be presented as a functioning processing API.

## Processing responsibilities

| Component | Responsibility | Credential boundary |
|---|---|---|
| Browser | Account, private uploads, edit decisions, compute choice, preview/download | Public identifiers and customer's session |
| API | User/source/plan validation; online quotes/reservations; scoped media tickets and verified settlement | Restricted DB login, Supabase server key, encryption key; dedicated CPU queue token |
| CPU worker | Claim cloud edits over HTTPS, execute media pipeline, return leased output receipts | Dedicated CPU queue token and assigned media tickets; no DB, Supabase server, encryption or payment credentials |
| Desktop companion | Process only jobs authorized for the paired account/device | Scoped, expiring device token; no user refresh token, DB password or server key |
| Local studio | Edit files already on the computer | Local workspace and explicitly configured provider settings |

Website-linked local jobs still need network access for account coordination and source/output transfer. The independent local studio works with local files. A GPU option does not mean every filter or speech model runs on every GPU.

Local execution consumes **zero company processing credits**. Website account/storage limits still apply. Online CPU jobs keep paid entitlement, quote/reservation, concurrency, and measured-cost checks. Never manufacture a paid subscription or credits to make a smoke test pass.

## Deploy the services

Use an AutoClip-specific Railway project. Keep the repository root as build context: source and assets span several directories.

| Service | Dockerfile | Start command | Exposure |
|---|---|---|---|
| `autoclip-api` | `cloud/Dockerfile` | Image default: `uvicorn cloud.app:app --host 0.0.0.0 --port 8080 --no-access-log` | HTTPS, port 8080, readiness `/ready` |
| `autoclip-cpu-worker` | `cloud/worker/Dockerfile.cpu` | `python -m cloud.cpu_worker` | No public domain; continuously supervised |
| `autoclip-web` | `docker/Dockerfile.web` | Image default: unprivileged nginx | HTTPS, port 8080, liveness `/health` |

Start with one worker, bounded resource allocation, and a recorded runtime limit. Increase concurrency only after testing resource use and lease recovery. The worker polls the API over outbound HTTPS and has no inbound request to wake a sleeping service; keep it continuously running. It never connects to the database.

Configure each service's Dockerfile path separately; leave its root at the repository root. Deploy from the same reviewed commit. The frontend image accepts only public Vite build arguments. Its nginx health check proves static serving, not authenticated processing. Observe terminal deployment success and readiness/runtime logs. A queued build is not a completed deployment.

`python -m cloud.dispatch` remains for separately enabled external-provider operations, not CPU editing. `python -m cloud.automation` handles monitoring/publishing and is unnecessary for manual editing.

## Required API settings

Use `cloud/.env.example` for the API only. Set secrets on that service through the hosting secret manager; do not share the API's complete environment with the media worker.

| Variable | Value/source |
|---|---|
| `AUTOCLIP_ENV` | `production` |
| `AUTOCLIP_EDITING_BACKEND` | `cpu` |
| `AUTOCLIP_CPU_WORKER_ENABLED` | `1` when the worker is deployed/supervised |
| `AUTOCLIP_CPU_WORKER_TOKEN` | Dedicated cryptographically random token, 32–256 ASCII characters without whitespace; share only with the CPU worker |
| `AUTOCLIP_ENABLE_GENERATION` | `0` |
| `SUPABASE_URL` | `https://ensljgpzjicdasoljrsj.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | Actual public key for this project |
| `SUPABASE_SERVER_KEY` | Authorized server/secret key from this project; never expose to clients |
| `DATABASE_URL` | Restricted application login; direct/session-pooler DSN with `sslmode=require` or stronger verification |
| `CREDENTIAL_KEK` | Stable base64-encoded 32-byte key; generate once and securely back up |
| `WEB_ORIGIN` | Intended primary frontend: `https://autoclip-web-production-33387855.up.railway.app` |
| `WEB_ORIGINS` | `https://autoclip.bolt.host` to retain the existing site; comma-separated exact additional HTTPS origins only |
| `AUTOCLIP_DESKTOP_ENABLED` | `1` to allow the supported exact loopback desktop origins on port 8000 |
| `CLOUD_API_PUBLIC_URL` | `https://autoclip-api-production.up.railway.app`; verify deployment before use |
| `ENFORCE_UNIT_ECONOMICS` | `1` |
| `TARGET_GROSS_MARGIN` | Deliberate margin, initially `0.60`; keep validation enabled |

The queue token is independent of Supabase keys and customer/device sessions. Generate it once in a trusted process and transfer it directly to the API and worker secret entries without printing it. Do not put it in Vite settings, desktop packages or public repository variables. Rotate the two services together after active jobs have drained; an interrupted lease must expire or fail safely rather than charge twice.

### CPU worker settings

Use `cloud/.env.cpu.example`. The worker needs only these connection values:

| Variable | Value/source |
|---|---|
| `AUTOCLIP_API_ORIGIN` | `https://autoclip-api-production.up.railway.app` |
| `SUPABASE_URL` | `https://ensljgpzjicdasoljrsj.supabase.co`; public origin used to validate media tickets |
| `AUTOCLIP_CPU_WORKER_TOKEN` | The same dedicated random queue token as the API |

The CPU image supplies `AUTOCLIP_COMPUTE_HARDWARE=cpu`, `AUTOCLIP_WORKER_DIALOGUE_MODE=transcript`, `AUTOCLIP_WORKER_WHISPER_MODEL=small`, `PODCAST_WHISPER_DEVICE=cpu`, `PODCAST_WHISPER_MODEL=small`, and `PODCAST_WHISPER_COMPUTE=int8`. Record model download/cold-start cost separately. Set runtime and resource limits from measured workloads; the image's `WORKER_HARD_TIMEOUT=7200` remains an upper bound, while the assigned manifest may require a shorter timeout.

The worker refuses nonempty `DATABASE_URL`, `CREDENTIAL_KEK`, `SUPABASE_SERVER_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `STRIPE_API_KEY`, `STRIPE_WEBHOOK_SECRET`, or `RUNPOD_API_KEY`. Do not attach project-wide shared secret variables to this service if that would populate those names. It needs neither the Supabase publishable key nor payment/provider credentials.

The worker token authorizes only `/internal/compute/ping`, `/claim`, and the assigned cloud CPU job's heartbeat/completion/failure routes under `/internal/compute/jobs/{id}`. It cannot authenticate to account/project APIs or desktop device routes. Claims return a bounded editing manifest, signed source/output tickets and a per-job lease token. The API checks the lease and storage receipts before settling the ledger. During rendering, the worker renews the five-minute lease every 45 seconds. A missing acknowledgement retries the same receipt without rendering again.

After API readiness succeeds, verify authenticated `POST /internal/compute/ping` from the worker environment using the token already in that environment. Never print the token or place it in a command argument. A successful ping proves queue authorization; only a claimed render, checked output and ledger result prove end-to-end processing.

### Measured cost gates on the API

Legacy capability IDs `runpod-clip`, `runpod-podcast`, and `runpod-music` remain for database/catalog compatibility. Under the CPU backend these IDs do not direct editing jobs to RunPod. Cost-setting names retain compatibility:

| Cost setting | Unit to measure |
|---|---|
| `COST_USD_RUNPOD_CLIP` | Complete direct cost per source minute at supported clip workload |
| `COST_USD_RUNPOD_PODCAST` | Complete direct cost per source minute at supported microphone/camera workload |
| `COST_USD_MUSIC_1080P` | Complete direct cost per finished output minute at 1080p |
| `COST_USD_MUSIC_1440P`, `COST_USD_MUSIC_4K` | Separate measurements per finished output minute at that resolution |

Leave unmeasured costs unset and 6K/8K disabled. Do not copy GPU costs into CPU configuration or invent a low value to open a disabled route. Check the exact release's `cloud/.env.example`, `cloud/pricing.py`, and `cloud/music_video.py`.

### Restricted database credential

Inspect roles/migrations first. Preserve an existing login. Otherwise provision `autoclip_app` as a login with membership in `autoclip_backend`, no superuser, no role/database creation, and no RLS bypass.

Generate its password in a trusted secret-handling process and send it directly to the secret manager. Do not print it or store a password-bearing SQL migration in this public repository. Use the project's actual direct/session-pooler connection format, including pooler username conventions, with TLS. Verify required queue/ledger access through the restricted login.

Connected Supabase tools can retrieve publishable keys but do not expose a server-key retrieval operation in the inspected tool set. A connected management account does not automatically supply application runtime secrets. Securely supply an existing authorized server key to the API's hosting secret entry. Complete this through supported connectors/terminal or a user-provided secret entry; browser access is not part of this launch procedure.

The existing API architecture still requires `SUPABASE_SERVER_KEY`: `cloud/gateway.py` uses it to sign private uploads/downloads and remove owner-validated objects. Customer identity verification uses the public key plus a customer JWT, but that does not replace the API's storage-signing credential. Current storage policies grant customer reads and restricted backend metadata reads, not a replacement asynchronous upload/signing mechanism. Omitting the key, substituting the public key, granting broader storage access or weakening production validation is not a supported configuration. The CPU worker avoids this secret by receiving only scoped tickets from the API.

Generate `CREDENTIAL_KEK` only when no existing valid key is configured. Replacing it without migration makes saved encrypted connections unreadable. Use the same value across API/dispatcher/automation components that decrypt credentials, when those components are deployed. Never give it to the CPU worker or desktop.

Log job IDs, operation types, elapsed time, resource use and outcomes. Exclude signed URLs, tokens, private request bodies and raw provider responses. Preserve disabled raw HTTP access logs.

## Website and desktop configuration

Set `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`, `VITE_CLOUD_API_URL` and `VITE_WEBSITE_URL` in the root build environment and rebuild. Verify the deployed bundle references the intended API and contains no fixture origins such as `cloud.test` or `autoclipqa.supabase.co`.

The companion must bind to loopback, require explicit pairing with the selected website account, reject unrelated origins, and authorize every job. Derive customer identity from verified account tokens. Do not accept unrestricted destination URLs, arbitrary paths, executables or commands from the browser. Revoked/expired authorization must stop future claims.

Apply `supabase/migrations/20261210205035_cpu_and_desktop_compute.sql` before enabling CPU queue claims or the companion. It adds private device records, hashed device tokens and renewable job leases. Registration requires a verified user session and returns an `acdevice_` token scoped to the registered computer, expiring after 30 days. The native companion uses only device claim/ping/heartbeat/result routes; this credential cannot read general account/project APIs. The browser remains the sole owner of Supabase refresh-token rotation.

Idle device presence is renewed through `/v1/compute/devices/{id}/ping`. During a render, renew the assigned job lease at least once every 60 seconds. A lease expires after 300 seconds. Expired work fails and releases reserved credits rather than being automatically rerendered while a disconnected machine might still be writing output. Keep the app running while it processes a job; expiry, revocation or disconnect requires explicit reconnection/resubmission as appropriate.

The **Desktop release** workflow builds both launchers on Windows, then installs the actual archive on Windows, Apple Silicon macOS and Intel macOS. Tests run outside the source checkout to detect missing packaged modules/assets. Relevant desktop source, asset, dependency and acceptance-test changes trigger this verification on pull requests, recording the merge candidate's exact commit. Pull requests only upload artifacts. Manual runs also upload artifacts by default; only an explicit manual `publish_release=true` dispatch with a release tag publishes a GitHub prerelease after native validation.

Set repository Actions variable `VITE_SUPABASE_PUBLISHABLE_KEY` to the project's modern `sb_publishable_...` public key. The workflow's `api_origin`, `supabase_url` and `website_url` inputs carry the real public origins. The defaults identify the reserved AutoClip API and new Railway frontend; retain Bolt as an allowed API origin during transition. The workflow feeds the same values into Vite and an isolated public JSON file passed to `packaging/build_release.py --workspace-config`. It refuses missing/server keys and fixture origins. This file contains no account session or server secrets.

| Manual workflow input | Default |
|---|---|
| `api_origin` | `https://autoclip-api-production.up.railway.app` |
| `supabase_url` | `https://ensljgpzjicdasoljrsj.supabase.co` |
| `website_url` | `https://autoclip-web-production-33387855.up.railway.app` |
| `publish_release` | `false`; ordinary runs upload artifacts only |
| `release_tag` | Empty; required only for an explicitly requested prerelease |

The public key is the only required repository Actions configuration variable. Pull requests use the same real public origins when manual inputs are absent. The workflow does not need the API server key, DB password, encryption key or CPU queue token. Supplied public origins must already serve the intended release before calling the installer usable with a live account.

The installers do not include account sessions, workspaces, media, `.env` files, or server/provider secrets. CI does not sign/notarize binaries or eliminate operating-system trust dialogs.

The Mac bootstrap requires Homebrew. When the selected Homebrew Python reports `x86_64`, it installs Rust, CMake, pkgconf and OpenSSL and supplies the OpenSSL build paths before installing Python dependencies. This covers observed Intel source builds of `cryptography` and `sentencepiece`; Apple Silicon skips those additional build tools. Native CI has developer toolchains preinstalled, so that fact alone does not prove a clean computer has the prerequisites. First-install compilation can take several minutes.

## Verification before paid launch

### Isolated checks

Run backend/frontend tests and companion security tests. Keep production authentication/economics validation intact. The release workflow checks installed imports/UI assets and performs actual FFmpeg clipping, podcast, and music assembly on synthetic inputs. These checks cannot establish real speech quality, production storage access, or hardware acceleration.

### Real hosted and linked-desktop jobs

Use an authorized test customer with test-mode billing or explicitly approved pilot access. Record source/settings, compute target, job ID, artifact and ledger outcome.

1. **Clipping:** real speech, at least two clips, checked boundaries, captions toggle, audio continuity and private downloads.
2. **Podcast:** two cameras/microphones with known offsets and separate speaker turns; check sync, switching, silence removal, full export and short clips.
3. **Music arrangement:** finished song plus three source takes; check beat/source alignment, transitions, per-shot grading, original song timing and last note. No visual generation/provider call should occur.
4. Repeat locally with the paired desktop and verify zero company processing-credit charge. Repeat online and verify the accepted quote, reservation, settlement and documented releases.
5. Test other-customer object/job rejection, expired sessions, disconnect, missing worker, invalid input and unsupported hardware. Failure must not appear as completion or cause automatic paid resubmission.
6. Restart a worker during a controlled job; verify lease recovery, duplicate prevention, bounded execution, output existence and settlement at most once.

### Representative benchmarks

Use a ten-minute clipping source, one-hour multicamera podcast, and three-to-five-minute arrangement. Include varied codecs/frame rates and the maximum advertised output resolution. Measure cold model/download time separately.

Record CPU allocation/model, memory/disk, OS/image/commit, input duration/bytes/tracks/codecs, output settings/bytes, elapsed time, CPU time, peak memory/temp disk, storage/transfer, failed attempts, and actual compute charges. Include shared overhead and the lowest applicable plan's net credit yield.

Populate cost gates using measured complete costs. Test planned concurrency and near-limit jobs; a short low-resolution fixture does not size a 4K service. Enable only validated resolutions, duration/size limits and concurrency.

### Native user acceptance

Install the distributed artifact on a real Windows machine and each supported Mac architecture. Complete pairing/sign-in, render the reference edit on CPU and inspect playback. Test hardware acceleration separately on actual NVIDIA/Intel/Apple hardware. Check restart, disconnect, closed/idle app behavior, and the displayed response to an unavailable encoder.

CI does not establish Gatekeeper/SmartScreen behavior, notarization, actual GPU support, physical camera/microphone access, or long-session usability.

## Release evidence to complete

| Evidence | Required observed result |
|---|---|
| Source/workflow | Exact commit and passing required jobs |
| API | Actual origin, terminal deploy success, `/ready` |
| CPU worker | Deploy success, authenticated queue ping, render lease heartbeat, claim/completion, resource limits |
| Credentials | Secret entries verified by name, never values in this record |
| Cloud media | Inspected clip/podcast/music outputs and job IDs |
| Billing | Test purchase/webhook plus reserve/settle/failure evidence |
| Local processing | Paired job completed, zero processing credits charged |
| Native releases | Windows/ARM Mac/Intel Mac results and SHA-256 checksums |
| Hardware | Actual-device results or explicitly unverified |
| Publication | Observed deployed site version/time, no fixture endpoints |

Unfilled evidence remains a launch gate. Source preparation, artifact creation, UI publication, and completed production processing are distinct outcomes.
