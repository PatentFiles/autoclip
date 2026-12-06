# AutoClip launch pricing and RunPod unit economics
*Decision record: December 6, 2026. Catalog authority: catalog/pricing.json.*

## What customers see
- **Free $0:** 0 processing credits, 1 GB storage, 0 simultaneous paid jobs, 3 monitored public channels. Manual project editing and supported account connections; **no free GPU processing**.
- **Regular $12/mo:** 200 credits, 10 GB, 2 jobs at a time, 10 monitored channels.
- **Pro $25/mo:** 500 credits, 50 GB, 4 jobs at a time, 30 monitored channels.
- **Business $100/mo:** 2,100 credits, 200 GB, 8 jobs at a time, 100 monitored channels.
- **Enterprise Launch $499/mo:** 11,000 credits, 500 GB, 12 jobs at a time, 250 monitored channels.
- **Enterprise Agency $1,199/mo:** 28,500 credits, 1,500 GB, 24 jobs at a time, 500 monitored channels.
- **Enterprise Network $2,999/mo:** 78,000 credits, 4,000 GB, 40 jobs at a time, 1,000 monitored channels.
- **Top-ups** (active paid plans only): 100/$9, 300/$19, 800/$45, 2,000/$99, 5,000/$229.

A processing credit is **not** an OpenAI token. Clipping=1 credit per started original-source minute (not per rendered clip); podcasts=2 per source minute; text copy=1/result; AI thumbnail=10/image; generated video=20/output second, *subject to measured provider cost and availability*. For example, 200 credits can cover 200 standard input minutes or 20 thumbnails or 10 seconds generated video, *if those processing routes are enabled*. Fixed production intro/outro/music mix = additional 10 credits when selected. Customers get a job-specific quote before reservation. Failed jobs return reserved processing credits. Unused credits carry forward, but paid processing requires an active plan.

Enterprise estimator computes required credits from original source length, podcast minutes, AI copy, thumbnails and generated video seconds and chooses the lowest plan covering **both credits and selected storage**. Inquiries are stored in a private Supabase table, **not invoiced or promised a sales response** without configuring a sales notification workflow. Enterprise throughput and social platform quotas require approval.

## Current external cost references (verify before launch)
- [RunPod serverless pricing](https://www.runpod.io/pricing) — reference 24 GB class (L4/A5000/3090) **approximately $0.75 per *billed GPU-hour*** and RTX 4090 **approximately $1.34 per hour**. Billing can include cold starts/worker overhead; monitor GPU time, concurrency, job failures and time-to-completion. Choose Flex/scale-to-zero, max 1–2 workers, zero min idle; heavier Wan video can require higher GPU RAM or different hardware.
- [RunPod Pods](https://www.runpod.io/pricing) — a dedicated A5000 instance may cost **approximately $0.27/hr**, but pays while provisioned. Compare with serverless only once measured usage reaches **~263 billed serverless hours per month** ($0.27×730hr / $0.75).
- [Stripe US payments pricing](https://stripe.com/pricing) — assume **2.9% + $0.30** per successful domestic card payment.
- [Supabase pricing](https://supabase.com/pricing) — example $25/mo Pro base plus **about $0.0213 per GB-month** incremental storage; baseline included 100GB is **not** deducted in the following conservative estimates. Egress, CPU, Auth, database backups and user support are additional.
- [OpusClip pricing](https://www.opus.pro/pricing) — compare listed competitors' plan prices and real processing terms, not just opaque "credits."
- [OpenAI API pricing](https://developers.openai.com/api/docs/pricing) — token-based **model input/output** billing differs from AutoClip's *customer-facing processing* credits. Benchmark image quality, resolutions and output token usage before enabling AI thumbnails. No ChatGPT subscription is used as API credit.

## Modeling assumptions (scenario, NOT measured production throughput)

One *standard clipping source minute* takes **45 billable L4 GPU seconds** (hypothesis to validate with representative podcasts, exports and source resolutions) plus **$0.0035 per minute** for retries, egress and object transfer. All included monthly credits assumed consumed on standard clipping; full advertised storage quota provisioned. This does **not** include monthly CPU fixed fees, customer support, sales, taxes, extra application overhead, chargebacks, high-throughput AI inference or unexpected storage/network abuse.

- GPU cost per source minute: $0.75 × 45 / 3600 = **$0.009375**
- Direct estimated cost per credit: $0.009375 + $0.0035 = **$0.012875**.
- Net plan receipt after card fees: **P × (1 − .029) − .30**.
- Storage allocation: **GB × .0213**.
- Contribution after those costs: net plan receipt − allocated storage − included credits × .012875.

| Plan | Receipt after card fees and allocated storage | Standard-clipping cost if all credits spent | Contribution before fixed business overhead | % of list price |
|---|---:|---:|---:|---:|
| Regular $12 | $11.14 | $2.57 | $8.56 | 71.4% |
| Pro $25 | $22.91 | $6.44 | $16.47 | 65.9% |
| Business $100 | $92.54 | $27.04 | $65.50 | 65.5% |
| Enterprise Launch $499 | $473.58 | $141.63 | $331.95 | 66.5% |
| Enterprise Agency $1,199 | $1,131.98 | $366.94 | $765.04 | 63.8% |
| Enterprise Network $2,999 | $2,826.53 | $1,004.25 | $1,822.28 | 60.8% |

The **Enterprise Network** tier is the binding clipping risk: using its net after-fee, after-storage credit yield, maintain 60% gross margin on each company operation only if all-in variable cost **≤ ~$0.0145 per clipping credit**. At 4090 $1.34/hr with 45 GPU sec per input min, GPU alone costs **$0.01675/min**; the one-credit clipping rate is *not viable at 60% target margin* on that hardware, and must be disabled until a different worker or revised, clearly shown credit price is used. Long AI generation can also exceed 20 credits per second depending model and throughput: it stays OFF until benchmarked.

**Pricing guard:** Set \`ENFORCE_UNIT_ECONOMICS=1\`, \`TARGET_GROSS_MARGIN=.60\` and each actual all-in per-unit \`COST_USD_<CAPABILITY>\` in the backend secret manager. The API compares cost with the **minimum net retail value per credit** from every published tier/pack, including card fees and fully-allocated storage. Missing or excessive measured costs cause the company-funded capability to remain **unavailable**, rather than subsidizing user jobs. The frontend displays charged credits from the active API catalog, not a hidden token count. Never remove the gate for paid launch.

## RunPod startup configuration and illustrative monthly spend
1. Keep the web UI on Bolt, backend control plane on a small always-on HTTPS CPU instance, database/storage on Supabase. Use **one 24GB RunPod Serverless Flex endpoint** for clipping, min workers 0, max workers 1–2, explicit max runtime, jobs monitored, network and rate throttles. Prefer the lower-cost 24GB class if the actual pipeline fits.
2. Keep GPU-heavy generated video/scene endpoints separately disabled or on a capped 4090/higher-VRAM GPU. Do not run a default **always-on** high-end model until paid demand justifies it.
3. Illustrative cost for serverless L4 GPU *execution only*: **10 GPU-h/mo ~$7.50; 50 GPU-h ~$37.50; 100 GPU-h ~$75; 300 GPU-h ~$225**. Add CPU backend ($5–$20/mo target), Supabase Pro (about $25/mo), storage/egress, retry reserve, OpenAI calls, payment costs. A small, lightly used proof-of-concept might run **~$40–$85/mo plus GPU and API usage**, depending hosting and actual usage.
4. A constantly provisioned 24GB serverless worker at $0.75×730h would be **~$548/month**; don't select always-on yet. A $0.27/hr Pod used all month is **~$197**; compare operational availability, worker scaling and server maintenance before switching. Crossover for a continuously rented Pod vs serverless at those rates is around **263 billed GPU hours/month**, not a guarantee of equal throughput or capacity.
5. Production readiness: run **10–20 representative real videos** at 1080p (different codecs/lengths) and log wall time, billed GPU seconds, failed attempts, GPU memory peak, transfer/egress and outputs. Compute P50/P95 **USD per source minute**. Model all customers at maximum included allowances (plus purchased packs), not only at median usage. Raise credit rates or reduce allowances *with clear customer notice* if 60% measured gross margin is not credible.

## Stripe activation & safety
- Create Stripe test Products/Prices for **Regular $12, Pro $25, Business $100 monthly**, plus **five one-time pack prices**. Exact new keys: \`STRIPE_PRICE_REGULAR\`, \`STRIPE_PRICE_PRO\`, \`STRIPE_PRICE_BUSINESS\`, and \`STRIPE_PRICE_PACK_100\`, \`_PACK_300\`, \`_PACK_800\`, \`_PACK_2000\`, \`_PACK_5000\`. For each provide \`STRIPE_API_KEY\`, webhook signing secret and \`WEB_ORIGIN\`.
- Before checkout, the backend fetches the actual Price and rejects mismatched amount, currency or billing interval. A *verified* Stripe invoice with the expected price grants the **exact catalog amount** once, and one-time packs grant only for paid eligible sessions. Retrying the webhook does not duplicate credits.
- **Enterprise stays quote-first**; even if Price IDs exist, direct self-checkout is disabled unless \`ALLOW_ENTERPRISE_SELF_CHECKOUT=1\`. Qualified accounts can be invoiced/activated through an approved sales workflow.
- A Git commit and Supabase migration **do not create Stripe products** or deploy RunPod endpoints. The UI must not claim processing or payment readiness before those credentials are live and tested.
