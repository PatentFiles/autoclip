import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Source } from '../api'
import { request, useStudio } from '../studio'
import { StudioSpinner } from '../components/StudioSpinner'
import {
  CinemaEngine,
  CloudReview,
  useCinemaReadiness,
} from '../components/CinemaEngine'
import './restyle-studio.css'
import './cinema.css'

type Kind = 'video' | 'thumbnail' | 'motion'
type Preset = {
  id: string
  name: string
  description: string
  reference?: string
  default_prompt?: string
}
type Cut = { id?: string; title?: string; start: number; end: number }
type Render = {
  id: string
  title: string
  kind: Kind
  state: string
  progress: number
  error?: string
  engine?: string
  model?: string
  prompt?: string
  preset: string
  start: number
  end: number
  created: string
}
const base = '/api/restyle'
const stamp = (s: number) => {
  const t = Math.floor(s)
  return [Math.floor(t / 3600), Math.floor(t / 60) % 60, t % 60]
    .map((v, i) => (i === 0 ? String(v) : String(v).padStart(2, '0')))
    .join(':')
    .replace(/^0:/, '')
}
const working = (r: Render) => ['queued', 'running'].includes(r.state)
const message = (e: unknown) =>
  e instanceof Error ? e.message : 'The request could not be completed.'

export function RestyleStudio({ kind = 'video' }: { kind?: Kind }) {
  const { profile } = useStudio()
  const motion = kind === 'motion'
  const [videoModel, setVideoModel] = useState('wan-vace-1.3b')
  const [direction, setDirection] = useState('')
  const [resolution, setResolution] = useState('480p')
  const [cloudReview, setCloudReview] = useState(false)
  const [resumeId, setResumeId] = useState('')
  const [resuming, setResuming] = useState('')
  const [seed, setSeed] = useState('')
  const hardware = useCinemaReadiness(motion)
  const videoEngine = hardware.data?.engines.find(
    (m) => m.kind === 'motion' && m.id === videoModel,
  )
  const [sources, setSources] = useState<Source[]>([])
  const [sourceId, setSourceId] = useState('')
  const [presets, setPresets] = useState<Preset[]>([])
  const [preset, setPreset] = useState(
    kind === 'thumbnail' ? 'original' : 'paper',
  )
  const [engine, setEngine] = useState('local')
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState('')
  const [modelStatus, setModelStatus] = useState('')
  const [modelTesting, setModelTesting] = useState(false)
  const [suggestions, setSuggestions] = useState<
    { frame: number; seconds: number }[]
  >([])
  const [headline, setHeadline] = useState('')
  const [start, setStart] = useState(0)
  const [end, setEnd] = useState(0)
  const [cuts, setCuts] = useState<Cut[]>([])
  const [scenes, setScenes] = useState<Cut[]>([])
  const [history, setHistory] = useState<Render[]>([])
  const [saving, setSaving] = useState('')
  const [vault, setVault] = useState<string[]>([])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [imgError, setImgError] = useState(false)
  const [previewTime, setPreviewTime] = useState(0)
  const [showOriginal, setShowOriginal] = useState(false)
  const chooser = useRef<HTMLInputElement>(null)
  const selectedRef = useRef('')
  const source = sources.find((s) => s.id === sourceId)
  const still = kind === 'thumbnail'
  const style = presets.find((s) => s.id === preset)
  const maxFrame = Math.max(
    0,
    (source?.duration_s ?? 0) - 1 / (source?.fps || 30),
  )

  useEffect(() => {
    let alive = true
    Promise.all([
      api.listSources(),
      request<Preset[]>(base + (motion ? '/motion-presets' : '/presets')),
    ])
      .then(([items, styles]) => {
        if (alive) {
          setSources(items.filter((s) => s.has_video))
          setPresets(styles)
        }
      })
      .catch((e) => alive && setError(message(e)))
    return () => {
      alive = false
    }
  }, [motion])

  useEffect(() => {
    setPreset(kind === 'thumbnail' ? 'original' : 'paper')
    setEngine(motion ? 'motion' : 'local')
    setError('')
  }, [kind])

  useEffect(() => {
    let alive = true
    let timer: number | undefined
    setHistory([])
    const refresh = async () => {
      try {
        const jobs = await request<Render[]>(
          base + '/renders?kind=' + (motion ? 'video' : kind),
        )
        if (alive)
          setHistory(jobs.filter((j) => (j.engine === 'motion') === motion))
      } catch (exc) {
        if (alive) setError(message(exc))
      }
      if (alive) timer = window.setTimeout(refresh, 2200)
    }
    void refresh()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [kind, motion, profile?.id])

  useEffect(() => {
    selectedRef.current = sourceId
    setCuts([])
    setScenes([])
    setSuggestions([])
    setStart(0)
    setEnd(
      motion ? Math.min(5, source?.duration_s ?? 0) : (source?.duration_s ?? 0),
    )
    setBusy('')
    setError('')
    let alive = true
    if (sourceId)
      request<Cut[]>(base + '/source/' + sourceId + '/cuts')
        .then((list) => alive && setCuts(list))
        .catch((e) => alive && setError(message(e)))
    return () => {
      alive = false
    }
  }, [sourceId, source?.duration_s])

  useEffect(() => {
    const timer = window.setTimeout(
      () => setPreviewTime(Math.min(start, maxFrame)),
      220,
    )
    return () => window.clearTimeout(timer)
  }, [start, maxFrame])
  useEffect(() => {
    setImgError(false)
  }, [sourceId, previewTime, showOriginal, preset])

  async function upload(file?: File) {
    if (!file) return
    setBusy('Importing video')
    setError('')
    try {
      const s = await api.uploadSource(file)
      if (!s.has_video) throw new Error('Choose a file with a video track.')
      setSources((old) => [s, ...old.filter((x) => x.id !== s.id)])
      setSourceId(s.id)
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy('')
      if (chooser.current) chooser.current.value = ''
    }
  }
  async function scan() {
    const target = sourceId
    setBusy('Finding scene cuts')
    setError('')
    try {
      const list = await request<Cut[]>(base + '/source/' + target + '/scenes')
      if (selectedRef.current === target) setScenes(list)
    } catch (e) {
      if (selectedRef.current === target) setError(message(e))
    } finally {
      if (selectedRef.current === target) setBusy('')
    }
  }
  async function probeModels() {
    setModelStatus('Checking local models…')
    setError('')
    try {
      const res = await request<{
        available: boolean
        address: string | null
        models: string[]
      }>(base + '/models')
      setModels(res.models)
      setModel(res.models[0] || '')
      setModelStatus(
        res.available
          ? res.models.length
            ? 'Connected to ' + res.address
            : 'Connected. Add a checkpoint to models/checkpoints.'
          : 'ComfyUI is offline.',
      )
    } catch (e) {
      setModelStatus(message(e))
    }
  }
  async function testModel() {
    setModelTesting(true)
    setModelStatus('Generating a small test image…')
    try {
      await request(base + '/models/test', 'POST', { model })
      setModelStatus(
        'Verified. The checkpoint rendered a test image on this computer.',
      )
    } catch (e) {
      setModelStatus(message(e))
    } finally {
      setModelTesting(false)
    }
  }
  async function suggest() {
    const target = sourceId
    setBusy('Finding thumbnail frames')
    setError('')
    try {
      const rows = await request<{ frame: number; seconds: number }[]>(
        base + '/source/' + target + '/candidates',
      )
      if (selectedRef.current === target) setSuggestions(rows)
    } catch (e) {
      if (selectedRef.current === target) setError(message(e))
    } finally {
      if (selectedRef.current === target) setBusy('')
    }
  }
  useEffect(() => {
    setCloudReview(false)
  }, [sourceId, start, end, preset, videoModel, direction, seed, resolution])
  async function create(paid = false) {
    if (
      motion &&
      (hardware.checking ||
        !videoEngine?.ready ||
        Boolean(videoEngine.hosted) !== paid)
    )
      return
    if (
      motion &&
      !videoEngine?.hosted &&
      seed !== '' &&
      (!Number.isSafeInteger(Number(seed)) ||
        Number(seed) < 0 ||
        Number(seed) > 2147483647)
    ) {
      setError('Enter a whole number from 0 to 2147483647 for the seed.')
      return
    }
    setBusy(still ? 'Queuing thumbnail' : 'Queuing scene')
    setError('')
    try {
      const item = await request<Render>(base + '/renders', 'POST', {
        source_id: sourceId,
        kind: still ? 'thumbnail' : 'video',
        preset,
        engine: motion ? 'motion' : engine,
        model: motion ? videoModel : model,
        start,
        end: still ? null : end,
        headline: still ? headline : '',
        ...(motion
          ? {
              prompt: direction.trim(),
              ...(videoModel === 'wan-vace-14b' ? { resolution } : {}),
              ...(!videoEngine?.hosted && seed !== ''
                ? { seed: Number(seed) }
                : {}),
            }
          : {}),
        ...(paid ? { cloud_confirmed: true } : {}),
      })
      setCloudReview(false)
      setHistory((old) => [item, ...old.filter((x) => x.id !== item.id)])
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy('')
    }
  }
  async function resumeCloud(id: string) {
    setResuming(id)
    setError('')
    try {
      const updated = await request<Render>(
        base + '/renders/' + id + '/resume',
        'POST',
        { cloud_confirmed: true },
      )
      setHistory((old) => old.map((r) => (r.id === id ? updated : r)))
      setResumeId('')
    } catch (e) {
      setError(message(e))
    } finally {
      setResuming('')
    }
  }
  async function saveToVault(id: string) {
    setSaving(id)
    setError('')
    try {
      await request(base + '/renders/' + id + '/vault', 'POST')
      setVault((old) => [...old, id])
    } catch (e) {
      setError(message(e))
    } finally {
      setSaving('')
    }
  }
  function selectCut(range: Cut) {
    setStart(Math.min(maxFrame, range.start))
    setEnd(Math.min(source?.duration_s ?? range.end, range.end))
  }
  const previewUrl =
    base +
    '/source/' +
    sourceId +
    '/frame?second=' +
    previewTime +
    '&preset=' +
    (motion || showOriginal ? 'original' : preset)
  const validRange =
    !!source &&
    start >= 0 &&
    start < source.duration_s &&
    (still || (end > start && end <= source.duration_s))
  const canCreate =
    validRange &&
    !busy &&
    (!motion || (!!videoEngine?.ready && !hardware.checking)) &&
    (motion || engine !== 'comfy' || !!model)
  const duration = Math.max(0, Math.round((end - start) * 1e6) / 1e6)
  const quote = (length: number) => {
    const d = Math.max(0, Math.round(length * 1e6) / 1e6)
    return (
      Math.floor(d / 20) * 20 +
      (d % 20 > 0 ? Math.max(3, Math.ceil(d % 20)) : 0)
    )
  }
  const billableSeconds = quote(duration)
  const cloud = hardware.data?.engines.find(
    (e) => e.kind === 'motion' && e.hosted,
  )
  return (
    <div className="restyle-studio studio-page">
      <div className="restyle-grid">
        <div className="ac-panel ac-form">
          <h2>
            {still
              ? 'Create a thumbnail'
              : motion
                ? 'Recreate a scene'
                : 'Apply frame effects'}
          </h2>
          <label>
            Source video
            <select
              value={sourceId}
              onChange={(e) => setSourceId(e.target.value)}
              disabled={busy === 'Importing video'}
            >
              <option value="">Choose an existing video</option>
              {sources.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.title} · {stamp(s.duration_s)}
                </option>
              ))}
            </select>
          </label>
          <div>
            <input
              className="rs-hidden"
              ref={chooser}
              type="file"
              accept="video/*,.mkv,.mov,.webm"
              onChange={(e) => void upload(e.target.files?.[0])}
            />
            <button
              type="button"
              className="btn btn-ghost"
              disabled={!!busy}
              onClick={() => chooser.current?.click()}
            >
              Upload video
            </button>
          </div>
          {source && (
            <>
              <div className="ac-toolbar">
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={!!busy}
                  onClick={() => void scan()}
                >
                  Detect scenes
                </button>
                {still && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={!!busy}
                    onClick={() => void suggest()}
                  >
                    Suggest thumbnail frames
                  </button>
                )}
                {scenes.length > 0 && (
                  <span>
                    {scenes.length} {scenes.length === 1 ? 'scene' : 'scenes'}
                  </span>
                )}
              </div>
              {still && suggestions.length > 0 && (
                <div className="rs-candidates" aria-label="Suggested frames">
                  {suggestions.map((s) => (
                    <button
                      type="button"
                      key={s.frame}
                      aria-label={'Use frame at ' + stamp(s.seconds)}
                      onClick={() => setStart(Math.min(maxFrame, s.seconds))}
                    >
                      <img
                        src={
                          base +
                          '/source/' +
                          sourceId +
                          '/frame?second=' +
                          Math.min(maxFrame, s.seconds)
                        }
                        alt=""
                      />
                      <span>{stamp(s.seconds)}</span>
                    </button>
                  ))}
                </div>
              )}
              {(scenes.length > 0 || cuts.length > 0) && (
                <label>
                  Use a scene or saved clip
                  <select
                    defaultValue=""
                    key={sourceId + '/' + scenes.length}
                    onChange={(e) => {
                      if (e.target.value) selectCut(JSON.parse(e.target.value))
                    }}
                  >
                    <option value="">Choose a range</option>
                    {[
                      ['Detected scenes', scenes],
                      ['Saved clip ranges', cuts],
                    ].map(
                      ([label, rows]) =>
                        (rows as Cut[]).length > 0 && (
                          <optgroup key={String(label)} label={String(label)}>
                            {(rows as Cut[]).map((c, i) => (
                              <option key={c.id ?? i} value={JSON.stringify(c)}>
                                {c.title || 'Scene ' + (i + 1)} ·{' '}
                                {stamp(c.start)}–{stamp(c.end)}
                              </option>
                            ))}
                          </optgroup>
                        ),
                    )}
                  </select>
                </label>
              )}
              <div className="ac-form-row">
                <label>
                  {still ? 'Frame time (seconds)' : 'Start (seconds)'}
                  <input
                    type="number"
                    min={0}
                    max={maxFrame}
                    step="any"
                    value={start}
                    onChange={(e) => setStart(e.target.valueAsNumber || 0)}
                  />
                </label>
                {!still && (
                  <label>
                    End (seconds)
                    <input
                      type="number"
                      min={0}
                      max={source.duration_s}
                      step="any"
                      value={end}
                      onChange={(e) => setEnd(e.target.valueAsNumber || 0)}
                    />
                  </label>
                )}
              </div>
            </>
          )}
          <label>
            {motion
              ? 'Animation or film style'
              : still
                ? 'Thumbnail style'
                : 'Frame effect'}
            <select
              value={preset}
              onChange={(e) => {
                setPreset(e.target.value)
                if (e.target.value === 'original') setEngine('local')
              }}
            >
              {presets
                .filter((p) => still || p.id !== 'original')
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {!motion && still && p.reference ? ' · ' + p.reference : ''}
                  </option>
                ))}
            </select>
          </label>
          {style?.description && <p className="rs-note">{style.description}</p>}
          {motion && (
            <div className="cinema-motion-prompts">
              <label>
                Scene direction <span className="cinema-quiet">(optional)</span>
                <textarea
                  className="cinema-directions"
                  value={direction}
                  maxLength={2000}
                  onChange={(e) => setDirection(e.target.value)}
                  placeholder={
                    style?.default_prompt ||
                    'Describe the characters, materials, lighting, or camera treatment.'
                  }
                />
              </label>
              {videoModel === 'wan-vace-14b' && (
                <label>
                  Generation resolution
                  <select
                    value={resolution}
                    onChange={(e) => setResolution(e.target.value)}
                  >
                    <option value="480p">480p</option>
                    <option value="720p">
                      720p · higher VRAM and render time
                    </option>
                  </select>
                </label>
              )}
              {!videoEngine?.hosted && (
                <details className="cinema-setup">
                  <summary>Generation seed</summary>
                  <label>
                    Seed
                    <input
                      type="number"
                      min={0}
                      max={2147483647}
                      step={1}
                      value={seed}
                      onChange={(e) => setSeed(e.target.value)}
                      placeholder="Automatic"
                    />
                  </label>
                </details>
              )}
            </div>
          )}
          {!motion && preset !== 'original' && (
            <label>
              Render method
              <select
                value={engine}
                onChange={(e) => {
                  setEngine(e.target.value)
                  if (e.target.value === 'comfy') void probeModels()
                }}
              >
                <option value="local">Local frame effects</option>
                <option value="comfy">
                  {still
                    ? 'AI image · ComfyUI'
                    : 'AI keyframe effect · ComfyUI'}
                </option>
              </select>
            </label>
          )}
          {!motion && engine === 'comfy' && (
            <div className="rs-models">
              <label>
                Checkpoint
                <select
                  value={model}
                  disabled={modelTesting}
                  onChange={(e) => {
                    setModel(e.target.value)
                    setModelStatus('')
                  }}
                >
                  {!models.length && (
                    <option value="">Choose an installed model</option>
                  )}
                  {models.map((m) => (
                    <option key={m}>{m}</option>
                  ))}
                </select>
              </label>
              <div className="ac-toolbar">
                <button
                  className="btn btn-ghost"
                  type="button"
                  disabled={modelTesting}
                  onClick={() => void probeModels()}
                >
                  Refresh models
                </button>
                <button
                  className="btn btn-ghost"
                  type="button"
                  disabled={!model || modelTesting}
                  onClick={() => void testModel()}
                >
                  {modelTesting && <StudioSpinner />} Test checkpoint
                </button>
                <span role="status">{modelStatus}</span>
              </div>
              <details open={!models.length}>
                <summary>Set up local AI</summary>
                <ol className="rs-setup">
                  <li>
                    Install and open{' '}
                    <a
                      href="https://github.com/Comfy-Org/ComfyUI#installing"
                      target="_blank"
                      rel="noreferrer"
                    >
                      ComfyUI
                    </a>{' '}
                    locally.
                  </li>
                  <li>
                    Download a complete{' '}
                    <a
                      href="https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5#use-with-github-repository-now-deprecated-comfyui-or-automatic1111"
                      target="_blank"
                      rel="noreferrer"
                    >
                      SD 1.5
                    </a>{' '}
                    (v1-5-pruned-emaonly.safetensors) or{' '}
                    <a
                      href="https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/tree/main"
                      target="_blank"
                      rel="noreferrer"
                    >
                      SDXL Base
                    </a>{' '}
                    (sd_xl_base_1.0.safetensors) checkpoint into ComfyUI’s{' '}
                    <code>models/checkpoints</code> folder. SD 1.5 is the
                    lighter option for a 6 GB GPU.
                  </li>
                  <li>
                    Start ComfyUI on port 8188. AutoClip normally uses port
                    8000. A source install can use{' '}
                    <code>
                      python main.py --listen 127.0.0.1 --port 8188 --lowvram
                    </code>
                    .
                  </li>
                  <li>
                    Refresh models, choose the checkpoint and select Test
                    checkpoint.
                  </li>
                </ol>
              </details>
              <p className="rs-note">
                {still
                  ? 'The selected frame guides the generated image.'
                  : 'AI draws keyframes; motion tracking carries their detail between frames. Fine text, faces and props can change.'}
              </p>
            </div>
          )}
          {still && (
            <label>
              Thumbnail headline (optional)
              <input
                value={headline}
                maxLength={140}
                onChange={(e) => setHeadline(e.target.value)}
              />
            </label>
          )}
          <div className="ac-toolbar">
            <button
              className="btn btn-primary"
              type="button"
              onClick={() =>
                motion && videoEngine?.hosted
                  ? setCloudReview(true)
                  : void create()
              }
              disabled={!canCreate}
            >
              {still
                ? 'Create JPEG thumbnail'
                : motion
                  ? videoEngine?.hosted
                    ? 'Review paid render'
                    : 'Generate scene'
                  : 'Render frame effects'}
            </button>
            {busy && (
              <span className="rs-busy" role="status">
                <StudioSpinner />
                {busy}
              </span>
            )}
          </div>
          {motion && !videoEngine?.ready && (
            <small className="cinema-quiet">
              Choose your scene and art direction now. Generation opens when the
              selected engine is ready.
            </small>
          )}
          {motion && videoEngine?.hosted && cloudReview && canCreate && (
            <CloudReview
              scope={
                'Send the selected ' +
                duration.toFixed(1) +
                ' seconds of muted footage and your scene direction to Higgsfield. The original sound is joined locally.'
              }
              seconds={billableSeconds}
              rate={videoEngine.price_per_second ?? 0.126}
              busy={!!busy}
              cancel={() => setCloudReview(false)}
              confirm={() => void create(true)}
            />
          )}
          {error && (
            <p className="ac-inline-error" role="alert">
              {error}
            </p>
          )}
        </div>
        <div className="cinema-right">
          {motion && (
            <CinemaEngine
              kind="motion"
              status={hardware}
              selected={videoModel}
              choose={setVideoModel}
              locked={!!busy}
            />
          )}
          <section className="ac-panel ac-form rs-preview">
            <div className="rs-preview-head">
              <h2>{motion ? 'Source frame' : 'Frame preview'}</h2>
              {!motion && source && preset !== 'original' && (
                <button
                  className="btn btn-ghost"
                  onClick={() => setShowOriginal((v) => !v)}
                >
                  {showOriginal ? 'Show style' : 'Show original'}
                </button>
              )}
            </div>
            <div className="rs-frame">
              {source && !imgError ? (
                <img
                  src={previewUrl}
                  onError={() => setImgError(true)}
                  alt={
                    motion || showOriginal
                      ? 'Original source frame'
                      : 'Selected frame effect'
                  }
                />
              ) : (
                <span>
                  {source
                    ? 'Preview unavailable at this time.'
                    : 'Choose a video to preview a frame.'}
                </span>
              )}
            </div>
            {source && (
              <label>
                Preview position · {stamp(start)}
                <input
                  type="range"
                  min={0}
                  max={maxFrame}
                  step={1 / (source.fps || 30)}
                  value={Math.min(start, maxFrame)}
                  onChange={(e) => setStart(Number(e.target.value))}
                />
              </label>
            )}
            {engine === 'comfy' && (
              <p className="rs-note">
                The preview shows the local effect. The finished render includes
                the neural pass.
              </p>
            )}
          </section>
        </div>
      </div>
      <section className="ac-panel ac-form" aria-label="Render history">
        <h2>
          {still
            ? 'Thumbnails'
            : motion
              ? 'Generated scenes'
              : 'Frame-effect renders'}
        </h2>
        {!history.length && (
          <p className="rs-note">
            {still
              ? 'Your thumbnails will appear here.'
              : 'Your rendered scenes will appear here.'}
          </p>
        )}
        {history.map((item) => {
          const url = base + '/renders/' + item.id + '/file'
          return (
            <article className="rs-result" key={item.id}>
              <div className="rs-result-body">
                <strong>{item.title}</strong>
                <small>
                  {presets.find((p) => p.id === item.preset)?.name ??
                    item.preset}{' '}
                  · {stamp(item.start)}
                  {!still && '–' + stamp(item.end)} · {item.state}
                </small>
                {working(item) && (
                  <div className="rs-progress" role="status">
                    <StudioSpinner />
                    <progress
                      aria-label="Render progress"
                      value={item.progress}
                      max="100"
                    />{' '}
                    {item.progress}%
                  </div>
                )}
                {item.error && <span className="rs-note">{item.error}</span>}
              </div>
              {motion &&
                item.model === 'higgsfield-kling-flash' &&
                ['failed', 'cancelled', 'interrupted'].includes(item.state) && (
                  <div className="cinema-motion-prompts">
                    {cloud?.ready ? (
                      <button
                        type="button"
                        className="btn btn-ghost"
                        disabled={!!resuming}
                        onClick={() => setResumeId(item.id)}
                      >
                        Review paid resume
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-ghost"
                        onClick={() => setVideoModel('higgsfield-kling-flash')}
                      >
                        Open Higgsfield setup
                      </button>
                    )}
                    {resumeId === item.id && cloud?.ready && (
                      <CloudReview
                        seconds={quote(item.end - item.start)}
                        rate={cloud.price_per_second ?? 0.126}
                        busy={!!resuming}
                        scope="Resume this render using its saved provider receipts. A failed shot may require another charge. The estimate covers the full range if every shot needs generating again."
                        cancel={() => setResumeId('')}
                        confirm={() => void resumeCloud(item.id)}
                      />
                    )}
                  </div>
                )}
              {working(item) && (
                <button
                  className="btn btn-ghost"
                  onClick={() =>
                    request(
                      base + '/renders/' + item.id + '/cancel',
                      'POST',
                    ).catch((e) => setError(message(e)))
                  }
                >
                  Cancel
                </button>
              )}
              {item.state === 'done' && (
                <div className="rs-actions">
                  {still ? (
                    <a href={url} target="_blank" rel="noreferrer">
                      <img loading="lazy" alt="Generated thumbnail" src={url} />
                    </a>
                  ) : (
                    <video
                      src={url}
                      controls
                      preload="metadata"
                      aria-label={'Rendered scene from ' + item.title}
                    />
                  )}
                  <a
                    className="btn btn-ghost"
                    href={url + '?download=true'}
                    download
                  >
                    Download {still ? 'JPEG' : 'MP4'}
                  </a>
                  {!still &&
                    (vault.includes(item.id) ? (
                      <Link className="btn btn-ghost" to="/library">
                        Open clip library
                      </Link>
                    ) : (
                      <button
                        className="btn btn-ghost"
                        disabled={saving === item.id}
                        onClick={() => void saveToVault(item.id)}
                      >
                        Save to clip library
                      </button>
                    ))}
                </div>
              )}
            </article>
          )
        })}
      </section>
    </div>
  )
}
