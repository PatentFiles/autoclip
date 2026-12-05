import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'

import {
  ApiError,
  api,
  formatDuration,
  type Job,
  type JobSettingsOverrides,
  type ProviderStatus,
  type Source,
} from '../api'
import { useStudio } from '../studio'
import { ChannelBrowser } from '../components/ChannelBrowser'
import { Icon } from '../components/Icon'
import { DriveVideoThumbnail, type DrivePreview } from '../components/DriveVideoThumbnail'
import { DeleteProject, ProjectThumbnail } from '../components/ProjectPreview'
import { ErrorNote } from '../components/ErrorNote'

export function Ingest({embedded=false}: {embedded?:boolean} = {}) {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const { state } = useLocation()
  const { profile } = useStudio()
  const imported = params.get('source')
  const storageLabel = imported ? 'Imported' : state?.storagePlatform === 'Dropbox' ? 'Dropbox' : 'Google Drive'
  const storageRoute = storageLabel === 'Dropbox' ? '/dropbox' : '/drive'
  const driveSourceId = imported || params.get('driveSource')
  const [driveSource, setDriveSource] = useState<Source | null>(null)
  const [driveError, setDriveError] = useState<Error | null>(null)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState<'url' | 'file' | 'drive' | null>(null)
  const [error, setError] = useState<ApiError | Error | null>(null)
  const [jobs, setJobs] = useState<Job[]>([])
  const [defaultProvider, setDefaultProvider] = useState('')
  const [defaultStyle, setDefaultStyle] = useState('bold_pop')
  const [defaultMode, setDefaultMode] = useState<'speech' | 'visual'>('speech')
  const [providers, setProviders] = useState<ProviderStatus[]>([])
  const [overrides, setOverrides] = useState<JobSettingsOverrides>(state?.projectOptions ?? {})
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(state?.optionsOpen ?? false)
  const [dragging, setDragging] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    api.listJobs(8).then(setJobs).catch(() => undefined)
    api.getSettings().then(s => { setDefaultProvider(s.active_provider); setDefaultStyle(s.export.caption_style); setDefaultMode(s.clips.highlight_mode ?? 'speech') }).catch(() => undefined)
    api.providerStatus().then(setProviders).catch(() => undefined)
  }, [])

  useEffect(() => {
    let current = true
    setDriveSource(null)
    setDriveError(null)
    if (!driveSourceId) return
    if (profile && state?.driveProfileId && state.driveProfileId !== profile.id) {
      navigate('/new', { replace: true })
      return
    }
    api.getSource(driveSourceId).then((source) => {
      if (current) setDriveSource(source)
    }).catch((err) => {
      if (current) setDriveError(err as Error)
    })
    return () => { current = false }
  }, [driveSourceId, navigate, profile?.id, state?.driveProfileId])

  const start = useCallback(
    async (kind: 'url' | 'file' | 'drive', run: () => Promise<{ id: string }>) => {
      setBusy(kind)
      setError(null)
      try {
        const options = kind === 'drive' && driveSource?.has_video && !driveSource.has_audio
          ? {...overrides, highlight_mode: 'visual' as const, caption_style: 'none'} : overrides
        await api.preflightJob(options)
        const source = await run()
        try {
          const job = await api.createJob(source.id, options)
          navigate(`/jobs/${job.id}`)
        } catch (err) {
          // The source already lives on disk. Keep its ID in the URL across
          // refresh and Settings navigation so a retry reuses the same import.
          if (kind !== 'drive') navigate('/new?source=' + encodeURIComponent(source.id), {
            replace: true, state: {projectOptions: overrides, optionsOpen: true},
          })
          throw err
        }
      } catch (err) {
        setError(err as Error)
      } finally {
        setBusy(null)
      }
    },
    [navigate, overrides, driveSource],
  )

  const submitUrl = (event: React.FormEvent) => {
    event.preventDefault()
    if (!url.trim() || busy) return
    void start('url', () => api.ingestYouTube(url.trim()))
  }

  const submitFile = (file: File) => void start('file', () => api.uploadSource(file))

  const silentSource = !!(driveSource?.has_video && !driveSource.has_audio)
  const highlightMode = silentSource ? 'visual' : overrides.highlight_mode ?? defaultMode
  const captionsEnabled = !silentSource && (overrides.caption_style ?? defaultStyle) !== 'none'
  const selectedProvider = overrides.provider || defaultProvider
  const unavailable = highlightMode === 'speech' && providers.find(p => p.name === selectedProvider && !p.available)
  const settingsLink = <Link to="/settings" state={{returnToProject:true}}>Open provider settings</Link>

  const driveState = { projectOptions: overrides, optionsOpen: advancedOpen }
  const preview: DrivePreview | undefined = profile?.id === state?.driveProfileId ? state?.drivePreview : undefined
  const selectedSource = driveSource?.id === driveSourceId ? driveSource : null

  return (
    <div className="ac-start">
      {!embedded && <header className="ac-start-header">
        <div><h1>New project<span aria-hidden="true">.</span></h1>
          <p>{driveSourceId ? 'Review your ' + storageLabel + ' video and clip settings.' : 'Choose a source video to start clipping.'}</p></div>
        <Link to="/projects" className="ac-start-link"><Icon name="folder" size={16} />My projects<Icon name="arrowRight" size={14} /></Link>
      </header>}

      <section className="ac-panel mb-5 grid gap-5 sm:grid-cols-2 sm:items-end" aria-label="Clip production settings">
        <Selector label="Find highlights by" value={highlightMode} disabled={silentSource || !!busy}
          onChange={mode => setOverrides(previous => ({ ...previous, highlight_mode: mode as 'speech' | 'visual',
            caption_style: mode === 'visual' ? 'none' : (defaultStyle || 'bold_pop') }))}
          options={[{value: 'speech', label: 'Dialogue and transcript'}, {value: 'visual', label: 'Visual action and scene changes'}]} />
        <label className="flex min-h-10 items-center gap-3 text-sm text-ink-200">
          <input type="checkbox" className="size-4 accent-sodium-500" checked={captionsEnabled} disabled={silentSource || !!busy}
            onChange={event => setOverrides(previous => ({...previous, caption_style: event.target.checked ? (defaultStyle === 'none' ? 'bold_pop' : defaultStyle) : 'none'}))} />
          Add captions to clips
        </label>
        {silentSource && <p className="text-xs text-ink-400 sm:col-span-2">This video has no audio track. AutoClip will pick moments from its frames.</p>}
      </section>

      {driveSourceId ? (
        <section className="ac-source-card ac-selected-drive" aria-label={'Selected ' + storageLabel + ' video'}>
          {preview && profile && <DriveVideoThumbnail profileId={profile.id} {...preview} />}
          <div className="ac-drive-selection">
            <h2>{selectedSource?.title || (driveError ? storageLabel + ' video unavailable' : 'Loading ' + storageLabel + ' video…')}</h2>
            {selectedSource && <p>{storageLabel}{selectedSource.duration_s > 0 ? ' · ' + formatDuration(selectedSource.duration_s) : ''}</p>}
            {driveError && <ErrorNote error={driveError} />}
            <div className="ac-drive-selection-actions">
              <button type="button" className="btn btn-primary" disabled={!selectedSource || !!busy}
                onClick={() => selectedSource && void start('drive', async () => selectedSource)}>
                <Icon name="createFilm" size={16} />{busy === 'drive' ? 'Starting project…' : 'Create project'}
              </button>
              {!busy && <Link className="btn btn-ghost" to={imported ? '/new' : storageRoute} state={driveState}>Choose another video</Link>}
            </div>
          </div>
        </section>
      ) : <div className="ac-source-grid">
        <section className={'ac-source-card ac-file-card' + (dragging ? ' is-dragging' : '')}
          onDragOver={e => { e.preventDefault(); if (!busy) setDragging(true) }}
          onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false) }}
          onDrop={e => {
            e.preventDefault()
            setDragging(false)
            const file = e.dataTransfer.files[0]
            if (file && !busy) submitFile(file)
          }}>
          <div className="ac-file-visual" aria-hidden="true">
            <span className="ac-file-corner" /><span className="ac-file-corner" />
            <span className="ac-file-corner" /><span className="ac-file-corner" />
            <Icon name="clapper" size={62} />
          </div>
          <div className="ac-source-body"><h2>Upload a file</h2>
            <p>Drag video or audio here, or choose a file from your computer.</p>
            <button type="button" disabled={!!busy} className="btn btn-primary" onClick={() => fileInput.current?.click()}>
              <Icon name="upload" size={16} />{busy === 'file' ? 'Uploading…' : 'Choose file'}
            </button>
            <input ref={fileInput} type="file" className="hidden" accept="video/*,audio/*" aria-label="Source media file"
              onChange={e => { const f = e.target.files?.[0]; if (f && !busy) submitFile(f); e.target.value = '' }} />
          </div>
        </section>

        <section className="ac-source-card ac-url-card">
          <form onSubmit={submitUrl}>
            <div className="ac-method-icon"><Icon name="youtube" size={22} /></div>
            <h2>Import from YouTube</h2>
            <label htmlFor="url">Video link</label>
            <div className="ac-link-entry"><Icon name="link" size={16} />
              <input id="url" type="url" className="ac-link-input" placeholder="https://youtube.com/watch?v=…" value={url} onChange={e => setUrl(e.target.value)}
                autoComplete="off" spellCheck={false} disabled={busy !== null} />
            </div>
            <button type="submit" className="btn btn-ghost" disabled={!!busy || !url.trim()}>{busy === 'url' ? 'Importing…' : 'Import video'}<Icon name="arrowRight" size={15} /></button>
          </form>
          <ChannelBrowser disabled={!!busy} onSource={run => start('url', run)} />
        </section>
        <Link className="ac-source-card ac-drive-link" to="/drive" state={driveState}
          aria-disabled={!!busy} onClick={event => { if (busy) event.preventDefault() }}>
          <Icon name="drive" size={25} />
          <span>Google Drive<small>Browse videos from your connected account</small></span>
          <Icon name="chevron" size={18} />
        </Link>
        <Link className="ac-source-card ac-drive-link" to="/dropbox" state={driveState}
          aria-disabled={!!busy} onClick={event => { if (busy) event.preventDefault() }}>
          <Icon name="folder" size={25} /><span>Dropbox<small>Browse videos from your connected account</small></span><Icon name="chevron" size={18} />
        </Link>
      </div>}
      <div className="ac-import-options">
        <AdvancedOptions open={advancedOpen} onToggle={() => setAdvancedOpen(v => !v)}
          overrides={overrides} onChange={setOverrides} providers={providers} visual={highlightMode === 'visual'} captionsEnabled={captionsEnabled} />
      </div>
      {error && <div className="mt-5"><ErrorNote error={error} onDismiss={() => setError(null)} /></div>}
      {unavailable && <p className="ac-provider-warning">
        {selectedProvider} is unavailable. {unavailable.detail}. {settingsLink}
      </p>}
      {error instanceof ApiError && error.status === 409 && highlightMode === 'speech' && !unavailable && <p className="ac-provider-warning">{settingsLink}</p>}
      <RecentJobs jobs={jobs} onDeleted={id => setJobs(items => items.filter(item => item.id !== id))} />
    </div>
  )
}

function AdvancedOptions({
  open,
  onToggle,
  overrides,
  onChange,
  providers,
  visual,
  captionsEnabled,
}: {
  visual: boolean
  captionsEnabled: boolean
  open: boolean
  onToggle: () => void
  overrides: JobSettingsOverrides
  onChange: (next: JobSettingsOverrides) => void
  providers: ProviderStatus[]
}) {
  const set = <K extends keyof JobSettingsOverrides>(key: K, value: JobSettingsOverrides[K]) =>
    onChange({ ...overrides, [key]: value })

  return (
    <div className="ac-advanced">
      <button type="button" aria-expanded={open} onClick={onToggle} className="btn btn-quiet">
        <span
          className="inline-block transition-transform duration-300"
          style={{ transform: open ? 'rotate(90deg)' : 'none' }}
          aria-hidden
        >
          ›
        </span>
        Clip settings
      </button>

      {/* grid-template-rows rather than height, so the reveal animates without
          touching layout properties. */}
      <div
        hidden={!open}
        className={open ? "grid" : "hidden"}
        style={{ gridTemplateRows: open ? '1fr' : '0fr' }}
      >
        <div className="overflow-hidden">
          <div className="grid gap-x-8 gap-y-5 pt-5 sm:grid-cols-2">
            {!visual && <Selector
              label="Provider"
              value={overrides.provider ?? ''}
              onChange={(v) => set('provider', v || undefined)}
              options={[
                { value: '', label: 'Use default' },
                ...providers.map((p) => ({
                  value: p.name,
                  label: p.available ? p.name : `${p.name} — unavailable`,
                  disabled: !p.available,
                })),
              ]}
            />}
            {(!visual || captionsEnabled) && <Selector
              label="Whisper model"
              value={overrides.whisper_model ?? ''}
              onChange={(v) => set('whisper_model', v || undefined)}
              options={[
                { value: '', label: 'Use default' },
                { value: 'tiny', label: 'tiny — fastest, roughest' },
                { value: 'base', label: 'base' },
                { value: 'small', label: 'small — balanced' },
                { value: 'medium', label: 'medium' },
                { value: 'large-v3', label: 'large-v3 — slowest, best' },
              ]}
            />}
            <NumberField
              label="Max clips"
              value={overrides.max_clips}
              placeholder="10"
              min={1}
              max={50}
              onChange={(v) => set('max_clips', v)}
            />
            <div className="grid grid-cols-2 gap-4">
              <NumberField
                label="Min length (s)"
                value={overrides.min_duration_s}
                placeholder="20"
                min={5}
                max={300}
                onChange={(v) => set('min_duration_s', v)}
              />
              <NumberField
                label="Max length (s)"
                value={overrides.max_duration_s}
                placeholder="90"
                min={5}
                max={300}
                onChange={(v) => set('max_duration_s', v)}
              />
            </div>
            {(!visual || captionsEnabled) && <label className="flex items-center gap-3 text-sm text-ink-200 sm:col-span-2">
              <input
                type="checkbox"
                checked={overrides.diarization ?? false}
                onChange={(e) => set('diarization', e.target.checked || undefined)}
                className="size-4 accent-sodium-500"
              />
              Multiple speakers — label who is talking, and cut to them
            </label>}
          </div>
        </div>
      </div>
    </div>
  )
}

function Selector({
  label,
  value,
  onChange,
  options,
  disabled,
}: {
  disabled?: boolean
  label: string
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string; disabled?: boolean }[]
}) {
  return (
    <label className="block">
      <span className="eyebrow">{label}</span>
      <select
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        className="field mt-1 cursor-pointer text-sm"
      >
        {options.map((option) => (
          <option
            key={option.value}
            value={option.value}
            disabled={option.disabled}
            className="bg-ink-850"
          >
            {option.label}
          </option>
        ))}
      </select>
    </label>
  )
}

function NumberField({
  label,
  value,
  placeholder,
  min,
  max,
  onChange,
}: {
  label: string
  value: number | undefined
  placeholder: string
  min: number
  max: number
  onChange: (value: number | undefined) => void
}) {
  return (
    <label className="block">
      <span className="eyebrow">{label}</span>
      <input
        type="number"
        className="field numeric mt-1 text-sm"
        placeholder={placeholder}
        value={value ?? ''}
        min={min}
        max={max}
        onChange={(e) => onChange(e.target.value ? Number(e.target.value) : undefined)}
      />
    </label>
  )
}

function RecentJobs({ jobs, onDeleted }: { jobs: Job[]; onDeleted: (id: string) => void }) {
  const [error, setError] = useState<Error | null>(null)
  if (jobs.length === 0) return null

  return (
    <section className="ac-recent" style={{ animationDelay: '240ms' }}>
      <div className="flex items-baseline justify-between border-b border-ink-800 pb-3">
        <h2>Recent projects</h2>
        <Link to="/projects" className="ac-start-link">View all <Icon name="arrowRight" size={14} /></Link>
      </div>

      {error && <ErrorNote error={error} onDismiss={() => setError(null)} />}
      <ul>
        {jobs.map((job) => (
          <li key={job.id} className="ac-recent-project">
            <Link to={job.status === 'done' ? `/jobs/${job.id}/clips` : `/jobs/${job.id}`}>
              <ProjectThumbnail job={job}/>
              <span className="ac-recent-details">
                <strong>{job.source?.title || 'Untitled'}</strong>
                <small>{job.source && formatDuration(job.source.duration_s)} · {job.highlight_mode === 'visual' ? 'Visual highlights' : job.provider}</small>
              </span>
              <StatusTag job={job}/>
            </Link>
            <DeleteProject job={job} onDeleted={onDeleted} onError={setError}/>
          </li>
        ))}
      </ul>
    </section>
  )
}

function StatusTag({ job }: { job: Job }) {
  const tone: Record<string, string> = {
    done: 'text-signal-good',
    failed: 'text-signal-bad',
    running: 'text-sodium-500',
    queued: 'text-ink-400',
    cancelled: 'text-ink-500',
  }
  const label =
    job.status === 'running' ? `${Math.round(job.progress * 100)}%` : job.status

  return (
    <span className={`numeric justify-self-end text-xs ${tone[job.status] ?? 'text-ink-400'}`}>
      {label}
    </span>
  )
}
