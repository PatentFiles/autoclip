import { useEffect, useRef, useState } from 'react'
import { request } from '../studio'
import './sponsor-panel.css'

type Marker = { label: string; start: number; end: number }
type Cue = { cue: string; start: number; end: number | null }
type Protection = { ranges: Marker[]; revision: number; dismissed?: number[]; scan: { status: string; suggestions: Cue[]; error?: string; review_audio?: boolean } }
type MixTrack = { id: string; role: string; offset: number | null; stream: number }
type Props = { mix: MixTrack[]; url: string; video: boolean; audio: boolean; duration: number; disabled: boolean; onBusy: (busy: boolean) => void }
const num = (t: number) => String(Math.round(t * 1000) / 1000)
function stamp(t: number) {
  const m = Math.floor(t / 60)
  return m + ':' + (t - m * 60).toFixed(2).padStart(5, '0')
}
function seconds(value: string) {
  if (!/^(?:\d+:){0,2}\d+(?:\.\d+)?$/.test(value.trim())) return NaN
  return value.trim().split(':').reduce((a, b) => 60 * a + Number(b), 0)
}
function message(e: unknown) { return e instanceof Error ? e.message : 'Could not update sponsor protection.' }

export function SponsorPanel({ url, video, audio, duration, disabled, onBusy, mix }: Props) {
  const media = useRef<HTMLMediaElement | null>(null)
  const dialogue = useRef<HTMLAudioElement | null>(null)
  const playhead = useRef<'picture'|'dialogue'>('picture')
  const [info, setInfo] = useState<Protection | null>(null)
  const [start, setStart] = useState(''), [end, setEnd] = useState(''), [label, setLabel] = useState('')
  const [editing, setEditing] = useState<number | null>(null), [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const scan = info?.scan.status
  useEffect(() => {
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const refresh = () => { request<Protection>(url).then(data => {
      if (!live) return
      setInfo(data)
      if (data.scan.status === 'scanning') timer = setTimeout(refresh, 2000)
    }).catch(e => { if (live) { setError(message(e)); if (scan === 'scanning') timer = setTimeout(refresh, 3500) } }) }
    refresh()
    return () => { live = false; clearTimeout(timer) }
  }, [url, scan])
  const locked = busy || disabled || !info || scan === 'scanning'
  const pending = info?.scan.suggestions.filter(c => !info.dismissed?.includes(c.start) &&
    !info.ranges.some(r => r.start <= c.start && c.start < r.end)) || []
  const dirty = !!(start || end || label || editing !== null)
  const needsReview = pending.length > 0
  useEffect(() => {
    onBusy(busy || dirty || scan === 'scanning' || needsReview)
    return () => onBusy(false)
  }, [onBusy, busy, dirty, scan, needsReview])
  function clear() { setStart(''); setEnd(''); setLabel(''); setEditing(null) }
  function seek(t: number) {
    for (const el of [media.current, dialogue.current]) if (el) el.currentTime = t
  }
  function currentTime() {
    return (playhead.current === 'dialogue' ? dialogue.current : media.current)?.currentTime || 0
  }
  async function save(ranges: Marker[], dismissed = info?.dismissed || []) {
    if (!info || locked) return
    setBusy(true); setError('')
    try { setInfo(await request<Protection>(url, 'PUT', { ranges, revision: info.revision, dismissed })); clear() }
    catch(e) { setError(message(e)) }
    finally { setBusy(false) }
  }
  function add() {
    if (!info) return
    const a = seconds(start), b = seconds(end)
    if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a || a < 0 || b > duration + 1e-6) {
      setError('Enter a start and a later end within the primary recording. Use seconds or minutes:seconds.'); return
    }
    const ranges = info.ranges.filter((_, i) => i !== editing)
    if (ranges.some(r => a < r.end && r.start < b)) { setError('This read overlaps another protected read. Edit the existing range.'); return }
    void save([...ranges, { label: label.trim() || 'Sponsor read', start: a, end: b }])
  }
  async function runScan() {
    setBusy(true); setError('')
    try { setInfo(await request<Protection>(url + '/scan', 'POST', { tracks: mix })) } catch(e) { setError(message(e)) } finally { setBusy(false) }
  }
  return <details className="sponsor-panel"><summary>Sponsor protection{info?.ranges.length ? ' · ' + info.ranges.length + ' protected' : ''}</summary>
    <p className="pod-hint">Mark the complete read on the primary recording, including any product shots and pauses. The episode keeps that camera and audio through the read. A short that touches it must include the whole read or skip it. Sponsor shorts retain the full picture so edge-placed logos stay visible.</p>
    {video ? <video ref={el => { media.current = el }} onPlay={() => { playhead.current = 'picture'; dialogue.current?.pause() }} onSeeking={() => { playhead.current = 'picture' }} aria-label="Primary recording for sponsor review" controls preload="none" src={url + '/recording'}/> :
      <audio ref={el => { media.current = el }} onPlay={() => { playhead.current = 'picture'; dialogue.current?.pause() }} onSeeking={() => { playhead.current = 'picture' }} aria-label="Primary recording for sponsor review" controls preload="none" src={url + '/recording'}/>}
    {info?.scan.review_audio && <label>Synced microphones<audio ref={dialogue} preload="none" controls
      src={url + '/dialogue?rev=' + info.revision} onPlay={() => { playhead.current = 'dialogue'; media.current?.pause() }}
      onSeeking={() => { playhead.current = 'dialogue' }} /></label>}
    <div className="pod-bar">
      <label>Sponsor name<input value={label} disabled={locked} maxLength={120} onChange={e => setLabel(e.target.value)} placeholder="Sponsor read"/></label>
      <label>Start<input value={start} disabled={locked} placeholder="12:34.5" onChange={e => setStart(e.target.value)}/></label>
      <label>End<input value={end} disabled={locked} placeholder="13:20" onChange={e => setEnd(e.target.value)}/></label>
    </div><div className="pod-actions">
      <button type="button" className="pod-button" disabled={locked} onClick={() => setStart(num(currentTime()))}>Mark start here</button>
      <button type="button" className="pod-button" disabled={locked} onClick={() => setEnd(num(currentTime()))}>Mark end here</button>
      <button type="button" className="pod-button" disabled={locked || !start || !end} onClick={add}>{editing === null ? 'Protect read' : 'Save read'}</button>
      {dirty && <button type="button" className="pod-button" disabled={locked} onClick={clear}>Discard unsaved read</button>}
    </div>
    {info?.ranges.map((r, i) => <div key={r.start} className="sponsor-row"><strong>{r.label}</strong><span>{stamp(r.start)} – {stamp(r.end)}</span>
      <button type="button" className="pod-button" disabled={locked} onClick={() => { setEditing(i); setLabel(r.label); setStart(num(r.start)); setEnd(num(r.end)); seek(r.start) }}>Review / edit</button>
      <button type="button" className="pod-remove" disabled={locked} onClick={() => void save(info.ranges.filter((_, j) => j !== i))}>Remove read</button></div>)}
    {audio && <div className="sponsor-scan"><button type="button" className="pod-button" disabled={locked} onClick={() => void runScan()}>{scan === 'scanning' ? 'Scanning episode dialogue…' : 'Find spoken sponsor cues'}</button>
      <small>Scans the selected microphones in sync with the primary recording using local Whisper. The first scan may download your selected speech model. Review cue times and choose the end of each read.</small></div>}
    {scan === 'done' && !info?.scan.suggestions.length && <p className="pod-hint">No English sponsor cues found. Mark any reads or product shots manually.</p>}
    {pending.map(c => <div key={c.start} className="sponsor-row"><span>{stamp(c.start)} · {c.cue}</span>
      <button className="pod-button" type="button" disabled={locked} onClick={() => { setEditing(null); setLabel('Sponsor read'); setStart(num(c.start)); setEnd(c.end === null ? '' : num(c.end)); seek(c.start) }}>Review cue</button>
      <button className="pod-remove" type="button" disabled={locked} onClick={() => info && void save(info.ranges, [...(info.dismissed || []), c.start])}>Dismiss</button></div>)}
    {(error || info?.scan.error) && <p role="alert" className="pod-error">{error || info?.scan.error}</p>}
  </details>
}
