import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react'
import type { Session } from '@supabase/supabase-js'
import { auth, call, configured } from './client'
import { useCloudSession } from './CloudData'

export type MediaKind = 'intro' | 'outro' | 'music'
export type MediaAsset = { id: string; kind: MediaKind; name: string; shared: boolean; builtin?: boolean; mood?: string; bpm?: number; preview_url?: string; profile_id?: string | null }
export type MediaMix = { intro?: string; outro?: string; music?: string; gain_db: number }
type Catalog = { assets: MediaAsset[]; default: { id: string; mix: Record<string,string> } | null; included_music: boolean; can_share: boolean }
const limits: Record<MediaKind,number> = { intro:128 << 20,outro:128 << 20,music:256 << 20 }
const friendly: Record<MediaKind,string> = { intro:'Intro',outro:'Outro',music:'Music' }
export const emptyMix: MediaMix = {gain_db:-24}

function useMediaLibrary(session:Session, profileId?:string) {
  const [library,setLibrary] = useState<Catalog>({assets:[],default:null,included_music:false,can_share:false})
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(configured)
  const refresh = useCallback(async () => {
    if(!configured) return
    const path = '/v1/production'+(profileId?'?profile_id='+encodeURIComponent(profileId):'')
    try { setLibrary(await call<Catalog>(session,path));setError('') }
    catch(e) {setError(e instanceof Error?e.message:String(e))}
    finally {setLoading(false)}
  },[session,profileId])
  useEffect(()=>{void refresh()},[refresh])
  return {library,refresh,error,loading}
}
async function preview(session:Session, asset:MediaAsset) {
  if(asset.builtin && asset.preview_url) return asset.preview_url
  const data = await call<{url:string}>(session,'/v1/production/assets/'+asset.id+'/preview')
  const url = new URL(data.url)
  if(url.protocol!=='https:' || !url.hostname.endsWith('.supabase.co')) throw Error('Media preview returned an untrusted URL')
  return data.url
}

/** Reused on Podcast, Clips, Scene Animation and Music Video forms. */
export function MediaPicker({profileId,mix,onChange,compact=false}:{
  profileId?:string;mix:MediaMix;onChange:(next:MediaMix)=>void;compact?:boolean
}) {
  const session=useCloudSession()
  const {library,error,loading}=useMediaLibrary(session,profileId)
  const [previewUrl,setPreviewUrl]=useState('')
  const [previewKind,setPreviewKind]=useState<MediaKind>('music')
  const [previewError,setPreviewError]=useState('')
  const playing = useRef<HTMLMediaElement|null>(null)
  async function show(asset:MediaAsset|undefined) {
    if(!asset) return
    setPreviewError('')
    try {
      setPreviewKind(asset.kind)
      setPreviewUrl(await preview(session,asset))
    }catch(e){setPreviewError(String(e))}
  }
  return <section className={'ac-panel ac-form ac-media-picker'+(compact?' is-compact':'')}>
    <header><h2>Intro, outro &amp; music</h2><p>Optional. Choose either intro or outro, both, or neither; add your own music or use the included Pro music library.</p></header>
    <div className="ac-media-picker-grid">
      {(['intro','outro','music'] as MediaKind[]).map(kind=>{
        const entries=library.assets.filter(item=>item.kind===kind)
        const active=entries.find(item=>item.id===mix[kind])
        return <label key={kind}>{friendly[kind]}
          <div className="ac-media-select-row">
            <select value={mix[kind]||''} onChange={e=>onChange({...mix,[kind]:e.target.value||undefined})}>
              <option value="">No {kind}</option>
              {entries.map(asset=><option key={asset.id} value={asset.id}>{asset.builtin?'Included • ':''}{asset.name}</option>)}
            </select>
            <button className="btn btn-ghost" type="button" disabled={!active} onClick={()=>{void show(active)}}>Preview</button>
          </div>
        </label>
      })}
    </div>
    <label className="ac-music-gain">Music under dialogue: {mix.gain_db} dB
      <input type="range" min="-45" max="-12" value={mix.gain_db} onChange={e=>onChange({...mix,gain_db:Number(e.target.value)})}/>
    </label>
    {previewUrl && <div className="ac-media-preview">{previewKind==='music'||previewUrl.endsWith('.mp3')?
      <audio ref={playing as React.Ref<HTMLAudioElement>} controls src={previewUrl} />:
      <video controls src={previewUrl}/>}</div>}
    {loading&&<p className="ac-muted">Loading your media library…</p>}
    {error&&<p role="alert">{error}</p>}
    {previewError&&<p role="alert">{previewError}</p>}
    {!configured&&<p className="ac-muted">Account media becomes available when the hosted processing API is connected. Your own audio/video is never uploaded to a public folder.</p>}
    {configured&&!library.included_music&&<p className="ac-muted">The included music collection is unlocked with Pro, Business or Enterprise. Your uploaded tracks remain your own.</p>}
  </section>
}

/** Account profile media manager. Assets belong to one artist profile. */
export function ProfileMediaLibrary({profileId}:{profileId:string}) {
  const session=useCloudSession()
  const {library,refresh,error,loading}=useMediaLibrary(session,profileId)
  const [kind,setKind]=useState<MediaKind>('intro')
  const [file,setFile]=useState<File|null>(null)
  const [busy,setBusy]=useState(false)
  const [status,setStatus]=useState('')
  const [previewUrl,setPreviewUrl]=useState('')
  const [previewMedia,setPreviewMedia]=useState<MediaAsset|null>(null)
  async function add() {
    if(!configured||!file||busy)return
    setBusy(true);setStatus('')
    try{
      if(file.size>limits[kind])throw Error('The selected file exceeds the '+(limits[kind]>>20)+' MiB '+kind+' limit.')
      const ticket=await call<{bucket:string;path:string;token:string}>(session,'/v1/uploads','POST',{name:file.name})
      if(!auth) throw Error('Sign in to upload.')
      const result=await auth.storage.from(ticket.bucket)
        .uploadToSignedUrl(ticket.path,ticket.token,file,{contentType:file.type||'application/octet-stream'})
      if(result.error)throw result.error
      await call(session,'/v1/production/assets','POST',{kind,path:ticket.path,name:file.name.slice(0,140),profile_id:profileId})
      setFile(null);setStatus('Added '+file.name+' to your profile.')
      await refresh()
    }catch(e){setStatus(e instanceof Error?e.message:String(e))}
    finally{setBusy(false)}
  }
  async function show(asset:MediaAsset) {
    setStatus('')
    try{setPreviewUrl(await preview(session,asset));setPreviewMedia(asset)}
    catch(e){setStatus(e instanceof Error?e.message:String(e))}
  }
  return <section className="ac-panel ac-form ac-profile-media">
    <header><h2>Profile intros, outros &amp; music</h2><p>Add reusable media once, then choose it in Podcasts, Clips, Scene Animation and Music Video projects.</p></header>
    <div className="ac-media-upload-form">
      <label>Category<select value={kind} onChange={e=>setKind(e.target.value as MediaKind)}>
        <option value="intro">Video / audio intro</option><option value="outro">Video / audio outro</option><option value="music">Background music</option>
      </select></label>
      <label>Choose a file<input type="file" accept="audio/*,video/*,.mkv,.flac,.aiff" onChange={(e:ChangeEvent<HTMLInputElement>)=>setFile(e.target.files?.[0]||null)} /></label>
      <button className="btn btn-primary" type="button" disabled={!file||busy||!configured} onClick={()=>{void add()}}>{busy?'Uploading…':'Add to profile'}</button>
    </div>
    <p className="ac-muted">Own media: intros/outros up to 128 MiB, music up to 256 MiB each. Files are stored privately and only used when you select them. Larger video episodes use recording uploads in Podcast sessions.</p>
    {loading?<p role="status">Loading saved media…</p>:
      library.assets.filter(a=>!a.builtin).length?
        <div className="ac-media-library-rows">{library.assets.filter(a=>!a.builtin).map(a=>
          <div className="ac-project-row" key={a.id}>
            <div className="ac-project-row-title"><strong>{a.name}</strong><small>{friendly[a.kind]}{a.shared?' · Shared library':''}</small></div>
            <button className="btn btn-ghost" onClick={()=>{void show(a)}}>Preview</button>
          </div>)}</div>:
        <p className="ac-muted">No uploaded profile media yet. Your choices will appear here after upload.</p>}
    {library.assets.some(a=>a.builtin)&&<p className="ac-muted">Pro music included: {library.assets.filter(a=>a.builtin).map(a=>a.name).join(', ')}. You can preview these from any project music selector.</p>}
    {previewUrl&&<div className="ac-media-preview">{previewMedia?.kind==='music'?<audio controls src={previewUrl}/>:<video controls src={previewUrl}/>}</div>}
    {status&&<p role="status">{status}</p>}
    {error&&<p role="alert">{error}</p>}
    {!configured&&<p className="ac-muted">Secure account-media uploads require the hosted cloud API and signed storage tickets.</p>}
  </section>
}
