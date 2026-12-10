import { useCallback, useEffect, useRef, useState } from 'react'
import type { Session } from '@supabase/supabase-js'
import { Production } from './Production'
import { ProcessingPanel, useCompute, computeQuery, computeBody, generationEnabled, type ComputeSelection } from './Compute'
import { auth, call, names, providers, type Account, type Job } from './client'

type Payload = Partial<ComputeSelection> & {
  request_id: string
  capability: string
  funding: 'company' | 'byok'
  prompt: string
  seconds: number
  aspect: string
  source_path?: string
  production_preset_id?: string
  youtube_video_id?: string
  sponsor_ranges?: { start: number; end: number; label: string }[]
}
type Quote = { body: Payload; credits: number }
const describe = (err: unknown) =>
  err instanceof Error ? err.message : String(err)
function youtubeId(text: string) {
  let id = text.trim()
  if (!/^[A-Za-z0-9_-]{11}$/.test(id)) {
    try {
      const u = new URL(id)
      if (u.protocol !== 'https:') return ''
      if (u.hostname === 'youtu.be') id = u.pathname.slice(1)
      else if (
        ['youtube.com', 'www.youtube.com', 'm.youtube.com'].includes(u.hostname)
      )
        id =
          u.pathname === '/watch'
            ? u.searchParams.get('v') || ''
            : u.pathname.match(/^\/(?:shorts|live)\/([^/]+)$/)?.[1] || ''
      else return ''
    } catch {
      return ''
    }
  }
  return /^[A-Za-z0-9_-]{11}$/.test(id) ? id : ''
}
export function CloudCreate({
  session,
  account,
  onJob,
}: {
  session: Session
  account: Account
  onJob: () => void
}) {
  const compute = useCompute()
  const computeKey = computeQuery(compute.selection)
  const caps = account.capabilities.filter(c => generationEnabled || !['runpod-video','runpod-scene','higgsfield-video','higgsfield-edit'].includes(c.id))
  const [id, setId] = useState(
      caps.find((c) => c.company || c.byok)?.id ?? caps[0]?.id ?? '',
    ),
    [own, setOwn] = useState(false)
  const [prompt, setPrompt] = useState(''),
    [seconds, setSeconds] = useState(5),
    [aspect, setAspect] = useState('16:9')
  const [file, setFile] = useState<File | null>(null),
    [quote, setQuote] = useState<Quote | null>(null),
    [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const [sourceKind, setSourceKind] = useState('upload'),
    [link, setLink] = useState('')
  const [ranges, setRanges] = useState<
    { start: string; end: string; label: string }[]
  >([])
  const [preset, setPreset] = useState<string | null>(null),
    [productionBusy, setProductionBusy] = useState(false)
  const setProductionPreset = useCallback((next: string | null) => {
    setPreset(next)
    setQuote(null)
  }, [])
  const cached = useRef<{ file: File; path: string }>()
  const cap = caps.find((c) => c.id === id)
  const funding = cap?.byok && (own || !cap.company) ? 'byok' : 'company'
  const paid = account.tier !== 'free'
  const personal = Boolean(
    cap?.byok && account.providers.includes(cap.provider),
  )
  const local = ['runpod-clip','runpod-podcast'].includes(id) && compute.selection.compute_target === 'local'
  const available = paid && (local ? compute.ready : funding === 'company' ? cap?.company : personal)
  const bounded = cap
    ? Math.max(cap.min_seconds, Math.min(cap.max_seconds, seconds))
    : seconds
  const online = id === 'runpod-clip' && sourceKind === 'youtube'
  const runpod = id === 'runpod-clip' || id === 'runpod-podcast'
  const [overLimit, setOverLimit] = useState(false)
  const locked = !!busy
  useEffect(() => { setQuote(null) }, [computeKey])
  useEffect(() => {
    setOverLimit(false)
    if (!file || !runpod || online || !cap) return
    const media = document.createElement('video')
    const url = URL.createObjectURL(file)
    media.preload = 'metadata'
    media.onloadedmetadata = () => {
      if (Number.isFinite(media.duration) && media.duration > 0) {
        const length = Math.ceil(media.duration)
        setSeconds(Math.max(cap.min_seconds, Math.min(cap.max_seconds, length)))
        setOverLimit(length > cap.max_seconds)
        setQuote(null)
      }
    }
    media.src = url
    return () => {
      media.onloadedmetadata = null
      media.removeAttribute('src')
      media.load()
      URL.revokeObjectURL(url)
    }
  }, [file, runpod, online, cap?.id, cap?.max_seconds, cap?.min_seconds])
  useEffect(() => {
    if (runpod && productionBusy) setQuote(null)
  }, [runpod, productionBusy])
  function change(fn: () => void) {
    setQuote(null)
    setError('')
    fn()
  }
  async function submit(confirmed = false) {
    if (!cap || !available || locked || (runpod && productionBusy)) return
    setBusy(confirmed ? 'Submitting job…' : 'Preparing quote…')
    setError('')
    try {
      if (confirmed && quote) {
        await call<Job>(session, '/v1/jobs', 'POST', {
          ...quote.body,
          max_credits: quote.credits,
        })
        onJob()
        return
      }
      const body: Payload = {
        request_id: crypto.randomUUID(),
        capability: id,
        funding: local ? 'company' : funding,
        ...(runpod ? computeBody(compute.selection) : {}),
        prompt: prompt.trim(),
        seconds: bounded,
        aspect,
      }
      if (runpod && preset) body.production_preset_id = preset
      if (runpod && ranges.length) {
        body.sponsor_ranges = ranges.map((r) => ({
          start: Number(r.start),
          end: Number(r.end),
          label: r.label.trim() || 'Sponsor read',
        }))
        if (
          ranges.some((r) => !r.start.trim() || !r.end.trim()) ||
          body.sponsor_ranges.some(
            (r) =>
              !Number.isFinite(r.start) ||
              !Number.isFinite(r.end) ||
              r.start < 0 ||
              r.end <= r.start ||
              r.end > bounded,
          )
        )
          throw Error(
            'Enter a start and end inside the source duration for each sponsor read.',
          )
      }
      if (online) {
        body.youtube_video_id = youtubeId(link)
        if (!body.youtube_video_id)
          throw Error('Enter a YouTube video or Short URL.')
      } else if (cap.input === 'file') {
        if (!file) throw Error('Select a recording.')
        if (cached.current?.file !== file) {
          const target = await call<{
            bucket: string
            path: string
            token: string
          }>(session, '/v1/uploads', 'POST', { name: file.name })
          const up = await auth!.storage
            .from(target.bucket)
            .uploadToSignedUrl(target.path, target.token, file, {
              contentType: file.type || 'application/octet-stream',
            })
          if (up.error) throw up.error
          cached.current = { file, path: target.path }
        }
        body.source_path = cached.current.path
      }
      const q = await call<{ credits: number }>(
        session,
        '/v1/quote',
        'POST',
        body,
      )
      setQuote({ body, credits: q.credits })
    } catch (err) {
      setError(describe(err))
    } finally {
      setBusy('')
    }
  }
  return (
    <>
      <h1>Create a project</h1>
      <section className="wc-form">
        <h2>New job</h2>
        {runpod && <ProcessingPanel disabled={locked}/>}
        <fieldset disabled={locked}>
          <label>
            What would you like to make?
            <select
              value={id}
              onChange={(e) =>
                change(() => {
                  setId(e.target.value)
                  setOwn(false)
                  setSeconds(
                    ['runpod-clip', 'runpod-podcast'].includes(e.target.value)
                      ? 60
                      : 5,
                  )
                })
              }
            >
              {caps.map((c) => (
                <option key={c.id} value={c.id}>
                  {names[c.id] || c.id}
                </option>
              ))}
            </select>
          </label>
          {cap && (
            <>
              {!local && <label>
                Payment source
                <select
                  value={funding}
                  onChange={(e) =>
                    change(() => setOwn(e.target.value === 'byok'))
                  }
                >
                  <option value="company" disabled={!cap.company}>
                    Plan credits
                  </option>
                  {cap.byok && (
                    <option value="byok" disabled={!personal}>
                      My {providers[cap.provider] || cap.provider} key
                    </option>
                  )}
                </select>
              </label>}
              {id === 'runpod-clip' && (
                <label>
                  Source
                  <select
                    value={sourceKind}
                    onChange={(e) =>
                      change(() => setSourceKind(e.target.value))
                    }
                  >
                    <option value="upload">Upload a recording</option>
                    <option value="youtube">YouTube video or Short</option>
                  </select>
                </label>
              )}
              {online && (
                <label>
                  YouTube video link
                  <input
                    value={link}
                    type="url"
                    placeholder="https://www.youtube.com/watch?v=…"
                    onChange={(e) => change(() => setLink(e.target.value))}
                  />
                </label>
              )}
              {cap.input === 'file' && !online && (
                <label>
                  Source recording
                  <input
                    type="file"
                    accept="audio/*,video/*,.mkv,.mov"
                    onChange={(e) =>
                      change(() => setFile(e.target.files?.[0] ?? null))
                    }
                  />
                </label>
              )}
              {!runpod && (
                <label>
                  Prompt
                  <textarea
                    rows={3}
                    value={prompt}
                    maxLength={6000}
                    onChange={(e) => change(() => setPrompt(e.target.value))}
                  />
                </label>
              )}
              {cap.max_seconds > cap.min_seconds && (
                <label>
                  {runpod
                    ? 'Maximum source duration in seconds'
                    : 'Duration in seconds'}
                  <input
                    type="number"
                    min={cap.min_seconds}
                    max={cap.max_seconds}
                    value={seconds}
                    onBlur={() => setSeconds(bounded)}
                    onChange={(e) =>
                      change(() => setSeconds(Number(e.target.value)))
                    }
                  />
                </label>
              )}
              {runpod && (
                <details>
                  <summary>Protect sponsor reads</summary>
                  <p>
                    Use seconds on the original recording. AutoClip keeps each
                    marked read together.
                  </p>
                  {ranges.map((r, index) => (
                    <div key={index} className="wc-range">
                      {(['start', 'end', 'label'] as const).map((k) => (
                        <label key={k}>
                          {k === 'label'
                            ? 'Sponsor'
                            : k === 'start'
                              ? 'Start (s)'
                              : 'End (s)'}
                          <input
                            type={k === 'label' ? 'text' : 'number'}
                            min={k === 'label' ? undefined : 0}
                            step={k === 'label' ? undefined : '.01'}
                            value={r[k]}
                            onChange={(e) =>
                              change(() =>
                                setRanges(
                                  ranges.map((v, i) =>
                                    i === index
                                      ? { ...v, [k]: e.target.value }
                                      : v,
                                  ),
                                ),
                              )
                            }
                          />
                        </label>
                      ))}
                      <button
                        onClick={() =>
                          change(() =>
                            setRanges(ranges.filter((_, i) => i !== index)),
                          )
                        }
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                  <button
                    disabled={ranges.length >= 100}
                    onClick={() =>
                      change(() =>
                        setRanges([
                          ...ranges,
                          { start: '', end: '', label: '' },
                        ]),
                      )
                    }
                  >
                    Add protected range
                  </button>
                </details>
              )}
              {!(id.endsWith('-copy') || id === 'runpod-podcast') && (
                <label>
                  Frame
                  <select
                    value={aspect}
                    onChange={(e) => change(() => setAspect(e.target.value))}
                  >
                    {['16:9', '9:16', '1:1'].map((a) => (
                      <option key={a}>{a}</option>
                    ))}
                  </select>
                </label>
              )}
            </>
          )}
        </fieldset>
        {runpod && (
          <Production
            session={session}
            disabled={locked || !paid}
            onChange={setProductionPreset}
            onBusy={setProductionBusy}
          />
        )}
        {overLimit && (
          <p role="alert">
            This recording exceeds the hosted source limit. Choose a shorter
            file.
          </p>
        )}
        {!available && (
          <p>
            {!paid ? (
              <a href="#billing">Choose a plan to start a hosted job.</a>
            ) : local ? (
              'Choose an online computer in Processing to start a local job.'
            ) : cap?.byok && !personal ? (
              <a href="#keys">
                Connect your provider key to use your own balance.
              </a>
            ) : (
              'This render engine is awaiting configuration.'
            )}
          </p>
        )}
        {quote ? (
          <div className="wc-quote">
            <strong>
              {quote.credits} {local ? 'cloud processing credits · Local' : (quote.credits === 1 ? 'credit' : 'credits') + ' from your balance'}
            </strong>
            {funding === 'byok' && (
              <p>Your provider bills its own usage separately.</p>
            )}
            <div className="wc-buttons">
              <button
                className="wc-primary"
                disabled={locked || (runpod && productionBusy)}
                onClick={() => void submit(true)}
              >
                Confirm and start
              </button>
              <button disabled={locked} onClick={() => setQuote(null)}>
                Back
              </button>
            </div>
          </div>
        ) : (
          <button
            className="wc-primary"
            disabled={
              locked ||
              overLimit ||
              (runpod && productionBusy) ||
              !available ||
              (!runpod && !prompt.trim()) ||
              (cap?.input === 'file'
                ? online
                  ? !youtubeId(link)
                  : !file
                : !prompt.trim())
            }
            onClick={() => void submit()}
          >
            Get quote
          </button>
        )}
        {busy && <p role="status">{busy}</p>}
        {error && <p role="alert">{error}</p>}
      </section>
    </>
  )
}

export function CloudJobs({ session }: { session: Session }) {
  const [jobs, setJobs] = useState<Job[]>([]),
    [error, setError] = useState(''),
    [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let live = true,
      timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const rows = await call<Job[]>(session, '/v1/jobs')
        if (live) {
          setJobs(rows)
          setError('')
          setLoaded(true)
        }
      } catch (err) {
        if (live) setError(describe(err))
      } finally {
        if (live) timer = setTimeout(() => void poll(), 6000)
      }
    }
    void poll()
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [session])
  async function download(job: Job) {
    try {
      let url = job.result?.url
      if (job.result?.path) {
        const r = await auth!.storage
          .from('autoclip-media')
          .createSignedUrl(job.result.path, 600)
        if (r.error) throw r.error
        url = r.data.signedUrl
      }
      if (!url) throw Error('This result has no download link.')
      const target = new URL(url)
      if (
        target.protocol !== 'https:' &&
        !(
          target.protocol === 'http:' &&
          ['localhost', '127.0.0.1'].includes(target.hostname)
        )
      )
        throw Error('Invalid result URL.')
      const a = document.createElement('a')
      a.href = url
      a.target = '_blank'
      a.rel = 'noopener noreferrer'
      a.click()
    } catch (err) {
      setError(describe(err))
    }
  }
  return (
    <>
      <h1>My jobs</h1>
      <section className="wc-form">
        <h2>Recent activity</h2>
        {error && <p role="alert">{error}</p>}
        {loaded && !jobs.length && <p>Your submitted jobs will appear here.</p>}
        {jobs.map((j) => (
          <article className="wc-job" key={j.id}>
            <div>
              <strong>{names[j.capability] || j.capability}</strong>
              <small>
                {new Date(j.created_at).toLocaleString()} · {j.status}
              </small>
            </div>
            <small>
              {j.funding === 'byok'
                ? 'Your provider key'
                : j.status === 'succeeded' || j.status === 'completed'
                  ? 'Charged ' + j.charged_credits + ' credits'
                  : j.status === 'failed'
                    ? 'Charged ' + j.charged_credits + ' credits'
                    : 'Quote ' + j.reserved_credits + ' credits'}
            </small>
            {j.error && <p>{j.error}</p>}
            {j.result?.text && <p className="wc-copy">{j.result.text}</p>}
            {(j.result?.path || j.result?.url) && (
              <button onClick={() => void download(j)}>Open result</button>
            )}
          </article>
        ))}
      </section>
    </>
  )
}
