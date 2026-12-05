import { useEffect, useRef, useState, type FormEvent } from 'react'

import {
  ApiError,
  api,
  formatBytes,
  formatDuration,
  type CaptionStyle,
  type Clip,
  type CropPath,
  type Job,
  type Word,
} from '../api'
import { CaptionEditor } from './CaptionEditor'
import { ClipPlayer } from './ClipPlayer'
import { ErrorNote } from './ErrorNote'
import { Modal } from './Modal'
import { MediaArtwork } from './MediaArtwork'
import { TrimBar } from './TrimBar'

const RATIOS = ['9:16', '1:1', '16:9', 'source'] as const
type EditOperation = 'title' | 'trim' | 'captions' | 'style' | 'ratio' | 'status' | 'watermark'

interface ClipEditorProps {
  clip: Clip
  job: Job
  styles: CaptionStyle[]
  onUpdate: (clip: Clip, mediaChanged?: boolean) => void
  onClose: () => void
  onExport: (clip: Clip) => Promise<void>
  exporting: boolean
  needsRender?: boolean
}

function asError(value: unknown): Error {
  return value instanceof Error ? value : new Error(String(value))
}

/** The grid remains lightweight; source playback, caption fetching and editing
 * are mounted only while the user has one clip open. All saves use the existing
 * API. Media changes tell the parent to stop treating an old export as current. */
export function ClipEditor({
  clip,
  job,
  styles,
  onUpdate,
  onClose,
  onExport,
  exporting,
  needsRender = false,
}: ClipEditorProps) {
  const [title, setTitle] = useState(clip.title)
  const [watermark, setWatermark] = useState(clip.watermark || '')
  const watermarkDirty = watermark.trim() !== (clip.watermark || '')
  const [playhead, setPlayhead] = useState(clip.start_s)
  const [seekRequest, setSeekRequest] = useState<{time:number; nonce:number} | null>(null)
  const [words, setWords] = useState<Word[]>([])
  const [cropPath, setCropPath] = useState<CropPath | null>(null)
  const [wordsDirty, setWordsDirty] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<Error | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState<EditOperation | null>(null)
  const [reload, setReload] = useState(0)
  const activeClipId = useRef(clip.id)
  const mounted = useRef(false)
  const operationId = useRef(0)
  const mutationPending = useRef(false)

  activeClipId.current = clip.id

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    operationId.current += 1
    mutationPending.current = false
    setBusy(null)
    setError(null)
  }, [clip.id])

  useEffect(() => { setWatermark(clip.watermark || '') }, [clip.id, clip.watermark])
  useEffect(() => { setTitle(clip.title) }, [clip.id, clip.title])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadError(null)
    setWords([])
    setCropPath(null)
    setWordsDirty(false)

    // These independent requests can finish in either order. The cleanup
    // guard prevents a previous clip's transcript or crop reaching this view.
    void Promise.allSettled([api.getClipWords(clip.id), api.getCropPath(clip.id)])
      .then(([wordResult, cropResult]) => {
        if (cancelled) return
        if (wordResult.status === 'fulfilled') setWords(wordResult.value)
        else setLoadError(asError(wordResult.reason))

        if (cropResult.status === 'fulfilled') setCropPath(cropResult.value)
        else if (!(cropResult.reason instanceof ApiError && cropResult.reason.status === 404)) {
          setLoadError((current) => current ?? asError(cropResult.reason))
        }
        // A missing crop path is expected for audio-only / pre-reframe jobs;
        // ClipPlayer uses the same centre-crop fallback as the renderer.
        setLoading(false)
      })

    return () => { cancelled = true }
  }, [clip.id, clip.start_s, clip.end_s, reload])

  const isCurrent = (id: string, operation: number) =>
    mounted.current && activeClipId.current === id && operationId.current === operation

  const edit = async (
    kind: EditOperation,
    mutate: () => Promise<Clip>,
    mediaChanged = false,
  ): Promise<Clip | null> => {
    // The ref closes the gap before React paints the disabled controls.
    if (mutationPending.current || exporting) return null
    mutationPending.current = true
    const id = clip.id
    const operation = ++operationId.current
    setBusy(kind)
    setError(null)
    try {
      const updated = await mutate()
      onUpdate(updated, mediaChanged)
      return updated
    } catch (cause) {
      if (isCurrent(id, operation)) setError(asError(cause))
      return null
    } finally {
      if (isCurrent(id, operation)) {
        mutationPending.current = false
        setBusy(null)
      }
    }
  }

  const saveTitle = (event: FormEvent) => {
    event.preventDefault()
    if (title.trim()) void edit('title', () => api.patchClip(clip.id, { title: title.trim() }))
  }

  const saveWords = async () => {
    const id = clip.id
    const updated = await edit('captions', () => api.patchCaptions(id, { words }), true)
    if (updated && mounted.current && activeClipId.current === id) setWordsDirty(false)
  }

  const commitTrim = (start: number, end: number) => {
    const boundedStart = Math.max(0, start)
    const sourceDuration = job.source?.duration_s
    const boundedEnd = sourceDuration ? Math.min(sourceDuration, end) : end
    if (boundedEnd <= boundedStart) {
      setError(new Error('The clip must end after its start and stay within the source video.'))
      return
    }
    void edit('trim', () => api.patchClip(clip.id, { start_s: boundedStart, end_s: boundedEnd }), true)
  }

  const exportClip = async () => {
    if (mutationPending.current || busy || exporting || wordsDirty || titleDirty || watermarkDirty) return
    setError(null)
    const id = clip.id
    try {
      await onExport(clip)
    } catch (cause) {
      if (mounted.current && activeClipId.current === id) setError(asError(cause))
    }
  }

  const activeStyle = styles.find((style) => style.key === clip.caption_style)
  const titleDirty = title.trim() !== clip.title
  const disabled = busy !== null || exporting
  const exports = [...clip.exports].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))

  return (
    <Modal title="Edit clip" subtitle={job.source?.title || 'Clip workspace'} onClose={onClose} className="ac-editor-modal">
      <div className="ac-editor-grid">
        <section className="ac-editor-player" aria-label="Clip preview and trim">
          <ClipPlayer
            key={clip.id}
            src={api.mediaUrl(job.id)}
            startS={clip.start_s}
            endS={clip.end_s}
            words={words}
            style={activeStyle}
            ratio={clip.ratio}
            cropPath={!clip.user_trimmed && clip.ratio !== 'source' && clip.ratio === (job.original_ratio ?? '9:16') ? cropPath : null}
            seekRequest={seekRequest}
            onTimeChange={setPlayhead}
          />
          <fieldset disabled={disabled || loading || wordsDirty} className="mt-6 min-w-0 border-0 p-0 disabled:opacity-60">
            <TrimBar
              words={words}
              startS={clip.start_s}
              endS={clip.end_s}
              originalStart={clip.start_s}
              originalEnd={clip.end_s}
              onCommit={commitTrim}
            />
          </fieldset>
          {busy === 'trim' && <p className="mt-2 text-sm text-ink-400" role="status">Saving trim…</p>}
          {wordsDirty && <p className="mt-2 text-sm text-ink-400">Save caption edits before changing the trim.</p>}
        </section>

        <section className="ac-editor-details min-w-0 space-y-6" aria-label="Clip editing controls">
          {error && <div role="alert"><ErrorNote error={error} onDismiss={() => setError(null)} /></div>}

          <form onSubmit={saveTitle}>
            <label htmlFor="clip-editor-title" className="block text-sm font-medium text-ink-200">Clip title</label>
            <div className="mt-2 flex items-center gap-3">
              <input id="clip-editor-title" value={title} onChange={(event) => setTitle(event.target.value)} disabled={disabled} className="field min-w-0 text-sm" />
              <button type="submit" className="btn btn-ghost shrink-0" disabled={disabled || !titleDirty || !title.trim()}>
                {busy === 'title' ? 'Saving…' : 'Save'}
              </button>
            </div>
          </form>

          <div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="text-sm font-medium text-ink-200">Why this clip</h3>
              <span className="numeric text-sm text-signal-good" title="AI selection rank; not a probability of going viral">Score {clip.score} / 100</span>
            </div>
            <p className="mt-2 text-sm leading-relaxed text-ink-400">{clip.reason || 'No selection explanation was returned for this clip.'}</p>
            {clip.hook && <blockquote className="mt-3 border-l-2 border-sodium-500 pl-3 text-sm leading-relaxed text-ink-200">“{clip.hook}”</blockquote>}
          </div>

          {loading ? (
            <p className="text-sm text-ink-400" role="status">Loading transcript and framing…</p>
          ) : loadError ? (
            <div className="space-y-3" role="alert">
              <ErrorNote error={loadError} />
              <button type="button" className="btn btn-ghost" disabled={disabled || wordsDirty} onClick={() => setReload((value) => value + 1)}>Retry loading editor</button>
            </div>
          ) : null}

          <fieldset disabled={disabled || loading} className="min-w-0 border-0 p-0 disabled:opacity-60">
            <div onKeyDown={(event) => {
              // Escape first cancels an inline word edit. A subsequent Escape
              // closes the dialog through the native cancel event.
              if (event.key === 'Escape' && event.target instanceof HTMLInputElement) {
                event.preventDefault()
                event.stopPropagation()
              }
            }}>
              <CaptionEditor words={words} onChange={(next) => { setWords(next); setWordsDirty(true) }} onSave={() => void saveWords()} saving={busy === 'captions'} dirty={wordsDirty} time={playhead} onSeek={time => setSeekRequest(previous => ({time, nonce:(previous?.nonce ?? 0)+1}))} />
            </div>
          </fieldset>

          <fieldset disabled={disabled} className="min-w-0 space-y-2 border-0 p-0">
            <label htmlFor="clip-watermark" className="block text-sm font-medium text-ink-200">Video watermark</label>
            <div className="flex gap-2">
              <input id="clip-watermark" className="field min-w-0 flex-1" maxLength={64} placeholder="Name or @handle" value={watermark} onChange={event => setWatermark(event.target.value)} />
              <button type="button" className="btn btn-ghost" disabled={!watermarkDirty} onClick={() => void edit('watermark', () => api.patchClip(clip.id, {watermark: watermark.trim()}), true)}>Save</button>
            </div>
            <p className="text-xs text-ink-400">The next render places this text in the top-left corner. Clear the field and save to remove it.</p>
          </fieldset>
          <MediaArtwork key={clip.id} clip={clip} disabled={disabled} />

          <fieldset disabled={disabled} className="min-w-0 space-y-5 border-0 p-0 disabled:opacity-60">
            <div>
              <label htmlFor="clip-editor-style" className="block text-sm font-medium text-ink-200">Caption style</label>
              <select id="clip-editor-style" value={clip.caption_style} onChange={(event) => { const caption_style = event.target.value; void edit('style', () => api.patchCaptions(clip.id, { caption_style }), true) }} disabled={styles.length === 0 || (!loading && !words.length)} className="field mt-2 text-sm">
                {styles.length === 0 && <option value={clip.caption_style}>Styles unavailable</option>}
                {styles.map((style) => <option key={style.key} value={style.key} className="bg-ink-850">{style.label}</option>)}
              </select>
              {!loading && words.length === 0 ? <p className="mt-2 text-sm leading-relaxed text-ink-400">No timed words for this clip. For visual footage with speech, select Add captions to clips when creating the project.</p>
                : activeStyle?.description && <p className="mt-2 text-sm leading-relaxed text-ink-400">{activeStyle.description}</p>}
            </div>

            <div>
              <p className="text-sm font-medium text-ink-200">Aspect ratio</p>
              <div className="mt-2 flex flex-wrap gap-2" role="group" aria-label="Aspect ratio">
                {RATIOS.map((ratio) => <button key={ratio} type="button" className={`btn numeric ${clip.ratio === ratio ? 'btn-primary' : 'btn-ghost'}`} aria-pressed={clip.ratio === ratio} onClick={() => { if (ratio !== clip.ratio) void edit('ratio', () => api.patchCaptions(clip.id, { ratio }), true) }}>{ratio === 'source' ? 'Original' : ratio}</button>)}
              </div>
            </div>
          </fieldset>

          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={disabled} aria-pressed={clip.status === 'kept'} className={`btn ${clip.status === 'kept' ? 'btn-primary' : 'btn-ghost'}`} onClick={() => void edit('status', () => api.patchClip(clip.id, { status: clip.status === 'kept' ? 'candidate' : 'kept' }))}>
              {clip.status === 'kept' ? 'Kept' : 'Keep clip'}
            </button>
            <button type="button" disabled={disabled} aria-pressed={clip.status === 'discarded'} className="btn btn-ghost" onClick={() => void edit('status', () => api.patchClip(clip.id, { status: clip.status === 'discarded' ? 'candidate' : 'discarded' }))}>
              {clip.status === 'discarded' ? 'Restore clip' : 'Discard clip'}
            </button>
          </div>
        </section>
      </div>

      <footer className="ac-editor-footer">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="numeric text-sm text-ink-200">{formatDuration(clip.duration_s)} · {clip.ratio}</p>
            <p className="mt-1 text-sm text-ink-400" aria-live="polite">
              {wordsDirty || titleDirty || watermarkDirty ? 'Save your edits before exporting.' : needsRender ? 'Edits saved. Export again to update the video file.' : clip.caption_style === 'none' ? 'Caption-free export.' : 'The export includes the selected framing and captions.'}
            </p>
          </div>
          <button type="button" disabled={disabled || loading || wordsDirty || titleDirty || watermarkDirty} className="btn btn-primary" onClick={() => void exportClip()}>
            {exporting ? 'Rendering…' : needsRender ? 'Export updated clip' : 'Export clip'}
          </button>
        </div>

        {exports.length > 0 && (
          <div className="mt-5 border-t border-ink-800 pt-4">
            <h3 className="text-sm font-medium text-ink-200">{needsRender ? 'Earlier exports' : 'Available exports'}</h3>
            <ul className="mt-3 space-y-2">
              {exports.map((record) => (
                <li key={record.id} className="flex items-center justify-between gap-4 text-sm">
                  <a href={record.download_url} download className="min-w-0 truncate text-sodium-500 underline underline-offset-4">Download {record.ratio} · {record.style.replaceAll('_', ' ')}</a>
                  <span className="numeric shrink-0 text-ink-400">{formatBytes(record.size_bytes)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </footer>
    </Modal>
  )
}
