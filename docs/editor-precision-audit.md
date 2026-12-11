# CPU editing precision acceptance guide

## Contract

The production editing scope is existing recordings, not video generation. The master
song owns the timeline; picture cuts and overlays cannot change its decoded samples.
Every accepted master-quality export must pass the audio fingerprint, sample-rate,
channel-count and video frame-count checks. MP4 uses compatible stream copy or ALAC
lossless audio; WebM is an explicitly lossy delivery format. Unsupported float/32-bit
masters are rejected rather than silently reduced in precision. Keep original sources.

## Import and arrangement

- Number shot groups in story order: 1.mp4, 2.mp4, 5.mp4, 5-1.mp4, 5-2.mp4.
- A suffix is an alternate take of the same group. Numeric ordering is not lexical.
- Numbered mode allocates sections by usable footage duration and nearby measured
  musical accents. It cannot infer exact story durations from names alone. Free
  montage is intended for full-song takes or unordered footage.
- Record the same master playing on set and keep the camera scratch audio. A
  different speed, silent camera, repeated chorus or ambiguous match may require a
  manual offset. B-roll does not require lip sync. Do not report uncertain sync as
  matched.
- Current limits: 12 takes, six-minute song, 1 GiB per video, 250 MB ZIP. Larger
  projects need resumable ingestion and bounded server-side archive extraction.

## Technology assessment

Use the existing shared FFmpeg/FFprobe engine and OpenTimelineIO interchange rather
than replacing reliable timing and export code with a browser-only editor. Final Cut
Pro's magnetic primary storyline and connected title/audio tracks inform interaction
design; this is not a claim of feature parity. Current dependencies include
faster-whisper/CTranslate2, SciPy, PySceneDetect, and optional WhisperX. The CPU
implementation uses multiband spectral novelty, locally normalized FFT matching
with independent windows, speech-boundary refinement, measured silence, adaptive
scene detection and earlier podcast drift checks.

Upstream documentation:
- https://github.com/SYSTRAN/faster-whisper
- https://github.com/m-bain/whisperX
- https://www.scenedetect.com/docs/latest/
- https://opentimelineio.readthedocs.io/
- https://ffmpeg.org/ffmpeg.html
- https://support.apple.com/guide/final-cut-pro/welcome/mac

Do not assume a newer release or different GitHub editor is more accurate without
running the same ground-truth media. Benchmark forced phoneme alignment, independent
downbeat/bar/chorus tracking, and active-speaker reframing on real material before
adding mandatory models or dependencies. These are not implemented as new required
services by this change.

## Test and launch gates

1. Numeric order, alternate-take grouping, insufficient coverage rejection.
2. Known audio offsets including the second half of long songs; ambiguous repeated
   audio must not claim confident sync. Target <= one output frame on confident
   matches; manual review for unknown or drifting recordings.
3. Real media renders, multiple fractional cuts, exact video frame count and
   decoded PCM fingerprint equality, sample rate/channels, visible title pixels.
4. Complete spoken words at both clip edges. No duration cap may chop a selected
   word. Sentence coherence, overlapping speech, accents and recognition accuracy
   require human-rated examples.
5. Long multicamera podcast with known offset and drift at start/middle/end;
   no missing frames or cumulative lip-sync error.
6. Verify 9:16 clips, separate music vs dialogue ranking, exact source export
   ownership, linked project persistence, downloads and provider-specific publishing.
7. Run the real browser controls, including numbered import guide, undo/redo,
   edge trimming, frame stepping, title controls and saved revisions.
8. Benchmark 1080p and 4K render time, memory, storage and failure recovery on the
   actual CPU worker. Do not enable paid processing before measured unit economics.

Master preservation and frame counts are deterministic technical checks; selecting
the most compelling hook and perfectly syncing every recorded performance are not.
A technically verified export can still require a creative review. Live account,
cloud worker and social-platform credentials are separate deployment gates.
