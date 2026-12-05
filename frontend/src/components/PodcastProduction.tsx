import { useEffect, useRef, useState, type ChangeEvent } from 'react'
import { request } from '../studio'
import './podcast-production.css'

export type ProductionMix = { intro: string; outro: string; music: string; gain_db: number }
type Kind = 'intro' | 'outro' | 'music'
type Defaults = { episode: ProductionMix; clips: boolean }
type Asset = { id: string; kind: Kind; name: string; duration: number; has_video: boolean; shared: boolean }
type Props = {
  profileId: string; episodeId?: string; editable: boolean; mix?: ProductionMix | null
  change: (mix: ProductionMix | null) => void
}
const blank: ProductionMix = { intro: '', outro: '', music: '', gain_db: -24 }
const labels: Record<Kind, string> = { intro: 'Channel intro', outro: 'Channel outro', music: 'Background music' }
const kinds: Kind[] = ['intro', 'outro', 'music']

export function PodcastProduction({ profileId, episodeId, editable, mix, change }: Props) {
  const base = '/api/studio/profiles/' + encodeURIComponent(profileId) + '/production'
  const [assets, setAssets] = useState<Asset[]>([])
  const [saved, setSaved] = useState<Defaults>({ episode: blank, clips: false })
  const [draft, setDraft] = useState<Defaults>({ episode: blank, clips: false })
  const [tab, setTab] = useState<'profile' | 'episode'>('profile')
  const [shared, setShared] = useState(false)
  const [preview, setPreview] = useState<Asset | null>(null)
  const [busy, setBusy] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [reload, setReload] = useState(0)
  const files = useRef<Partial<Record<Kind, HTMLInputElement | null>>>({})
  const currentEpisode = useRef(episodeId)
  currentEpisode.current = episodeId
  const active = tab === 'episode' && editable && Boolean(episodeId)
  const automatic = active && !mix
  const current = active ? mix || saved.episode : draft.episode
  const update = (next: ProductionMix) => {
    if (active) change(next)
    else setDraft(old => ({ ...old, episode: next }))
  }
  useEffect(() => {
    let live = true
    setLoaded(false); setError('')
    request<{ assets: Asset[]; defaults: Defaults }>(base).then(data => {
      if (live) { setAssets(data.assets); setSaved(data.defaults); setDraft(data.defaults); setLoaded(true) }
    }).catch(e => { if (live) setError(e.message) })
    return () => { live = false }
  }, [base, reload])
  useEffect(() => { setPreview(null); setNotice(''); setTab(episodeId && editable ? 'episode' : 'profile') }, [episodeId, editable])
  async function add(kind: Kind, e: ChangeEvent<HTMLInputElement>) {
    const file = e.currentTarget.files?.[0]
    e.currentTarget.value = ''
    if (!file || busy) return
    const uploadEpisode = episodeId
    setBusy('Adding ' + file.name); setError(''); setNotice('')
    try {
      const data = new FormData()
      data.set('file', file); data.set('kind', kind); data.set('shared', String(kind === 'music' && shared))
      const response = await fetch(base + '/assets', { method: 'POST', body: data })
      const result = await response.json()
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not add media.')
      setAssets(old => [...old, result].sort((a,b) => a.name.localeCompare(b.name)))
      if (!active || currentEpisode.current === uploadEpisode) update({ ...current, [kind]: result.id })
      setNotice('Added ' + result.name + ' to the media library.')
    } catch(e) { setError(e instanceof Error ? e.message : 'Could not add media.') }
    finally { setBusy('') }
  }
  async function save() {
    setBusy('Saving profile defaults'); setError(''); setNotice('')
    try {
      const result = await request<Defaults>(base + '/defaults', 'PUT', draft)
      setDraft(result); setSaved(result); setNotice('Saved production defaults for this profile.')
    } catch(e) { setError(e instanceof Error ? e.message : 'Could not save the settings.') }
    finally { setBusy('') }
  }
  return <details className="pod-session pod-production">
    <summary>Music, intro &amp; outro</summary>
    <div className="pod-prod-content">
      <div className="pod-actions" role="group" aria-label="Production settings">
        <button type="button" className="pod-button" aria-pressed={!active} disabled={!!busy} onClick={()=>{setTab('profile');setNotice('');setPreview(null)}}>Profile defaults</button>
        {editable && episodeId && <button type="button" className="pod-button" disabled={!!busy} aria-pressed={active} onClick={()=>{setTab('episode');setNotice('');setPreview(null)}}>This episode</button>}
      </div>
      {active && <label className="pod-check"><input type="checkbox" disabled={!loaded || !!busy} checked={automatic}
        onChange={e=>change(e.target.checked ? null : { ...saved.episode })}/>Use profile defaults for this episode</label>}
      {error && <p role="alert" className="pod-error">{error}{!loaded && <button type="button" className="pod-button" onClick={()=>setReload(n=>n+1)}>Retry</button>}</p>}
      {loaded && <fieldset disabled={!!busy || automatic} className="pod-prod-fields">
        {kinds.map(kind => {
          const selected = assets.find(a => a.id === current[kind])
          return <div className="pod-prod-row" key={kind}>
            <label>{labels[kind]}<select value={current[kind]} onChange={e=>{update({...current,[kind]:e.target.value});setPreview(null)}}>
              <option value="">None</option>
              {assets.filter(a=>a.kind===kind).map(a=><option key={a.id} value={a.id}>{a.name}{a.shared?' · shared':''}</option>)}
            </select></label>
            <div className="pod-actions"><button type="button" className="pod-button" onClick={()=>files.current[kind]?.click()}>Add {kind === 'music' ? 'track' : kind}</button>
              {selected && <button type="button" className="pod-button" onClick={()=>setPreview(preview?.id===selected.id ? null : selected)}>{preview?.id===selected.id ? 'Close preview' : 'Preview'}</button>}</div>
            <input hidden type="file" ref={input=>{files.current[kind]=input}} accept="audio/*,video/*,.aif,.aiff,.flac,.mkv,.mov" onChange={e=>void add(kind,e)}/>
          </div>
        })}
        <label className="pod-check"><input type="checkbox" checked={shared} onChange={e=>setShared(e.target.checked)}/>Share new music tracks with all profiles on this computer</label>
        {current.music && <label className="pod-prod-gain">Music level · {current.gain_db} dB
          <input type="range" min="-45" max="-12" step="1" value={current.gain_db} onChange={e=>update({...current,gain_db:Number(e.target.value)})}/>
          <small>Music loops under the edited dialogue and ducks when someone speaks.</small></label>}
      </fieldset>}
      {preview && (preview.has_video ? <video aria-label={preview.name} controls preload="metadata" src={base+'/assets/'+preview.id}/> : <audio aria-label={preview.name} controls preload="metadata" src={base+'/assets/'+preview.id}/>)}
      {!active && loaded && <><label className="pod-check"><input type="checkbox" disabled={!!busy} checked={draft.clips} onChange={e=>setDraft({...draft,clips:e.target.checked})}/>Add this profile’s intro and outro to clip downloads and uploads</label>
        <div><button type="button" className="pod-button primary" disabled={!!busy || JSON.stringify(saved)===JSON.stringify(draft)} onClick={()=>void save()}>Save profile defaults</button></div></>}
      {(busy || notice) && <p className="pod-hint" role="status">{busy || notice}</p>}
    </div>
  </details>
}
