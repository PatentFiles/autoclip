import { useEffect, useRef, useState, type ChangeEvent } from 'react'
import { Link } from 'react-router-dom'
import { request, useStudio } from '../studio'
import { SponsorPanel } from './SponsorPanel'
import { PodcastProduction, type ProductionMix } from '../components/PodcastProduction'
import './podcast-studio.css'

type Recording = {
  id: string; name: string; duration: number; width: number; audio_count: number
}
type Routing = { id: string; role: string; offset: number | null; stream: number }
type Edit = {
  production?: ProductionMix | null
  title: string; main: string; tracks: Routing[]; remove_silence: boolean;
  threshold_db: number; min_silence: number; padding: number; rotate_shared: boolean; angle_seconds: number
}
type Episode = {
  id: string; title: string; tracks: Recording[]; settings: Edit | null
  status: 'draft' | 'queued' | 'running' | 'failed' | 'done'
  progress: number; phase: string; error: string
  result: { kind?: 'video' | 'audio'; source_id: string; duration: number; removed: number; shots: number; angles: number } | null
}
const accept = '.mp4,.m4v,.mov,.mkv,.webm,.avi,.mts,.m2ts,.wav,.mp3,.m4a,.aac,.aif,.aiff,.flac,.opus,.ogg'
function duration(s: number) {
  const seconds = Math.round(s)
  return [Math.floor(seconds / 60), String(seconds % 60).padStart(2, '0')].join(':')
}
function defaults(ep: Episode, old?: Edit) {
  const prior = old || ep.settings
  const cameras = ep.tracks.filter(t => t.width)
  const anchors = cameras.length ? cameras : ep.tracks
  const main = anchors.some(t => t.id === prior?.main) ? prior!.main : anchors[0]?.id || ''
  const firstAudio = ep.tracks.find(t => !t.width && t.audio_count) || ep.tracks.find(t => t.audio_count)
  const activeRoles = prior?.tracks.some(r => r.role !== 'off' && ep.tracks.some(t => t.id === r.id)) || false
  return {
    production: prior?.production ?? null,
    title: prior?.title || ep.title, main, remove_silence: prior?.remove_silence ?? true,
    rotate_shared: prior?.rotate_shared ?? false, angle_seconds: prior?.angle_seconds ?? 16,
    threshold_db: prior?.threshold_db ?? -40, min_silence: prior?.min_silence ?? .85, padding: prior?.padding ?? .14,
    tracks: ep.tracks.map(t => prior?.tracks.find(r => r.id === t.id) ||
      { id: t.id, role: !activeRoles && t.id === firstAudio?.id ? 'shared' : 'off', stream: 0, offset: null }),
  }
}
function describe(e: unknown) { return e instanceof Error ? e.message : 'This action could not be completed.' }
function upload(url: string, file: File, progress: (n: number) => void) {
  return new Promise<Episode>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', url)
    xhr.responseType = 'json'
    xhr.upload.onprogress = e => { if (e.lengthComputable) progress(Math.round(e.loaded / e.total * 100)) }
    xhr.onload = () => xhr.status >= 200 && xhr.status < 300 ? resolve(xhr.response) :
      reject(new Error(xhr.response?.detail || 'Could not add ' + file.name))
    xhr.onerror = () => reject(new Error('Connection lost while adding ' + file.name))
    const form = new FormData()
    form.append('file', file)
    xhr.send(form)
  })
}

function ActivityWave() {
  return <svg className="pod-wave" aria-hidden="true" viewBox="0 0 28 22" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round">
    <path d="M3 8v6" /><path d="M8.5 4v14" /><path d="M14 2v18" /><path d="M19.5 6v10" /><path d="M25 9v4" />
  </svg>
}

export function PodcastStudio() {
  const { profile } = useStudio()
  return profile ? <Episodes key={profile.id} profileId={profile.id} /> : <p>Loading artist profile…</p>
}
function Episodes({ profileId }: { profileId: string }) {
  const base = '/api/studio/profiles/' + encodeURIComponent(profileId) + '/podcasts'
  const [rows, setRows] = useState<Episode[]>([])
  const [current, setCurrent] = useState<Episode | null>(null)
  const [edit, setEdit] = useState<Edit | null>(null)
  const [title, setTitle] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [sponsorBusy, setSponsorBusy] = useState(false)
  const [action, setAction] = useState('')
  const lock = useRef(false)
  const live = useRef(true)
  const picker = useRef<HTMLInputElement>(null)
  const rendering = current?.status === 'queued' || current?.status === 'running'
  const isBusy = Boolean(action) || rendering
  const cameras = current?.tracks.filter(t => t.width) || []
  function remember(ep: Episode) {
    if (!live.current) return
    setRows(old => [ep, ...old.filter(r => r.id !== ep.id)])
    setCurrent(ep)
  }
  function open(ep: Episode) {
    setCurrent(ep); setEdit(defaults(ep)); setError('')
  }
  useEffect(() => {
    live.current = true
    let active = true
    request<Episode[]>(base).then(data => { if (active) { setRows(data); if (data.length) open(data[0]) } })
      .catch(e => { if (active) setError(describe(e)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false; live.current = false }
  }, [base])
  useEffect(() => {
    if (!rendering || !current) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    async function tick() {
      try {
        const ep = await request<Episode>(base + '/' + current!.id)
        if (active) { remember(ep); setError('') }
      } catch (e) { if (active) setError(describe(e)) }
      if (active) timer = setTimeout(tick, 1600)
    }
    timer = setTimeout(tick, 900)
    return () => { active = false; clearTimeout(timer) }
  }, [base, current?.id, rendering])
  async function perform(label: string, work: () => Promise<void>) {
    if (lock.current) return
    lock.current = true; setAction(label); setError('')
    try { await work() } catch (e) { if (live.current) setError(describe(e)) }
    finally { lock.current = false; if (live.current) setAction('') }
  }
  async function create() {
    await perform('Creating episode', async () => {
      const ep = await request<Episode>(base, 'POST', { title: title.trim() || 'Untitled episode' })
      remember(ep)
      if (live.current) { setEdit(defaults(ep)); setTitle('') }
    })
  }
  async function add(e: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.currentTarget.files || [])
    e.currentTarget.value = ''
    if (!files.length || !current) return
    await perform('Adding recordings', async () => {
      let ep = current
      for (const [i, file] of files.entries()) {
        if (!live.current) break
        const label = (pct: number) => { if (live.current) setAction('Adding ' + (i + 1) + ' of ' + files.length + ' · ' + pct + '%') }
        label(0)
        ep = await upload(base + '/' + current.id + '/tracks', file, label)
        remember(ep)
        if (live.current) setEdit(old => defaults(ep, old ?? undefined))
      }
    })
  }
  async function remove(track: Recording) {
    if (!current) return
    await perform('Removing recording', async () => {
      const ep = await request<Episode>(base + '/' + current.id + '/tracks/' + track.id, 'DELETE')
      remember(ep); if (live.current) setEdit(defaults(ep, edit || undefined))
    })
  }
  function route(id: string, patch: Partial<Routing>) {
    setEdit(old => {
      if (!old) return old
      return { ...old, tracks: old.tracks.map(t => {
        if (t.id === id) return { ...t, ...patch }
        if (patch.role === 'shared' || (patch.role && patch.role !== 'off' && t.role === 'shared')) return { ...t, role: 'off' }
        return t
      }) }
    })
  }
  const exported = current?.status === 'done' && current.result
  const fileBase = current ? base + '/' + current.id + '/files/' : ''
  return <div className="pod-studio">
    <section className="pod-session">
      <div><h2>Podcast sessions</h2><p>Assemble a full episode from camera recordings or audio tracks.</p></div>
      <div className="pod-bar">
        {rows.length > 0 && <label>Saved episode<select disabled={Boolean(action)} value={current?.id || ''} onChange={e => open(rows.find(r => r.id === e.target.value)!)}>
          {rows.map(r => <option key={r.id} value={r.id}>{r.title} · {r.status}</option>)}
        </select></label>}
        <label>New episode name<input disabled={Boolean(action)} value={title} placeholder="Episode title" maxLength={150} onChange={e => setTitle(e.target.value)} /></label>
        <button className="pod-button" disabled={loading || Boolean(action)} onClick={create}>Create episode</button>
      </div>
    </section>
    <PodcastProduction profileId={profileId} episodeId={current?.id} editable={Boolean(current && edit && !rendering && !exported && !action)}
      mix={edit?.production} change={production=>setEdit(old=>old ? {...old, production} : old)} />
    {error && <p role="alert" className="pod-error">{error}</p>}
    {current && edit && <section className="pod-session">
      <header className="pod-section-head"><div><h2>{current.title}</h2><p>{current.tracks.length} recording{current.tracks.length === 1 ? '' : 's'}</p></div>
        {!exported && <button className="pod-button" disabled={isBusy} onClick={() => picker.current?.click()}>Add recordings</button>}
        <input hidden ref={picker} type="file" accept={accept} multiple onChange={add} />
      </header>
      {action && <p role="status" className="pod-status"><ActivityWave />{action}</p>}
      {exported ? <>
        {exported.kind === 'audio' ? <audio controls aria-label="Finished audio episode" preload="metadata" src={fileBase + 'video'} /> :
          <video className="pod-preview" aria-label="Finished podcast episode" controls preload="metadata" src={fileBase + 'video'} />}
        <p>{duration(exported.duration)} finished · {duration(exported.removed)} removed{exported.angles > 0 && ' · ' + exported.angles + ' camera angle' + (exported.angles === 1 ? '' : 's') + ' used'}</p>
        <div className="pod-actions"><a className="pod-button primary" href={fileBase + 'video?download=true'} download>Download episode</a>
          <Link className="pod-button" to={'/new?source=' + encodeURIComponent(exported.source_id)} state={{ driveProfileId: profileId }}>Create podcast shorts</Link>
          <a className="pod-button" href={fileBase + 'timeline?download=true'} download>Download edit timeline</a></div>
        <p className="pod-hint">Shorts use the edited dialogue before music and channel idents. The edit timeline links to media on this computer.</p>
      </> : <>
        {current.error && <p role="alert" className="pod-error">{current.error}</p>}
        {rendering && <div role="status"><p className="pod-status"><ActivityWave />{current.phase} · {Math.round(current.progress * 100)}%</p><progress max={1} value={current.progress} /></div>}
        {!current.tracks.length ? <div className="pod-empty"><strong>Add your camera and microphone files</strong><p>For video, include the camera that covers the whole episode. Scratch audio helps align additional angles. For audio-only episodes, add your microphone recordings.</p></div> : <>
          <fieldset disabled={isBusy} className="pod-fields">
            <div className="pod-bar"><label>Episode title<input value={edit.title} maxLength={150} onChange={e => setEdit({ ...edit, title: e.target.value })} /></label>
              <label>{cameras.length ? 'Primary camera' : 'Primary recording'}<select value={edit.main} onChange={e => setEdit({ ...edit, main: e.target.value })}><option value="" disabled>Select a recording</option>
                {(cameras.length ? cameras : current.tracks).map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label></div>
            <p className="pod-hint">{cameras.length ? 'The primary camera sets the episode start and end. Use a shared mic for the room, or assign each speaker’s mic to their camera for speaker-based switching.' : 'The primary recording sets the episode start and end. Choose a shared mix, or mark each isolated microphone as a separate voice.'}</p>
            <div className="pod-recordings">{current.tracks.map(t => {
              const routing = edit.tracks.find(r => r.id === t.id)
              if (!routing) return null
              return <div className="pod-recording" key={t.id}>
                <div className="pod-file"><strong title={t.name}>{t.name}</strong><small>{t.width ? 'Camera' : 'Audio'} · {duration(t.duration)}</small></div>
                <label>Microphone<select aria-label={'Microphone for ' + t.name} value={routing.role} disabled={!t.audio_count} onChange={e => route(t.id, { role: e.target.value })}>
                  <option value="off">{t.audio_count ? 'Sync only' : 'No audio'}</option><option value="shared">Shared mix</option>
                  {!cameras.length && <option value="voice">Separate voice</option>}
                  {cameras.map(c => <option value={c.id} key={c.id}>Speaker on {c.name}</option>)}</select></label>
                {t.audio_count > 1 && <label>Audio stream<select value={routing.stream} onChange={e => route(t.id, { stream: Number(e.target.value) })}>
                  {Array.from({ length: t.audio_count }, (_, i) => <option key={i} value={i}>Stream {i + 1}</option>)}</select></label>}
                <label>Start offset (s)<input aria-label={'Start offset for ' + t.name} key={t.id + '-' + (edit.main === t.id)} type="number" step=".01" min="-86400" max="86400"
                  disabled={edit.main === t.id} placeholder={edit.main === t.id ? '0 · primary' : 'Auto-sync'} value={edit.main === t.id ? '' : routing.offset ?? ''}
                  onChange={e => route(t.id, { offset: e.target.value === '' ? null : Number(e.target.value) })} /></label>
                <button type="button" className="pod-remove" aria-label={'Remove ' + t.name} onClick={() => remove(t)}>Remove</button>
              </div>
            })}</div>
            <p className="pod-hint">A positive offset means the recording started later than the primary recording. Enter 0 for synchronized recordings. Multi-stream files can be added once per microphone.</p>
            {cameras.length > 1 && edit.tracks.some(t => t.role === 'shared') && <div className="pod-bar">
              <label>Camera cuts with a shared mic<select value={edit.rotate_shared ? 'rotate' : 'lead'} onChange={e => setEdit({ ...edit, rotate_shared: e.target.value === 'rotate' })}>
                <option value="lead">Hold primary camera</option><option value="rotate">Rotate camera angles</option>
              </select></label>
              {edit.rotate_shared && <label>Seconds per angle<input type="number" min={2} max={180} step=".5" value={edit.angle_seconds} onChange={e => setEdit({ ...edit, angle_seconds: Number(e.target.value) })} /></label>}
            </div>}
            {current.tracks.filter(t => t.id === edit.main).map(t =>
              <SponsorPanel key={current.id + '/' + t.id} url={base + '/' + current.id + '/sponsors/' + t.id}
                video={!!t.width} audio={edit.tracks.some(r => r.role !== 'off')} mix={edit.tracks} duration={t.duration} disabled={!!isBusy} onBusy={setSponsorBusy} />)}
            <label className="pod-check"><input type="checkbox" checked={edit.remove_silence} onChange={e => setEdit({ ...edit, remove_silence: e.target.checked })} /> Remove long silences</label>
            {edit.remove_silence && <details><summary>Silence settings</summary><div className="pod-bar">
              {([['threshold_db', 'Threshold (dBFS)', -80, -10, 1], ['min_silence', 'Minimum silence (s)', .1, 30, .05], ['padding', 'Speech padding (s)', 0, 3, .01]] as const).map(([key, label, min, max, step]) =>
                <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={edit[key]} onChange={e => setEdit({ ...edit, [key]: Number(e.target.value) })} /></label>)}</div></details>}
            <div className="pod-actions"><button className="pod-button primary" disabled={sponsorBusy || !edit.main || !edit.title.trim() || edit.tracks.every(t => t.role === 'off')} onClick={() => perform('Starting render', async () => {
              const ep = await request<Episode>(base + '/' + current.id + '/render', 'POST', edit)
              remember(ep)
            })}>{current.status === 'failed' ? 'Retry episode render' : 'Render episode'}</button></div>
          </fieldset>
        </>}
      </>}
    </section>}
  </div>
}
