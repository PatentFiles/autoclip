# AutoClip — Phase 4 Verified Defect Repair

**Audit/repair date:** December 6, 2026
**Repository:** PatentFiles/autoclip
**Starting commit:** `a8bac4a6448a797e56059a4291c944b5fe045a69`
**Live test frontend:** https://autoclip.bolt.host
**Database:** AutoClip Supabase `ensljgpzjicdasoljrsj`
**Rules:** Reproduce defects, repair actual backend processing, preserve customer data, test changes against isolated PostgreSQL and real FFmpeg, don't impersonate live third-party services.

## Verified repairs and regression evidence

| Defect and underlying cause | Affected system | Real repair | Regression |
| --- | --- | --- | --- |
| Up to 20 clip candidates billed but worker always forced `max_clips=1` | RunPod worker, local clipping pipeline, worker upload destinations | Honor requested max; render separate actual outputs through PipelineRunner/FFmpeg; upload each through its assigned signed storage URL; return measured count and source timings | `cloud/worker/test_multiclip_worker.py`: real FFmpeg pipeline produces and probes multiple outputs |
| RunPod completion receipt exposed only first output; extra clips not validated | `cloud/providers.py`, `cloud/receipts.py`, `cloud/dispatch.py` | Validate owner-scoped ordinal paths, actual count, finite source time, boundaries and title; check all files exist in private Supabase Storage before completing | `cloud/tests/test_multiclip.py`: successful multi-clip, forged/duplicate/bad clips, storage absence |
| Paid processing returned only a single generic export | `cloud/studio.py`, `autoclip_clips`, `autoclip_exports` | Insert each generated clip with its own owner, timing, title and export; retain all in one database settlement transaction | Disposable PostgreSQL tests persist two distinct clips/exports and verify idempotency |
| Users could be charged for 20 candidates when fewer genuine moments existed | `cloud/store.py` credit ledger | Charge only actual delivered candidate surcharge and proportional per-clip production add-ons; release remaining credits | Reserve 7 credits for 3 candidates, deliver 2, charge 6 and release 1 in regression |
| Hosted backend role could not read original sources or create clips | Supabase grants and RLS on `autoclip_sources`, `autoclip_clips` | Backend-only SELECT/INSERT and matching RLS; preserve browser ownership/isolation | Original disposable-Postgres test reproduced `InsufficientPrivilege`; pass after migration; remote role privileges verified |
| Repeat clipping submissions charged extra music production credits twice | Hosted `/highlights/render` and credit ledger | Detect previously linked idempotency request, return earlier job without mutating account/job/project | `test_idempotent_renders.py`: failed before repair, now passes |
| Retrying completed scene animation reset project back to queued | `/scene/render` | Idempotently return existing job and leave previously completed project state untouched | `test_idempotent_renders.py`: failed before repair, now passes |
| Scene Animation projects only saved a draft but had no action wired to a production worker | Scene project UI/API, RunPod Wan worker | Actual validated prompt/duration/aspect/upload; `/scene/quote` and `/scene/render` reserve credits, link real RunPod scene job; producer output measured with FFprobe | `test_scene_projects.py`: 404 before, then 202 job and no fake export; RunPod provider/worker contract tests exercise actual local video encoding |
| Reusing AI thumbnail request ID on another project returned 202 for a job attached to the first project | `cloud/thumbnails.py` | Reject reused request ID for a different project while preserving same-project idempotent retry | `test_idempotent_renders.py`: before 202 erroneously; after HTTP 409 |
| Published video title was project-level instead of saved clip title | YouTube publishing claim | Use actual persisted export metadata title, preserving project title fallback | `test_publishing_recovery.py`: before wrong title, after exact clip title |
| Publisher could remain stuck in `publishing` after worker crash | Upload queue table and automation scheduler | Set `claimed_at` on claim, detect stale `publishing` entries, transition to manual `review`, never automatically upload a potential duplicate | `test_publishing_recovery.py`: claim → crash simulation → review, no re-submission |
| UI showed no individual clip output and Publish did not carry selected export | React hosted Projects, Upload Queue | Signed private previews of individual saved clips, list/download, link `/upload?export_id=...`, pre-select exact export with saved title | TypeScript desktop & Bolt builds pass |
| YouTube clip draft defaulted to 60 source minutes without collecting duration | Create Project / highlight quote | Require user-provided estimate 1–120 minutes; persist `source_minutes`; reject simultaneous uploaded file and YouTube URL; engine verifies actual source time | Build/typecheck and existing source-limit validation tests |

## Production database changes

**Migration `service_clips_permission_repair`** (applied and verified):
- Grants `autoclip_backend` SELECT on `public.autoclip_sources` and SELECT/INSERT on `public.autoclip_clips`.
- Adds backend-only RLS policies without changing browser privileges.
- No deletes or user-data overwrites.

**Migration `publishing_claim_recovery`** (applied and verified):
- Adds nullable `claimed_at` to `public.autoclip_upload_queue` plus an index covering stale in-progress uploads.
- Preserves existing records and does not automatically republish anything.

The server-generated migration version identifiers were matched to the local filenames after application.

## Test discipline

Tests run the real clipping engine, FFmpeg encoders and ffprobe on generated test footage, and isolated PostgreSQL 17 with the source migration stack. Offline network transport used by worker tests is scoped to an in-memory storage/API test endpoint, not presented as evidence that Stripe, Supabase Storage, YouTube or RunPod actually accepted a production upload. No sample clip was inserted into the customer's live account.

At the repair checkpoint: **106 cloud and worker tests passed**; **428 desktop backend tests passed, 24 skipped**; **desktop and Bolt frontend builds passed**; npm and cloud Python dependency audits had zero known vulnerabilities. Re-run after any subsequent source edits and record final counts.

## Existing deployment and feature blockers, not falsely marked repaired

- The public `autoclip.bolt.host` static release still needs republishing from the latest GitHub `main`. GitHub push alone does not update Bolt.
- The Python hosted control plane, worker dispatcher, RunPod endpoints, YouTube OAuth, Stripe credentials and automation require actual deployment/secrets before customers can use paid processing or posting. No live third-party production end-to-end trial was performed.
- Full audio-synchronized music-video generation remains **not implemented** in the hosted API. Music project drafts are preserved, but there is no false "render completed" simulation or credit charge.
- Other hosted social publishers (Instagram, Facebook, TikTok and others) remain unsupported until authentic provider integrations are built and tested.
- Provider network operations inside database transactions and shared edge rate limiting remain platform improvements requiring larger architectural changes.
- The previously failing repository-wide Ruff lint and formatter checks were repaired in a separate, formatting-focused commit; both now pass locally. Verify GitHub Actions completes after the new commits before treating the entire CI matrix as green.
- Captions/visual polish and actual customer media quality require testing real media in a deployed staging environment.

## Recommended end-to-end smoke checks after deployment

1. Create two test accounts with distinct profiles and private source video.
2. Quote 3–5 clips, confirm credits, generate with a live RunPod worker, verify distinct Storage objects and exports.
3. Submit fewer eligible moments than requested and verify the credit release exactly matches the ledger.
4. Play each generated clip from signed URLs and follow its dedicated Publish link.
5. Upload a test clip to YouTube as **private**, attach optional thumbnail, then verify the actual video/title/cover in YouTube Studio.
6. Simulate worker interruption during upload and verify the queue enters manual `review`, without a second video upload.
7. Create an actual Wan scene project, upload video, quote, render, and verify a private encoded file and metadata.
8. Replay request IDs for clips, scenes and thumbnails across both same and different projects and verify no extra charges.
9. Check GitHub CI, Supabase security advisors, error logs, and customer-specific RLS after publication.

## Commands

```powershell
npm run build
npm audit --audit-level=moderate
.\.venv\Scripts\python.exe -m pytest cloud/tests cloud/worker -q
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/security_scan.py --history
.\.venv\Scripts\python.exe -m pip_audit --strict -r cloud/requirements.txt
```
