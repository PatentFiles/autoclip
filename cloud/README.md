# AutoClip hosted service

The desktop application runs independently. Host the Bolt/Vite frontend, this Python HTTP service, one dispatcher, Supabase, and on-demand render endpoints as separate processes. The hosted account belongs to one signed-in Supabase user. Artist profiles in a desktop workspace stay local.

## Deployment

1. Import the GitHub repository into Bolt. Use the hosted frontend entry point supplied with the project. Configure the public Supabase URL, project publishable key, and the HTTPS address of the AutoClip cloud API in the frontend. The public names are `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` and `VITE_CLOUD_API_URL`. Do not put private keys, a database connection string, or service credentials in Bolt client code.
2. Create a Supabase project, enable email authentication for the implemented magic-link sign-in, add the deployed site origin and permitted auth callback URLs in the Auth console, and configure transactional mail. Using Supabase CLI 3.x from the repository root, run `supabase link --project-ref YOUR_REF`, review `supabase db push --remote --dry-run`, then apply with `supabase db push --remote`. The migration creates tenant-isolated account and job records, encrypted-key storage, and a private bucket called `autoclip-media`. The bucket limit is 1 GiB per object. Your Supabase plan’s global file limit also applies. For larger production workloads use resumable uploads and a deliberate retention policy.
3. Provision a database **login** with membership in the migration’s restricted group. As database administrator use `create role autoclip_app login in role autoclip_backend;` and set its password with `\password autoclip_app` inside psql. In the platform secret manager set `DATABASE_URL` to that login’s direct or session-pooler DSN with TLS (`sslmode=require`). Keep the default Supabase service or backend role out of the browser.
4. Copy `cloud/.env.example` into the service host’s secret settings. Use an HTTPS origin in `WEB_ORIGIN` and the same scheme and domain in your Auth allowlist. Supply the Supabase server/secret key only to the API. CPU media workers use `cloud/.env.cpu.example`: the HTTPS API origin, public Supabase URL and a dedicated `AUTOCLIP_CPU_WORKER_TOKEN`. They must never receive database, KEK or Supabase server credentials. Generate a 32-byte encryption secret once with `python -c "import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`. Put it in `CREDENTIAL_KEK` and back it up in your secret manager. Replacing it requires decrypting and re-encrypting existing rows with the old and new keys.
5. Build from the repository root with `docker build -f cloud/Dockerfile -t autoclip-cloud .`. Deploy one process using the default `uvicorn cloud.app:app --host 0.0.0.0 --port 8080` entry point behind HTTPS. Deploy another process from the same image with command `python -m cloud.dispatch`; it owns provider submissions and polling. Confirm `GET /health` externally. Enable gateway body/rate limits, timeouts, backups, and monitoring, and keep access logs free of authorization headers, signed storage URLs and webhook bodies.
6. In Stripe test mode create two monthly recurring Prices (Regular and Pro) and a one-time top-up Price. Configure the Price IDs, positive `GRANT_*` credit amounts, API key, and webhook signing secret. Register the HTTPS endpoint `/v1/billing/webhook` with version `2025-06-30.basil`, subscribing to `invoice.paid`, `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `charge.refunded`, `charge.dispute.funds_withdrawn`, and `charge.dispute.funds_reinstated`. Enable the Customer Portal for payment methods, cancellation at period end, and plan changes **effective at the next renewal**. The ledger grants a full cycle on the paid initial or renewal invoice. Mid-cycle prorations do not issue another full allowance. Top-ups require a paid session for the allowlisted one-time price. Duplicate webhooks do not issue duplicate grants. Partial refunds reverse a proportional number of credits. A full reversal removes the associated paid term. Previously consumed credits create a recoverable balance, and reinstated dispute funds restore eligible credits. Multi-payment or out-of-band invoice patterns require operator reconciliation. Unused credits carry forward, and an active paid tier is required to create jobs.
7. Enter model IDs you have enabled for OpenAI text/image, Anthropic, and Gemini. Paid users can store a personal provider API key. Company-funded features also need a server-held company provider key and a positive per-capability credit rate. Regular supports personal keys even if that vendor has no company key. Use an image-generation/edit-capable GPT Image model for both thumbnail routes. Higgsfield uses `key-id:key-secret` when that is the credential format in your API dashboard. Configure approved provider delivery host suffixes in `HIGGSFIELD_MEDIA_HOSTS` if your account's result URLs use a different CDN.
8. Deploy the RunPod worker in `cloud/worker/` and configure the resulting private endpoint IDs. Use scale-to-zero for flex workers, bounded maximum workers, provider spend alerts, and a bounded execution timeout. Leave a capability’s endpoint, key or company rate unset to disable that funding route. The dispatcher gives the worker time-limited input/output object tickets. A user cannot set the endpoint, the destination object, or the usable GPU time. Test a private upload, a protected podcast export, a declined charge, a paid renewal and a low-cost generated shot in a staging tenant before enabling live mode.

## Browser API

All routes under `/v1` except the signed Stripe webhook need a Supabase access token in `Authorization: Bearer …`. The API verifies the token with Supabase Auth and derives the tenant from that response.

| Operation | Request and behavior |
|---|---|
| `GET /v1/account` | Returns plan, credit balance, reserved credits, provider names, per-capability readiness, and available checkout products. |
| `PUT /v1/keys/{provider}`, `DELETE` | Save `{"api_key":"…"}` or revoke a stored key. No key-read route exists. Encryption binds each credential to its tenant and provider. API-key access is separate from ChatGPT, Gemini, or Claude consumer subscriptions. |
| `POST /v1/checkout`, `POST /v1/billing/portal` | Checkout takes `product` and a UUID `request_id`. Portal opens the existing customer. Both return a Stripe-hosted `url`. |
| `POST /v1/uploads` | Send a media filename. The response contains `bucket`, `path`, and `token` for `uploadToSignedUrl`. File uploads and completed outputs are private. Only owner-scoped storage reads are permitted. |
| `POST /v1/quote`, `POST /v1/jobs` | Send a UUID `request_id`, capability, funding (`company` or `byok`), prompt and aspect. Set `seconds` to output seconds for generation or the authorized maximum source duration for clips and podcasts. Add `source_path` when required, or `youtube_video_id` for YouTube clipping. Optional `sponsor_ranges` use source seconds on the original timeline. After showing a quote, pass that value as `max_credits` when submitting. |
| `GET /v1/jobs`, `GET /v1/jobs/{id}` | List the latest 100 jobs, or poll one. Text is in `result.text`. Images/videos are in `result.path`. Generate a private download link with the signed-in client’s `storage.from("autoclip-media").createSignedUrl(path,600)`. |

### Enabled operations

| Capability IDs | Work performed |
|---|---|
| `runpod-clip`, `runpod-podcast` | Private worker receives the source, maximum source duration, and sponsor time ranges. Online clips use an 11-character YouTube video ID. Other URLs are excluded. |
| `runpod-video`, `runpod-scene` | Dedicated private generation endpoint receives `generate-video` or `animate-scene`, prompt, aspect and output seconds. Worker image and checkpoints determine GPU requirements. |
| `higgsfield-video`, `higgsfield-edit` | Generate or redraw a 3–20 second shot. Editing prepares the first requested seconds, strips source audio before provider submission, and remuxes the original audio into the saved result. Upload an already-trimmed file to select a later scene. |
| `openai-thumbnail`, `openai-thumbnail-edit` | Generate a PNG from a prompt, or use a representative frame extracted from a source video as the input to the image editor. Final PNGs fit the requested aspect. |
| `openai-copy`, `anthropic-copy`, `gemini-copy` | Bounded text generation with the configured model, including release copy from a user-supplied description. |

RunPod belongs to the application operator. BYOK routes send requests directly to the customer’s supported model provider and reserve zero company render credits. Both funding paths enforce subscription, parallel-job and storage limits. BYOK also has a configurable rolling 24-hour submission limit. Credentials can be removed after subscription expiry. A public SaaS launch also requires tested account deletion and data-retention/support procedures.

## Production presets

The private media catalog accepts an owner’s opening, closing, and music files. Only tenant UUIDs in `AUTOCLIP_CATALOG_ADMIN_IDS` can mark music as shared. A RunPod clip or podcast job can include an optional `production_preset_id`. The server freezes that preset when the job is created and signs each authorized asset for the selected worker. Later edits to a preset do not change queued renders.

## Credit economics and recovery

Set rates after measuring a representative workload. A company job quotes a fixed number of credits for the defined output, reserves them before submission, and settles them once after a usable result is saved. For clipping and podcasts the server releases unused credits using the trusted worker’s measured source length and the rate frozen on reservation. A legacy worker returning only the output path settles at the agreed maximum. Failed jobs release the reservation. A bound on source duration and provider execution time limits exposure. The initial version prices RunPod clipping and podcast jobs per started source minute, generated video per requested output second, and thumbnails and release copy per result. It does not claim to meter the exact GPU seconds on a provider invoice.

Include GPU preparation, worker execution, storage and egress, payment processing, and failed attempts when calculating a credit rate. If a credit sells for `P` dollars net, an operation costs `C` dollars all-in and the desired gross margin is `M`, charge at least `ceil(C / ((1-M) × P))` credits. For production mixes, benchmark two 60-second bookends and the extra audio pass. Include them in the base rate or set `CREDITS_RUNPOD_PRODUCTION` to a flat surcharge for completed edits using a nonempty preset. The surcharge is quoted before submission and frozen on the job. Verify the plan remains profitable when subscribers spend their entire included allowance. Provider pricing, grant sizes and retail prices can be changed separately.

An interrupted submission with no trustworthy receipt enters `review`. It retains its credit hold and cannot submit a second paid request on its own. Inspect the provider dashboard. For a verified accepted async request, run `python -m cloud.reconcile JOB_UUID --receipt PROVIDER_ID`. For a definitive rejection or customer credit release, run `python -m cloud.reconcile JOB_UUID --release`. Completed orders settle once even if a worker restarts. Handles are unique per user request ID and payload.

## Verification

Install `cloud/requirements.txt` plus pytest in a test environment with PostgreSQL 14+ command-line tools on PATH. From repository root run `python -m pytest cloud/tests -q` as a normal user. These tests create a throwaway loopback database with a random password and a constrained API role, exercise row policies with two distinct customers, and simulate external provider responses. They do not use a real SaaS project, billing account, GPU or paid API key.

Official references: [Supabase access control](https://supabase.com/docs/guides/storage/security/access-control), [RunPod endpoint requests](https://docs.runpod.io/serverless/endpoints/send-requests), [Stripe subscription webhooks](https://docs.stripe.com/billing/subscriptions/webhooks), [Higgsfield API](https://docs.higgsfield.ai), and [Bolt GitHub integration](https://support.bolt.new/integrations/git).

## Website referrals, integrations, monitoring and social upload queue

The December 6 database migrations add secure browser referral codes, read-only
credit balances, per-user activity notifications, OAuth state and encrypted
connection credentials, monitored channel uploads and a server-owned publishing
queue. They are already applied to the AutoClip Supabase project. The deployed
site must still be rebuilt with the new frontend commit.

### Required deployment settings

1. Deploy the existing FastAPI control plane as documented above, with a
   restricted \`autoclip_backend\` Postgres login, Supabase credentials,
   \`CREDENTIAL_KEK\`, \`WEB_ORIGIN\` set to your **actual published HTTPS
   origin**, and \`CLOUD_API_PUBLIC_URL\` set to the **actual public HTTPS URL
   of this API**. Set \`VITE_CLOUD_API_URL\` to the API URL in the Bolt/Vite
   frontend build environment and redeploy.
2. Configure Google Cloud OAuth Client ID and Secret. Register exactly:
   \`https://YOUR-API/v1/integrations/oauth/callback\` as an authorized redirect.
   Enable Drive and YouTube Data APIs. YouTube publishing requires the
   \`youtube.upload\` authorization scope and associated Google verification
   when applicable. Set \`GOOGLE_OAUTH_CLIENT_ID\`,
   \`GOOGLE_OAUTH_CLIENT_SECRET\` and \`YOUTUBE_DATA_API_KEY\` in backend secrets.
   The YouTube monitoring API key reads *public* channels; OAuth is used only
   for the account owner's own uploading.
3. Configure a Dropbox app with redirect URI
   \`https://YOUR-API/v1/integrations/oauth/callback\`, permissions
   \`files.metadata.read\` and (if uploading) \`files.content.read\`; add
   \`DROPBOX_APP_KEY\` and \`DROPBOX_APP_SECRET\` to backend secrets. Drive
   browsing uses least-privilege read-only scope. Tokens are never sent to
   browser code, only encrypted in private Postgres.
4. Set up a verified transactional sender and
   \`RESEND_API_KEY\`, \`RESEND_FROM_EMAIL\`, \`INVITE_HASH_PEPPER\` to
   send referral invitations automatically. Without it, the referral page
   opens a draft in the user's own email application. Email invitations are
   limited to five per request and 20 per user per rolling day.
5. Run **one** continuously supervised \`python -m cloud.automation\` service
   alongside the existing API and \`python -m cloud.dispatch\` render worker.
   It checks enabled YouTube channels on an approximately 15-minute cadence
   and advances scheduled private YouTube uploads. Run
   \`python -m cloud.automation --once\` for a single manual cycle.
   The first channel scan creates a baseline (no backlog notifications);
   subsequent new public uploads create owner-only activity events. Pausing
   a channel stops automatic checking. YouTube publishes privately by default;
   ambiguous upload results are held for **manual review**, never blindly
   retried. Schedules require finished, owner-scoped media exports.
6. Configure Stripe recurring prices, webhook signing, actual credit grants,
   measured company-funded capability rates and RunPod/OpenAI secrets using the
   existing billing runbook. The browser cannot award credits or claim a paid
   term. Verified *first-cycle paid* subscription invoices can grant referral
   rewards exactly once: \`REFERRAL_REWARD_CREDITS=30\` is an initial
   recommendation, credited **to both accounts** after a verified first
   conversion, capped at five rewarded referrals per referrer in 30 days.
   No free months are promised for unverified signups.

### Transparent customer pricing and credits

The authoritative plan, pack and processing-action catalog is in
\`catalog/pricing.json\`. The frontend imports it for display; the backend
reads the same catalog for entitlements, per-job quotes and webhook grants.
The site displays Free ($0), Regular ($12/200 credits), Pro ($25/500 credits),
Business ($100/2,100 credits), Enterprise Launch ($499/11,000),
Agency ($1,199/28,500) and Network ($2,999/78,000).
The five one-time packs are $9/100, $19/300, $45/800,
$99/2,000 and $229/5,000. Packs require active paid subscriptions.

Standard clipping costs 1 processing credit per started source minute;
podcasts 2 per source minute; AI copy 1/result; thumbnails 10/image;
and AI-generated video 20/output second. Premium GPU/model actions are not
enabled without verified model access and cost benchmarking. The enterprise
estimator calculates expected credit consumption and persists authenticated
sales inquiries without charging or changing customer permissions.
Payment buttons remain disabled until a matching verified Stripe Price ID and
secure hosted billing API are deployed. All enterprise checkout is quote-first
unless explicitly enabled by the operator after an agreed contract.

**Cost gate**: set \`ENFORCE_UNIT_ECONOMICS=1\`, \`TARGET_GROSS_MARGIN=0.60\`,
and \`NET_USD_PER_CREDIT\` equal to the *smallest* expected after-fee revenue
per included credit across your Regular and Pro plans, allowing for fixed
service/storage/transaction overhead. Benchmark the all-in direct provider cost
of each unit and set its \`COST_USD_CAPABILITY\` (for example
\`COST_USD_RUNPOD_CLIP\`). The company-funded capability remains unavailable
unless \`credits_per_unit * net_usd_per_credit * (1 - margin) >= unit_cost\`.
This guard defaults **off for backward-compatible test environments**, and
must explicitly be enabled on production. Do not estimate the rate from the
provider's theoretical lowest GPU hourly cost alone: include retries, media
transfers, storage, egress and background preparation. Personal-API-key
(BYOK) execution can be an alternative for expensive models. Set RunPod
scale-to-zero, a worker maximum and independent cost alerts.

Only YouTube uploads are implemented in this version. Instagram, TikTok,
Facebook, Threads, X, Pinterest, Snapchat and LinkedIn are clearly presented
in Social accounts but **disabled**, not falsely marked connected, until each
platform's OAuth clients, publishing APIs, scopes and approval are configured.
Likewise browsing Drive or Dropbox currently creates source/project drafts;
ingesting remote media bytes into the GPU processing worker requires a
separate import worker and validated provider file permissions.

### Checks

- \`npm run typecheck\`
- \`npm run build:bolt\`
- \`python -m pytest cloud/tests -q\`
- Check \`GET /health\`, \`GET /v1/integrations/status\` with an authenticated
  access token, \`GET /v1/account\`, and a Stripe *test-mode* invoice webhook.
- Test OAuth in an allowlisted test account before permitting external users.
  Verify a private Google/Dropbox connection, account disconnect, OAuth
  expiry and token refresh, YouTube baseline/new upload checks, and ownership
  isolation in Supabase. Do not turn on public/automatic third-party posting
  until platform/API review and real end-to-end tests have passed.
