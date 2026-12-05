import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Source } from '../api'
import {
  CinemaEngine,
  CloudReview,
  useCinemaReadiness,
} from '../components/CinemaEngine'
import { StudioSpinner } from '../components/StudioSpinner'
import { request, useStudio } from '../studio'
import './cinema.css'

type Shot = {
  id: string
  index: number
  frames?: number
  start: number
  end: number
  prompt: string
  state: string
  seed: number
}
type Plan = {
  id: string
  title: string
  source_id: string
  source_title: string
  idea: string
  style: string
  aspect: string
  engine: string
  duration: number
  fps: number
  bpm: number | null
  state: string
  error: string
  progress: number
  revision: number
  shots: Shot[]
  remaining_shots?: number
  cloud_billable_seconds?: number
}
type Edit = {
  revision: number
  prompts: Record<string, string>
  engine: string
  title: string
}
const looks = [
  ['realism', 'Cinematic realism'],
  ['paper', 'Cut-paper animation'],
  ['clay', 'Claymation'],
  ['cel', '2D cel animation'],
  ['anime', 'Anime'],
  ['comic', 'Comic-book animation'],
]
const time = (s: number) =>
  Math.floor(s / 60) + ':' + (Math.floor(s) % 60).toString().padStart(2, '0')
const active = (p?: Plan) =>
  !!p && (p.state === 'queued' || p.state === 'running')
const textError = (e: unknown) =>
  e instanceof Error ? e.message : 'The request could not be completed.'

export function MusicVideoStudio() {
  const { profile } = useStudio()
  return profile ? (
    <MusicWorkspace key={profile.id} pid={profile.id} />
  ) : (
    <p role="status">Loading artist profile…</p>
  )
}
function MusicWorkspace({ pid }: { pid: string }) {
  const path = '/api/studio/profiles/' + pid + '/music-videos'
  const [catalog, setCatalog] = useState<Source[]>([]),
    [rows, setRows] = useState<Plan[]>([]),
    [selected, setSelected] = useState('')
  const [inVault, setInVault] = useState<string[]>([])
  const [drafts, setDrafts] = useState<Record<string, Edit>>({})
  const [track, setTrack] = useState(''),
    [title, setTitle] = useState(''),
    [idea, setIdea] = useState(''),
    [style, setStyle] = useState('clay')
  const [aspect, setAspect] = useState('16:9'),
    [newEngine, setNewEngine] = useState('wan21_t2v_1_3b')
  const [working, setWorking] = useState(''),
    [error, setError] = useState(''),
    [notice, setNotice] = useState('')
  const [confirm, setConfirm] = useState(''),
    [shotPage, setShotPage] = useState(0)
  const input = useRef<HTMLInputElement>(null),
    current = rows.find((r) => r.id === selected),
    edits = current ? drafts[current.id] : undefined
  const engine = edits?.engine || current?.engine || newEngine
  const gpu = useCinemaReadiness()
  const chosen = gpu.data?.engines.find(
    (m) => m.kind === 'music' && m.id === engine,
  )
  const selectedSource = catalog.find((s) => s.id === track)
  const isRendering = active(current)
  const disabled = !!working || isRendering
  const busyId = useRef(0)
  const hasJobs = rows.some(active)
  useEffect(() => {
    let live = true
    Promise.all([api.listSources(), request<Plan[]>(path)])
      .then(([sources, projects]) => {
        if (live) {
          setCatalog(sources.filter((s) => s.has_audio))
          setRows(projects)
        }
      })
      .catch((e) => {
        if (live) setError(textError(e))
      })
    return () => {
      live = false
      busyId.current++
    }
  }, [path])
  useEffect(() => {
    if (!hasJobs) return
    let live = true
    let timer: number | undefined
    async function poll() {
      try {
        const list = await request<Plan[]>(path)
        if (live) setRows(list)
      } catch (e) {
        if (live) setError(textError(e))
      }
      if (live) timer = window.setTimeout(poll, 1800)
    }
    timer = window.setTimeout(poll, 1800)
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [path, hasJobs])
  function select(id: string) {
    setSelected(id)
    setShotPage(0)
    setError('')
    setNotice('')
    setConfirm('')
  }
  function updateRow(p: Plan) {
    setRows((old) => [p, ...old.filter((x) => x.id !== p.id)])
  }
  async function run(label: string, action: () => Promise<void>) {
    const token = ++busyId.current
    setWorking(label)
    setError('')
    setNotice('')
    try {
      await action()
    } catch (e) {
      if (busyId.current === token) setError(textError(e))
    } finally {
      if (busyId.current === token) setWorking('')
    }
  }
  function selectTrack(id: string) {
    setTrack(id)
    const source = catalog.find((s) => s.id === id)
    if (!title.trim() && source) setTitle(source.title)
  }
  async function upload(file?: File) {
    if (!file) return
    await run('Importing track…', async () => {
      const source = await api.uploadSource(file)
      if (!source.has_audio)
        throw new Error('Choose a file with an audio track.')
      setCatalog((old) => [source, ...old.filter((s) => s.id !== source.id)])
      setTrack(source.id)
      if (!title.trim()) setTitle(source.title)
    })
    if (input.current) input.current.value = ''
  }
  function edit(p: Plan, fn: (e: Edit) => Edit) {
    setConfirm('')
    setDrafts((old) => ({
      ...old,
      [p.id]: fn(
        old[p.id] || {
          revision: p.revision,
          prompts: {},
          engine: p.engine,
          title: p.title,
        },
      ),
    }))
  }
  function clearEdit(id: string) {
    setDrafts((old) => {
      const next = { ...old }
      delete next[id]
      return next
    })
  }
  function chooseEngine(id: string) {
    if (current) edit(current, (e) => ({ ...e, engine: id }))
    else setNewEngine(id)
  }
  const maxPage = Math.max(0, Math.ceil((current?.shots.length || 0) / 8) - 1)
  const page = Math.min(maxPage, shotPage)
  async function create() {
    await run('Finding beats and planning shots…', async () => {
      const p = await request<Plan>(path, 'POST', {
        source_id: track,
        title: title.trim() || selectedSource?.title,
        idea: idea.trim(),
        style,
        aspect,
        engine: newEngine,
      })
      updateRow(p)
      select(p.id)
      setNotice('Storyboard saved. Review the shot prompts below.')
    })
  }
  async function save() {
    if (!edits || !current) return
    await run('Saving storyboard…', async () => {
      const p = await request<Plan>(path + '/' + current.id, 'PATCH', {
        revision: edits.revision,
        title: edits.title.trim(),
        engine: edits.engine,
        shots: Object.entries(edits.prompts).map(([id, prompt]) => ({
          id,
          prompt: prompt.trim(),
        })),
      })
      updateRow(p)
      clearEdit(p.id)
      setNotice('Storyboard saved.')
    })
  }
  const remaining =
    current?.remaining_shots ??
    current?.shots.filter((s) => s.state !== 'done').length ??
    0
  const shotSeconds = (s: Shot) =>
    Math.max(
      3,
      Math.ceil(
        s.frames !== undefined && current?.fps
          ? s.frames / current.fps
          : Math.round((s.end - s.start) * 1e6) / 1e6,
      ),
    )
  const seconds =
    current?.cloud_billable_seconds ??
    current?.shots
      .filter((s) => s.state !== 'done')
      .reduce((sum, s) => sum + shotSeconds(s), 0) ??
    0
  const invoiceKey = current?.id + '/' + current?.revision + '/' + engine
  async function render(shot?: Shot, cloud = false) {
    if (!current || edits || working || active(current)) return
    const localAssembly = !shot && remaining === 0
    if (
      !localAssembly &&
      (gpu.checking || !chosen?.ready || Boolean(chosen.hosted) !== cloud)
    )
      return
    const project = current
    await run(
      localAssembly ? 'Assembling music video…' : 'Starting render…',
      async () => {
        const p = await request<Plan>(
          path + '/' + project.id + '/render',
          'POST',
          {
            revision: project.revision,
            ...(shot ? { shot_id: shot.id } : {}),
            ...(cloud ? { cloud_confirmed: true } : {}),
          },
        )
        setConfirm('')
        updateRow(p)
      },
    )
  }
  function pressGenerate(shot?: Shot) {
    if (chosen?.hosted && (shot || remaining))
      setConfirm(invoiceKey + '/' + (shot?.id || 'all'))
    else void render(shot)
  }
  return (
    <div className="music-hub studio-page">
      <div className="cinema-grid">
        <section className="ac-panel ac-form cinema-card">
          <div className="cinema-head">
            <h2>{current ? 'Music video project' : 'Plan a music video'}</h2>
            {!!current && (
              <button
                type="button"
                className="btn btn-ghost"
                disabled={!!working}
                onClick={() => select('')}
              >
                New music video
              </button>
            )}
          </div>
          {!!rows.length && (
            <label>
              Saved storyboards
              <select
                value={selected}
                disabled={!!working}
                onChange={(e) => select(e.target.value)}
              >
                <option value="">New storyboard</option>
                {rows.map((p) => (
                  <option value={p.id} key={p.id}>
                    {p.title} · {p.state}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!current ? (
            <>
              <label>
                Song
                <select
                  value={track}
                  disabled={!!working}
                  onChange={(e) => selectTrack(e.target.value)}
                >
                  <option value="">Choose an imported recording</option>
                  {catalog.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title} · {time(s.duration_s)}
                    </option>
                  ))}
                </select>
              </label>
              <div>
                <input
                  ref={input}
                  className="rs-hidden"
                  type="file"
                  accept="audio/*,video/*,.flac,.wav,.m4a,.mp3,.aif,.aiff,.mov,.mkv"
                  onChange={(e) => void upload(e.target.files?.[0])}
                />
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={!!working}
                  onClick={() => input.current?.click()}
                >
                  Upload a song
                </button>
              </div>
              <label>
                Project title
                <input
                  maxLength={160}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Music video title"
                />
              </label>
              <div className="ac-form-row">
                <label>
                  Visual style
                  <select
                    value={style}
                    onChange={(e) => setStyle(e.target.value)}
                  >
                    {looks.map(([id, title]) => (
                      <option key={id} value={id}>
                        {title}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Frame
                  <select
                    value={aspect}
                    onChange={(e) => setAspect(e.target.value)}
                  >
                    <option>16:9</option>
                    <option>9:16</option>
                    <option>1:1</option>
                  </select>
                </label>
              </div>
              <label>
                Video concept
                <textarea
                  maxLength={2500}
                  disabled={!!working}
                  rows={3}
                  value={idea}
                  onChange={(e) => setIdea(e.target.value)}
                  aria-describedby="cinema-idea-help"
                  placeholder="A clay performer crosses a miniature city at dusk."
                />
              </label>
              <small id="cinema-idea-help" className="cinema-quiet">
                Use the first line for the overall look. Add one story beat per
                line to place them in order through the song.
              </small>
              <div className="cinema-cta">
                <button
                  className="btn btn-primary"
                  type="button"
                  disabled={!!working || !track || !idea.trim()}
                  onClick={() => void create()}
                >
                  Create storyboard
                </button>
                <small>
                  Beat analysis and shot planning run on this computer. You can
                  prepare the whole song before setting up a render engine.
                </small>
              </div>
            </>
          ) : (
            <>
              <label>
                Project title
                <input
                  maxLength={160}
                  value={edits?.title ?? current.title}
                  disabled={disabled}
                  onChange={(e) =>
                    edit(current, (d) => ({ ...d, title: e.target.value }))
                  }
                />
              </label>
              <p className="music-plan-summary">
                {current.source_title} · {time(current.duration)} ·{' '}
                {current.shots.length} shots
                {current.bpm ? ' · ' + Math.round(current.bpm) + ' BPM' : ''} ·{' '}
                {current.aspect}
              </p>
              <p>{current.idea}</p>
              <small className="cinema-quiet">
                {looks.find(([id]) => id === current.style)?.[1] ||
                  current.style}
              </small>
              {isRendering && (
                <div className="music-progress" role="status">
                  <StudioSpinner />
                  <progress
                    max={100}
                    value={current.progress}
                    aria-label="Music video render"
                  />
                  <span>{Math.round(current.progress)}%</span>
                </div>
              )}
              {!!current.error && (
                <p className="ac-inline-error" role="alert">
                  {current.error}
                </p>
              )}
              <div className="ac-toolbar">
                {edits ? (
                  <>
                    <button
                      className="btn btn-primary"
                      type="button"
                      disabled={
                        disabled ||
                        !edits.title.trim() ||
                        Object.values(edits.prompts).some((s) => !s.trim())
                      }
                      onClick={() => void save()}
                    >
                      Save storyboard
                    </button>
                    <button
                      className="btn btn-ghost"
                      disabled={disabled}
                      type="button"
                      onClick={() => clearEdit(current.id)}
                    >
                      Discard unsaved edits
                    </button>
                  </>
                ) : isRendering ? (
                  <button
                    className="btn btn-ghost"
                    disabled={!!working}
                    type="button"
                    onClick={() =>
                      void run('Cancelling render…', async () =>
                        updateRow(
                          await request<Plan>(
                            path + '/' + current.id + '/cancel',
                            'POST',
                          ),
                        ),
                      )
                    }
                  >
                    Cancel render
                  </button>
                ) : (
                  current.state !== 'done' && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={
                        !!working ||
                        (remaining > 0 && (gpu.checking || !chosen?.ready))
                      }
                      onClick={() => pressGenerate()}
                    >
                      {remaining === 0
                        ? 'Assemble music video'
                        : chosen?.hosted
                          ? 'Review paid render'
                          : current.shots.some((s) => s.state === 'done')
                            ? 'Resume remaining shots'
                            : 'Generate music video'}
                    </button>
                  )
                )}
              </div>
              {!!edits && (
                <small className="cinema-quiet">
                  Save your changes before generating. Edited shots will need a
                  new render.
                </small>
              )}
              {!edits &&
                !isRendering &&
                current.state !== 'done' &&
                remaining > 0 &&
                !chosen?.ready && (
                  <small className="cinema-quiet">
                    Your storyboard is ready to edit. Complete the render engine
                    setup to generate its shots.
                  </small>
                )}
              {chosen?.hosted &&
                confirm === invoiceKey + '/all' &&
                !edits &&
                chosen.ready && (
                  <CloudReview
                    scope={
                      'Send the descriptions for ' +
                      remaining +
                      ' remaining ' +
                      (remaining === 1 ? 'shot' : 'shots') +
                      ' to Higgsfield. Your song stays on this computer for the final edit.'
                    }
                    seconds={seconds}
                    rate={chosen.price_per_second ?? 0.094}
                    busy={!!working || gpu.checking}
                    cancel={() => setConfirm('')}
                    confirm={() => void render(undefined, true)}
                  />
                )}
              {current.state === 'done' && (
                <>
                  <video
                    className="music-playback"
                    controls
                    preload="metadata"
                    src={
                      path + '/' + current.id + '/file?rev=' + current.revision
                    }
                    aria-label="Finished music video"
                  />
                  <div className="ac-toolbar">
                    <a
                      className="btn btn-ghost"
                      href={path + '/' + current.id + '/file?download=true'}
                      download
                    >
                      Download music video
                    </a>
                    {inVault.includes(current.id + '/' + current.revision) ? (
                      <Link className="btn btn-ghost" to="/library">
                        Open clip library
                      </Link>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-ghost"
                        disabled={disabled}
                        onClick={() =>
                          void run('Saving to the clip library…', async () => {
                            await request(
                              path + '/' + current.id + '/vault',
                              'POST',
                            )
                            setInVault((old) => [
                              ...old,
                              current.id + '/' + current.revision,
                            ])
                            setNotice('Saved to the clip library.')
                          })
                        }
                      >
                        Save to clip library
                      </button>
                    )}
                  </div>
                </>
              )}
            </>
          )}
          {working && (
            <span className="rs-busy" role="status">
              <StudioSpinner />
              {working}
            </span>
          )}
          {error && (
            <p className="ac-inline-error" role="alert">
              {error}
            </p>
          )}
          {notice && <p role="status">{notice}</p>}
        </section>
        <CinemaEngine
          kind="music"
          selected={engine}
          choose={chooseEngine}
          status={gpu}
          locked={disabled}
        />
      </div>
      {current && (
        <section className="ac-panel ac-form cinema-card">
          <div className="cinema-head">
            <h2>Shot list</h2>
            <span>{current.shots.length} shots</span>
          </div>
          <div className="music-shot-list">
            {current.shots.slice(page * 8, page * 8 + 8).map((s) => (
              <article key={s.id} className="music-shot">
                <div className="cinema-head">
                  <h3>Shot {s.index}</h3>
                  <small>
                    {time(s.start)} – {time(s.end)} ·{' '}
                    {(s.end - s.start).toFixed(1)} s · {s.state}
                  </small>
                </div>
                <label>
                  Shot prompt
                  <textarea
                    rows={2}
                    maxLength={5200}
                    value={edits?.prompts[s.id] ?? s.prompt}
                    disabled={disabled}
                    onChange={(e) =>
                      edit(current, (d) => ({
                        ...d,
                        prompts: { ...d.prompts, [s.id]: e.target.value },
                      }))
                    }
                  />
                </label>
                {s.state !== 'done' && (
                  <div>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={
                        disabled || !!edits || gpu.checking || !chosen?.ready
                      }
                      onClick={() => pressGenerate(s)}
                    >
                      {chosen?.hosted
                        ? 'Review paid shot'
                        : 'Generate this shot'}
                    </button>
                  </div>
                )}
                {!edits &&
                  s.state !== 'done' &&
                  chosen?.hosted &&
                  chosen.ready &&
                  confirm === invoiceKey + '/' + s.id && (
                    <CloudReview
                      scope={
                        'Send the description for shot ' +
                        s.index +
                        ' to Higgsfield. The rendered shot will be saved for the final edit.'
                      }
                      seconds={shotSeconds(s)}
                      rate={chosen.price_per_second ?? 0.094}
                      busy={!!working || gpu.checking}
                      cancel={() => setConfirm('')}
                      confirm={() => void render(s, true)}
                    />
                  )}
                {s.state === 'done' && (
                  <>
                    <video
                      controls
                      preload="none"
                      aria-label={'Preview shot ' + s.index}
                      src={
                        path +
                        '/' +
                        current.id +
                        '/shots/' +
                        s.id +
                        '/file?rev=' +
                        current.revision
                      }
                    />
                    <div>
                      <a
                        className="btn btn-quiet"
                        href={
                          path + '/' + current.id + '/shots/' + s.id + '/file'
                        }
                        download={'shot-' + s.index + '.mp4'}
                      >
                        Download shot
                      </a>
                    </div>
                  </>
                )}
              </article>
            ))}
          </div>
          {maxPage > 0 && (
            <div className="cinema-actions">
              <button
                type="button"
                className="btn btn-ghost"
                disabled={!page}
                onClick={() => setShotPage(page - 1)}
              >
                Previous shots
              </button>
              <span>
                Page {page + 1} of {maxPage + 1}
              </span>
              <button
                type="button"
                className="btn btn-ghost"
                disabled={page >= maxPage}
                onClick={() => setShotPage(page + 1)}
              >
                Next shots
              </button>
            </div>
          )}
        </section>
      )}
    </div>
  )
}
