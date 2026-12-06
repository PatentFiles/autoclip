# AutoClip Music Video Studio — integrated implementation and operating economics

**Engineering review:** December 6, 2026
**Repository:** PatentFiles/autoclip
**Feature:** Music Video Studio, existing `/new?mode=music` and editable `/new?mode=music&draft=<owned-project-id>` workspace.

## Product delivered in code

A single finished song drives the edit clock. The user can upload one master audio recording plus up to 12 independent performance videos/B-roll clips. An authenticated Pro-or-higher account creates an owner-scoped Music project; the real hosted API validates the uploaded private files, analyzes audio beats and video color/motion, creates an automatically sequenced edit, and saves that edit as a revisioned, non-destructive project timeline.

The three-pane editor has a source/video library (left), creative director + browser preview + editable shot timeline (center), and grade/lyrics/render inspector (right). It reorganizes into one column at phone widths. Mobile users can select real phone files; signed uploads are not faked when the processing service is unavailable.

Supported **14 editable styles:** Cinematic, Drill/Grime, West Coast, Trap/Hip-Hop, R&B/Soul, Afrobeats/Dancehall, Pop, Rock/Alternative, EDM/Festival, Lo-fi/Vintage, Documentary/Storytelling, Fashion/Editorial, Psychedelic/Experimental, Live Performance.

Supported **9 adaptive color directions:** Natural, Filmic, High Contrast/Punch, Golden Hour, Vivid Color, Soft R&B, Vintage, Cool/Blue, Noir. Each shot gets its own FFmpeg exposure, contrast, gamma, saturation and warmth based on measured frame brightness, color saturation, highlights/shadows and shot-source statistics. Additional sampled frames select a locally relevant grade for each cut. The renderer explicitly **does not** stamp an identical LUT over every input. Footage that cannot be visually measured now fails analysis rather than receiving invented statistics.

Transitions implemented as actual FFmpeg compositing: Hard Cut, Crossfade, Fade to Black, Ghost/Double Exposure, and Wipe. Mixed transitions across eight-shot render groups are tested with real encoded source videos. The renderer normalizes individual media timebases before mixing `xfade` with `concat`; that fix addresses the reproduced 1/1000000-vs-1/1000 FFmpeg timebase failure.

Performance footage containing recognizable scratch audio is aligned to the studio master via waveform cross-correlation with confidence checks. Footage with no trustworthy audio-reference match is flagged **manual review** rather than silently pretending lip sync. It does **not** synthesize or distort lip movement. Automatic beat/onset analysis returns an uncertainty signal when a reliable BPM is not found; the planner uses timing-safe fallback cuts.

Optional lyric subtitles accept **timed LRC** input; creator can add/remove/edit captions, change cue times and toggle burn-in. Untimed lyrics are not fabricated or misrepresented as verified vocal transcription. ASS subtitle rendering preserves punctuation (including commas) and sanitizes override tags.

Editable per-shot controls include source video, source in-point, hard vs soft transition and transition duration, shot timing/split/reorder, exposure, contrast, saturation, gamma, warmth and individual captions. Edits remain revisioned JSON, saved with optimistic-concurrency checks before paid rendering; the browser preview is explicitly an approximation of the finished composite.

Export choices:

| Size | Long edge | Codecs | Limits |
| --- | ---: | --- | --- |
| Full HD | 1920 | H.264, HEVC, VP9 | Measured service cost required |
| QHD | 2560 | H.264, HEVC, VP9 | Measured service cost required |
| 4K | 3840 | H.264, HEVC, VP9 | Measured service cost required |
| 6K | 6144 | HEVC | High-memory worker switch and cost benchmark required |
| 8K | 7680 | HEVC | High-memory worker switch and cost benchmark required |

Aspect choices: 16:9, 9:16, 1:1, 4:5, 21:9. MP4 uses H.264/HEVC; WebM uses VP9, with container/codec validation. **Rendering high-res input does not manufacture missing source detail**: 4K/8K exports upscale low-resolution footage but cannot recover optical resolution.

## Code and integration boundaries

- `frontend/src/cloud/CloudMusicVideoStudio.tsx`, `frontend/src/cloud/music-video-studio.css`: integrated studio and responsive editor; existing project detail and profile navigation retained.
- `cloud/music_video.py`: original source audio features, beat detection, cross-correlation, OpenCV per-frame luminance/chroma measurements, adaptive per-shot grades, LRC parsing, edit validation, FFmpeg transitions/burn-in and bounded render groups, output checks.
- `cloud/music_video_api.py`: authenticated owner-based analysis outside SQL locks, revisioned timeline, owner-verified signed file references, exact quotes and reserved render job with idempotency.
- `cloud/worker/handler.py`, `cloud/providers.py`, `cloud/store.py`, `cloud/studio.py`: signed-media worker packet, approved source-owner paths, safe worker receipt, charge/credit settlement and project export.
- `catalog/pricing.json`: authoritative retail credit rates, unchanged subscription monthly allowances, including Pro $25/500 credits, plus new 30-credit-per-minute 1080p base music render charge.
- `cloud/pricing.py`: conservative credit revenue floor accounting for payment fees, a full storage allowance, one full uncached download of storage quota and 10% post-card-fee infrastructure reserve before GPU spend. `cloud/music_video_api.py` uses this floor to **fail closed** until measured GPU cost satisfies a target margin.
- `cloud/requirements.txt`: pinned NumPy, SciPy and headless OpenCV so the isolated API Docker image has every actual music-analysis runtime dependency.
- `cloud/worker/Dockerfile{,.gpu}`: include original music rendering worker code.
- `scripts/music_video_margin.py`: repeatable all-plans maximum-utilization report with scenario assumptions stated.
- `cloud/tests/test_music_video*.py`, `cloud/worker/test_music_video_worker.py`, `packaging/qa/music_video_studio_qa.py`: actual FFmpeg exports, color/beat/audio analysis, SQL ownership/credit idempotency, browser file pickers/timeline/quotes, fail-closed offline UI and accessibility.

**Source-research patterns adapted, not blindly copied together:** beat-sensitive shot choice, multi-take soundtrack correlation, semantic/visual shot scoring, timeline graph persistence, adaptive video color analysis, FFmpeg compositing, subtitle cue alignment. We retained AutoClip's existing backend and RLS; no separate incompatible external editor is secretly embedded or run with customer credentials.

**Refero UI references studied:** Screen Studio (dark, restrained professional controls), Supercut (low-noise cinematic panels), Jitter, Vimeo, Clipchamp and Butter (preview+media library+inspector+timeline). The interface retains AutoClip's existing charcoal/orange brand rather than cloning another company's assets.

## Credit quote for a 3-minute drill song

Assumes enabled *optional* adaptive shot grade and timed lyric captions:

| Output | Base encoding | Shot grade | Lyric cues | Dense edits | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1080p | 90 | 9 | 9 | 12 | **120 credits** |
| 1440p | 135 | 9 | 9 | 12 | **165 credits** |
| 4K | 270 | 9 | 9 | 12 | **300 credits** |
| 6K | 450 | 9 | 9 | 12 | **480 credits** |
| 8K | 720 | 9 | 9 | 12 | **750 credits** |

A $25 Pro subscriber currently receives 500 processing credits. In this illustrative scenario they could afford four 3-minute 1080p edits (480 credits) or one 3-minute 4K edit (300 credits) **only after the worker for that resolution has passed cost validation**. Extra credits require a separate purchase. No subscription grants unlimited GPU minutes.

## Monthly full-credit, full-storage stress scenario

These are **not observed profits**. Assumptions: 100% monthly credits used, 100% advertised storage occupied the full month, one uncached download per GiB stored/month, Stripe 2.9% plus $0.30, Supabase $0.0213/GiB-month storage allocation, $0.09/GiB egress allocation even though the Supabase organization receives included quotas, 10% post-card-fee revenue reserve for non-GPU infrastructure. GPU cap also uses the *most restrictive* net-credit yield across plans to protect high-volume subscribers. Other actual API/GPU charges, revenue taxes, support, backup and credit rollover liabilities are additional and unmeasured.

| Plan | Price | Credits | Fees | Storage | Egress | Infra | Maximum GPU budget | Modeled remaining contribution* |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Regular | $12 | 200 | $0.65 | $0.21 | $0.90 | $1.14 | $2.23 | **$6.87** |
| Pro | $25 | 500 | $1.03 | $1.07 | $4.50 | $2.40 | $5.58 | **$10.43** |
| Business | $100 | 2,100 | $3.20 | $4.26 | $18.00 | $9.68 | $23.43 | **$41.43** |
| Enterprise Launch | $499 | 11,000 | $14.77 | $10.65 | $45.00 | $48.42 | $122.71 | **$257.44** |
| Enterprise Agency | $1,199 | 28,500 | $35.07 | $31.95 | $135.00 | $116.39 | $317.94 | **$562.65** |
| Enterprise Network | $2,999 | 78,000 | $87.27 | $85.20 | $360.00 | $291.17 | $870.14 | **$1,305.21** |

*Remaining contribution is an illustrative ceiling after the specified reserve assumptions, not accounting profit or guaranteed gross margin. It excludes chargebacks, provider variable API/compute expenses beyond the capped modeled GPU allowance, taxes, staff, fixed compute, unexpected egress spikes, unpaid credit liability and backups. The GPU cap is an operator rule; actual paid jobs stay unavailable until cost is measured and within the limit.

Supabase references: https://supabase.com/docs/guides/storage/pricing and https://supabase.com/docs/guides/platform/manage-your-usage/egress. RunPod GPU reference (hourly, not per-render benchmarks): https://www.runpod.io/articles/guides/ai-server-cost.

## Competitor retail prices checked during implementation

| Product | Publicly listed monthly retail price | AutoClip comparison |
| --- | ---: | --- |
| OpusClip Starter | $15/mo | Lower than AutoClip Pro, but different credits and clipping workflow |
| OpusClip Pro | $29/mo | AutoClip Pro $25 is $4 less per month, but equivalent automatic song-video editing is not established |
| CapCut Pro | $19.99/mo | **Lower** than AutoClip Pro; do not advertise AutoClip as cheaper than every competing editor |
| Descript Creator | $35/mo billed monthly ($24 annual equivalent) | AutoClip Pro is cheaper month-to-month; different media credits and features |

Sources: https://www.opus.pro/pricing, https://www.capcut.com/pricing, https://www.descript.com/pricing. Public list prices are time-sensitive and exclude discounts/taxes. **Provider GPU cost and feature-normalized video-output price cannot be honestly compared until a deployed music-worker is benchmarked.**

## Real-world deployment gates and limitations

- **Not yet live:** AutoClip's temporary Bolt site has not been republished and the authorized connected Railway account had no AutoClip API service. Actual Stripe checkout, RunPod music rendering, storage tickets, and user uploads must be proven in staging.
- **RunPod music endpoint:** `RUNPOD_MUSIC_ENDPOINT` plus secret `RUNPOD_API_KEY`; benchmark each resolution and set `COST_USD_MUSIC_1080P`, `COST_USD_MUSIC_1440P`, `COST_USD_MUSIC_4K`, `COST_USD_MUSIC_6K`, `COST_USD_MUSIC_8K`. Expense units are **actual all-in dollars per finished output minute**, including transfer, container start, retry overhead and compute. Unset = unavailable. `ENABLE_ULTRA_HIGH_RES_MUSIC=1` is required only after a real 6K/8K high-memory worker test.
- **No promised perfect lipsync:** audio-based performance match requires usable on-camera audio reference. Silent camera takes need manual alignment; no synthetic mouth-movement modification shipped in this implementation.
- **No fake automatic lyric transcription:** timed LRC input and manually editable lyric cues are supported; a verified sung-lyric ASR model and manual review flow can be added later.
- **Quality:** adaptive color corrects measured exposure/saturation safely; it is not HDR reconstruction or generative recoloring of monochrome footage. Browser preview approximates final transitions and grading; worker output is authoritative.
- **Limits:** 1 master track plus 12 videos, song max 360 seconds, max 160 cuts/lyrics; each single upload currently up to 1GiB per asset. Actual processing cost and storage quotas still need staging capacity tests.
- **Product pricing:** current plans and credits remain the user's configured catalog. We have not reduced plan prices without direct price/COST measurements. "Cheaper than competition" needs feature-normalized competitor pricing and actual GPU benchmarking; do not advertise quantified savings before validation.
- **Security:** owner-validated private storage paths, RLS, idempotent job reservation, revision-check edit saving, fail-closed cost gates and no customer secret exposure in browser.

## Verification commands

```powershell
cd C:\Users\Brit\Desktop\autoclip
.\.venv\Scripts\python.exe -m pytest cloud/tests/test_music_video.py cloud/tests/test_music_video_api.py cloud/tests/test_music_video_quality_economics.py cloud/worker/test_music_video_worker.py -q
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q
npm run build
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m pip_audit --strict -r cloud/requirements.txt
.\.venv\Scripts\python.exe scripts/music_video_margin.py --markdown music-profit.md --json music-profit.json
```

Browser: build with synthetic PUBLIC `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`, `VITE_CLOUD_API_URL` and run `python packaging/qa/music_video_studio_qa.py --browser chromium --width 390`. Only external transport is simulated in browser tests; backend/FFmpeg/PostgreSQL tests are separate and real.

**Release assessment:** Implementation is verified locally within tested scope, but commercial production readiness **still requires a real deployed, paid-provider staging end-to-end render at each advertised format/resolution and actual provider invoices**.
