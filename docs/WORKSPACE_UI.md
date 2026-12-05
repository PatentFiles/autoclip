# Screenshot-led clipping workspace

## Visual target

This frontend matches the user-supplied AutoClip workspace screenshot: near-black
canvas, narrow icon navigation, a compact breadcrumb/search header, and a responsive
clip grid. At 2048 CSS pixels the grid has five columns. Portrait previews stay
small and centered inside wide cards. Purple labels indicate sample clips, mint
score pills carry the overall rank, and lime identifies selections and actions.

The screenshot is the primary design reference. A secondary Refero reference,
“Kyoso — after-dark editing room,” informed only restrained dark-surface contrast;
its marketing typography and layout were not adopted.

| Decision | Source | Implementation |
| --- | --- | --- |
| Black canvas and charcoal cards | User screenshot | #090909 / #121212 |
| Five columns on a wide screen | User screenshot | Responsive grid; five at 1800px+ |
| Small portrait inside a wide card | User screenshot | 129px × 229px preview at wide viewport |
| Narrow rail, compact search header | User screenshot | 51px rail and 42px header at 1800px+ |
| Purple sample badges, mint score, lime actions | User screenshot | Separate semantic color roles |
| Editor opens over the gallery | Existing app actions + user layout | Native dialog retaining real edit APIs |
| No promotional uplift claim | Evidence limits and clipping-only scope | Useful editing card replaces the unverified 50% claim |

## Running in Bolt or locally

The repository root now exposes an npm workspace, so tools that look for a root
package.json can install and start the frontend directly:

```sh
npm install
npm run dev
```

Use `npm run dev:host` if Bolt or a hosted development container needs a listener
on all interfaces. The default development command binds to localhost because
the local engine's `/api` endpoints are not authenticated.

Open `/demo` for the explicit, playable sample workspace. No model keys are required
for that route. It uses openly licensed real footage, with illustrative titles and
scores; see `frontend/public/demo/CREDITS.txt` for attribution and modifications.

For live projects, start the existing Python engine on port 8000. Vite proxies `/api`
to it. Model credentials remain on the backend. The browser never runs Whisper,
FFmpeg, or the Python queue. Do not expose the unauthenticated local Python engine
to public users; hosted customer authentication is a separate integration.

```sh
npm run typecheck
npm run build
```

The normal build still writes the frontend to `backend/autoclip/static`, preserving
the existing Python package workflow.

For a frontend-only review deployment:

```sh
npm run build:preview
```

This writes `frontend/dist`. The Vite `preview` mode deliberately selects the sample
workspace and shows explanatory states instead of calling nonexistent live services.
Serve it with an SPA fallback to index.html. Preview mode is separate from production
mode; an API failure in live mode never falls back to fabricated sample results.

## Implemented behavior

- Search by clip title, hook, and selection explanation; Ctrl/Command K focuses it.
- Score and duration sorting; live kept/ready filters.
- Real rendered-export playback and download; one card plays at a time.
- Click a score to read the selection rationale.
- Native accessible editor dialog with real title, trim, word-caption, preset,
  ratio, keep/discard, export, and download actions.
- Loading, empty, and API error states; clip-switch request cancellation guards.
- Export button locks, latest matching export selection, and pending-render labels.
- Responsive gallery and keyboard focus behavior.

Sample editor controls change only preview presentation and the sample title.
Downloading a sample always downloads the unchanged licensed source sample; no
sample export or actual account publication is claimed.

## Deliberate integration boundaries

The backend exposes one overall score, reason, and hook. It does not expose
independent Hook/Flow/Value/Trend grades. Live badges therefore show an em dash;
only the explicitly labeled demonstration has illustrative grades.

Channel watching, social connections, scheduling, Google Drive, analytics, credits,
and paid billing are not implemented by this UI change. Their navigation controls
show accurate integration status rather than fake connected accounts or successful
posts. No AI voice-over or generative B-roll has been added.

Pending export edits are tracked in this browser's local storage, and cleared only
after a successful export and refreshed record. This improves the local single-user
workflow. The hosted version still needs server-side asset revisions so edits on
another device can also invalidate old outputs.

## Validation

The frontend is checked with TypeScript and a production build. Browser QA covers
the sample gallery, search, playback, score and editor dialogs, sample title edits,
download, and responsive layout at 2048px and 390px without horizontal overflow.
Full live transcription/rendering and external
social publishing require the corresponding engine/model/account configuration.
