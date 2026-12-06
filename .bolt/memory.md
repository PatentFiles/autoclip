# Project memory

## Product intent & audience

- App has a Python-based cloud API plus GPU worker (RunPod endpoint) for media generation; frontend is a Vite SPA in `frontend/`.
- Backend is Supabase (Postgres) used for auth and data; no Supabase edge functions — service key lives in the Python cloud API/control plane.

## Brand personality & voice

- (No inferred brand/voice context yet.)

## Visual design & UX direction

- Sign-in flow includes a "Connect Supabase authentication" gate shown when Supabase isn't wired; app should connect automatically once env vars resolve.
- (Minimal other UI context inferred so far.)

## Decisions, constraints & rationale

- Architecture: Supabase (auth + Postgres with RLS) + Python cloud control plane + GPU worker (RunPod) + Vite frontend.
- Env var convention: frontend uses `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY` (newer "publishable key" naming; do not revert to `VITE_SUPABASE_ANON_KEY`).
- Vite is configured with `envDir: '..'`, so the repo-root `.env` in Bolt is the source for the public frontend `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY`. Restart Bolt preview or rebuild after changing it. Never expose a service-role or other private API key under `VITE_`.
- The hosted interface provides a clearly labeled public navigation preview while the cloud API is unconfigured. Processing, purchases and private user data do not run in this mode.
- Bolt Publish uses root `npm run build`, now creating hosted `dist/index.html` while preserving desktop static assets; `npm run build:cloud` still outputs `frontend/dist` for a separate host.
- Example/template files exist for setup docs: frontend public env example and server-side secrets list (project URL, publishable key, service key, RunPod endpoint).
- Migrations applied on live DB: accounts, credits, jobs, media storage — all with RLS enabled. Verify RLS policies before adding tables.

## Open questions & assumptions

- Assumed no secrets rotation needed; root and `frontend/` env copies must stay consistent.
- No edge functions or extra Supabase secrets deployed yet — confirm this stays correct if the architecture grows.
- RunPod endpoint and service key provisioning flow not yet exercised end-to-end by the user.