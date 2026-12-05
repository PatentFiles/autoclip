import { useEffect, useState } from 'react'
import { request } from '../studio'
import { StudioSpinner } from './StudioSpinner'

export type GenerationKind = 'motion' | 'music'
export type Engine = {
  id: string
  name: string
  kind: GenerationKind
  ready: boolean
  requirements: string
  reason: string
  setup_steps?: string[]
  official_sources?: string[]
  setup_url?: string
  models?: string[]
  assets?: {
    role: string
    filename: string
    bytes: number
    url: string
    folder: string
  }[]
  download_bytes?: number
  sizing_note?: string
  hosted?: boolean
  price_per_second?: number
}
type Readiness = {
  hardware: {
    name: string
    vram_gb: number | null
    ram_gb?: number | null
    unified_memory?: boolean
    free_gb?: number | null
  }
  comfy_installer_url?: string
  cloud?: { saved: boolean; setup_url: string }
  engines: Engine[]
}
export function useCinemaReadiness(enabled = true) {
  const [data, setData] = useState<Readiness | null>(null)
  const [issue, setIssue] = useState('')
  const [checking, setChecking] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!enabled) return
    let live = true
    setChecking(true)
    setIssue('')
    request<Readiness>(
      '/api/cinema/readiness' + (attempt ? '?refresh=true' : ''),
    )
      .then((result) => {
        if (live) setData(result)
      })
      .catch((e) => {
        if (live) {
          setData(null)
          setIssue(e.message)
        }
      })
      .finally(() => {
        if (live) setChecking(false)
      })
    return () => {
      live = false
    }
  }, [enabled, attempt])
  return { data, issue, checking, refresh: () => setAttempt((n) => n + 1) }
}

export function CinemaEngine({
  status,
  kind,
  selected,
  choose,
  locked = false,
}: {
  status: ReturnType<typeof useCinemaReadiness>
  kind: GenerationKind
  selected: string
  choose: (id: string) => void
  locked?: boolean
}) {
  const engines = status.data?.engines.filter((e) => e.kind === kind) ?? []
  const current = engines.find((e) => e.id === selected)
  const gpu = status.data?.hardware
  return (
    <section
      className="ac-panel ac-form cinema-engine"
      aria-label="Generation hardware and setup"
    >
      <div className="cinema-head">
        <h2>Render engine</h2>
        <button
          type="button"
          className="btn btn-quiet"
          disabled={status.checking}
          onClick={status.refresh}
        >
          {status.checking && <StudioSpinner />}{' '}
          {status.checking ? 'Checking…' : 'Check again'}
        </button>
      </div>
      <label>
        Video model
        <select
          value={selected}
          disabled={locked || !engines.length}
          onChange={(e) => choose(e.target.value)}
        >
          {!engines.some((e) => e.id === selected) && (
            <option value={selected}>
              {current?.name ??
                (status.checking
                  ? 'Checking available models…'
                  : 'Selected model')}
            </option>
          )}
          {engines.map((e) => (
            <option key={e.id} value={e.id}>
              {e.name}
            </option>
          ))}
        </select>
      </label>
      <dl className="cinema-specs">
        <div>
          <dt>Your graphics card</dt>
          <dd>
            {gpu?.name || (status.checking ? 'Detecting…' : 'Unavailable')}
          </dd>
          {gpu?.vram_gb != null && (
            <small>{Number(gpu.vram_gb.toFixed(1))} GB VRAM</small>
          )}
          {gpu?.ram_gb != null && (
            <small className="cinema-ram">
              {Number(gpu.ram_gb.toFixed(1))} GB{' '}
              {gpu.unified_memory ? 'unified memory' : 'system RAM'}
            </small>
          )}
        </div>
        <div>
          <dt>{current?.hosted ? 'Cloud rendering' : 'Model requirements'}</dt>
          <dd>
            {current?.requirements ||
              (status.checking ? 'Checking…' : 'Requirements unavailable')}
          </dd>
        </div>
      </dl>
      {current?.sizing_note && (
        <p className="cinema-quiet">{current.sizing_note}</p>
      )}
      {current?.hosted && (
        <CloudKey
          saved={!!status.data?.cloud?.saved}
          url={status.data?.cloud?.setup_url}
          refresh={status.refresh}
        />
      )}
      {current && (
        <p
          className={'cinema-readiness ' + (current.ready ? 'ready' : 'setup')}
          role="status"
        >
          <strong>
            {current.ready ? 'Ready to generate' : 'Setup required'}
          </strong>
          {current.reason && <span>{current.reason}</span>}
        </p>
      )}
      {status.issue && (
        <p className="ac-inline-error" role="alert">
          {status.issue}
        </p>
      )}
      {current &&
        ((current.setup_steps?.length ?? 0) > 0 ||
          (current.models?.length ?? 0) > 0 ||
          current.setup_url) && (
          <details className="cinema-setup">
            <summary>Model setup and files</summary>
            {!!current.setup_steps?.length && (
              <ol>
                {current.setup_steps.map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ol>
            )}
            {!!current.assets?.length && (
              <ul>
                {current.assets.map((f) => (
                  <li key={f.filename}>
                    <a href={f.url} target="_blank" rel="noreferrer">
                      <code>
                        {f.folder}/{f.filename}
                      </code>
                    </a>{' '}
                    · {gb(f.bytes)}
                  </li>
                ))}
              </ul>
            )}
            {!current.assets?.length && !!current.models?.length && (
              <ul>
                {current.models.map((f) => (
                  <li key={f}>
                    <code>{f}</code>
                  </li>
                ))}
              </ul>
            )}
            <div className="ac-toolbar">
              {!current.hosted && status.data?.comfy_installer_url && (
                <a
                  href={status.data.comfy_installer_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  Install ComfyUI ↗
                </a>
              )}
              {(current.official_sources?.[0] || current.setup_url) && (
                <a
                  href={current.official_sources?.[0] || current.setup_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  Model documentation ↗
                </a>
              )}
            </div>
          </details>
        )}
      {current && !current.hosted && !!current.assets?.length && (
        <ModelDownloads key={current.id} engine={current} />
      )}
    </section>
  )
}

function CloudKey({
  saved,
  url,
  refresh,
}: {
  saved: boolean
  url?: string
  refresh: () => void
}) {
  const [credentials, setCredentials] = useState('')
  const [busy, setBusy] = useState(false)
  const [issue, setIssue] = useState('')
  const [edit, setEdit] = useState(false)
  async function change(remove: boolean) {
    setIssue('')
    setBusy(true)
    try {
      await request(
        '/api/cinema/higgsfield',
        remove ? 'DELETE' : 'PUT',
        remove ? undefined : { credentials: credentials.trim() },
      )
      setCredentials('')
      setEdit(false)
      refresh()
    } catch (e) {
      setIssue(
        e instanceof Error ? e.message : 'Unable to save cloud settings.',
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="cinema-cloud-key">
      <strong>
        {saved
          ? 'Higgsfield API key saved on this computer'
          : 'Connect Higgsfield'}
      </strong>
      {(!saved || edit) && (
        <label>
          API credentials
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder="Key ID:Key secret"
            value={credentials}
            onChange={(e) => setCredentials(e.target.value)}
          />
        </label>
      )}
      <div className="ac-toolbar">
        {(!saved || edit) && (
          <button
            type="button"
            className="btn btn-ghost"
            disabled={busy || !credentials.trim()}
            onClick={() => void change(false)}
          >
            Save key
          </button>
        )}
        {saved && !edit && (
          <button
            type="button"
            className="btn btn-quiet"
            disabled={busy}
            onClick={() => setEdit(true)}
          >
            Change key
          </button>
        )}
        {saved && (
          <button
            type="button"
            className="btn btn-quiet"
            disabled={busy}
            onClick={() => void change(true)}
          >
            Remove key
          </button>
        )}
        {url && (
          <a href={url} rel="noreferrer" target="_blank">
            Higgsfield account ↗
          </a>
        )}
      </div>
      {issue && <small role="alert">{issue}</small>}
    </div>
  )
}

// The service bills whole seconds per output shot. All charges displayed here
// are estimates; the user confirms each cloud render explicitly.
export function CloudReview({
  scope,
  seconds,
  rate,
  busy,
  cancel,
  confirm,
}: {
  scope: string
  seconds: number
  rate: number
  busy: boolean
  cancel: () => void
  confirm: () => void
}) {
  const estimate = (Math.max(0, seconds) * rate).toLocaleString('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
  })
  return (
    <div
      className="cinema-cloud-review"
      role="group"
      aria-label="Confirm paid cloud generation"
    >
      <strong>Confirm paid Higgsfield render</strong>
      <p>{scope}</p>
      <p>
        {seconds} estimated billable seconds × ${rate.toFixed(3)} USD/sec ·
        approximately <b>{estimate} USD</b>. Provider pricing and charges may
        vary.
      </p>
      <div className="ac-toolbar">
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy}
          onClick={confirm}
        >
          Confirm paid render
        </button>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={busy}
          onClick={cancel}
        >
          Cancel
        </button>
      </div>
    </div>
  )
}

type DownloadJob = {
  id: string
  model: string
  state: string
  bytes: number
  total: number
  message: string
}
const gb = (bytes: number) =>
  (Math.max(0, bytes) / 1e9).toLocaleString('en-US', {
    maximumFractionDigits: 1,
  }) + ' GB'
function ModelDownloads({ engine }: { engine: Engine }) {
  const [open, setOpen] = useState(false),
    [folder, setFolder] = useState(''),
    [busy, setBusy] = useState(false)
  const [jobs, setJobs] = useState<DownloadJob[]>([]),
    [issue, setIssue] = useState(''),
    [version, setVersion] = useState(0)
  useEffect(() => {
    if (!open) return
    let live = true,
      timer: number | undefined
    async function read() {
      try {
        const result = await request<{ jobs: DownloadJob[] }>(
          '/api/cinema/downloads',
        )
        if (live) setJobs(result.jobs.filter((j) => j.model === engine.id))
      } catch (e) {
        if (live)
          setIssue(e instanceof Error ? e.message : 'Unable to read downloads.')
      }
      if (live) timer = window.setTimeout(read, 2500)
    }
    void read()
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [open, engine.id, version])
  async function change(id?: string) {
    setBusy(true)
    setIssue('')
    try {
      if (id) await request('/api/cinema/downloads/' + id + '/cancel', 'POST')
      else
        await request('/api/cinema/downloads', 'POST', {
          model: engine.id,
          models_dir: folder.trim(),
        })
      setVersion((n) => n + 1)
    } catch (e) {
      setIssue(e instanceof Error ? e.message : 'Download request failed.')
    } finally {
      setBusy(false)
    }
  }
  const active = jobs.find((j) => j.state === 'queued' || j.state === 'running')
  return (
    <details
      className="cinema-setup"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>Install model files</summary>
      <div className="cinema-download">
        <label>
          ComfyUI models folder
          <input
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
            placeholder="Full path to your ComfyUI models folder"
            spellCheck={false}
          />
        </label>
        <button
          className="btn btn-ghost"
          type="button"
          disabled={busy || !!active || !folder.trim()}
          onClick={() => void change()}
        >
          Download model files
          {engine.download_bytes ? ' · up to ' + gb(engine.download_bytes) : ''}
        </button>
        {jobs.slice(0, 4).map((j) => (
          <div key={j.id} className="music-editor">
            <small role="status">
              {j.state} · {gb(j.bytes)} of {gb(j.total)}{' '}
              {j.message && '· ' + j.message}
            </small>
            {(j.state === 'queued' || j.state === 'running') && (
              <>
                <progress
                  value={j.bytes}
                  max={Math.max(1, j.total)}
                  aria-label="Model files downloaded"
                />
                <button
                  className="btn btn-quiet"
                  type="button"
                  disabled={busy}
                  onClick={() => void change(j.id)}
                >
                  Cancel download
                </button>
              </>
            )}
          </div>
        ))}
        {issue && <small role="alert">{issue}</small>}
      </div>
    </details>
  )
}
