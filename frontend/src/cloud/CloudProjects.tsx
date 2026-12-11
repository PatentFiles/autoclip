import {useCallback,useEffect,useRef,useState} from 'react'
import {Link,useParams} from 'react-router-dom'
import {Icon} from '../components/Icon'
import {MediaPicker,emptyMix,type MediaMix} from './CloudMediaLibrary'
import {useCloudSession,cloudDatabase} from './CloudData'
import {call,configured,auth} from './client'
import {useCloudBalance} from './CloudAccount'
import {useWorkspace} from '../workspace'
import type {TrackInfo,PodcastSetup} from './CloudPodcastCreatorV2'
import {ProjectThumbnailPicker} from './ProjectThumbnailPicker'
import './studio-media.css'
import { ProcessingPanel, useCompute, computeQuery, computeBody, generationEnabled } from './Compute'

export type StudioProject={
  id:string;title:string;kind:'clips'|'podcast'|'video'|'music'|'thumbnail';
  status:string;archived:boolean;created_at:string;updated_at:string;profile_id:string|null;
  settings:Record<string,unknown>
}
type Export={id:string;project_id:string;storage_path:string|null;created_at:string;metadata:Record<string,unknown>}
type Job={id:string;status:string;error:string|null;created_at:string;result:Record<string,unknown>|null}
const groups=[
  {kind:'clips',label:'Clips',icon:'scissors'},
  {kind:'podcast',label:'Podcasts',icon:'headset'},
  {kind:'video',label:'Scene animation',icon:'palette'},
  {kind:'music',label:'Music videos',icon:'film'},
] as const
const cap=(v:string)=>v.charAt(0).toUpperCase()+v.slice(1)
function format(n:number){return new Date(n*1000).toISOString().slice(11,19)}
export function CloudProjectsPage(){
  const session=useCloudSession(),db=cloudDatabase(),{search}=useWorkspace()
  const [projects,setProjects]=useState<StudioProject[]>([])
  const [archived,setArchived]=useState(false),[loading,setLoading]=useState(true),[error,setError]=useState('')
  const refresh=useCallback(async()=>{
    const {data,error:failure}=await db.from('autoclip_projects').select(
      'id,title,kind,status,archived,created_at,updated_at,profile_id,settings')
      .eq('user_id',session.user.id).order('created_at',{ascending:false}).limit(500)
    if(failure)throw failure
    setProjects((data||[]) as StudioProject[])
  },[db,session.user.id])
  useEffect(()=>{void refresh().catch(e=>setError(String(e))).finally(()=>setLoading(false))},[refresh])
  async function archive(project:StudioProject){
    const {error:failure}=await db.from('autoclip_projects').update({archived:!project.archived})
      .eq('user_id',session.user.id).eq('id',project.id)
    if(failure)setError(failure.message)
    else await refresh().catch(e=>setError(String(e)))
  }
  const filtered=projects.filter(p=>p.archived===archived&&p.title.toLowerCase().includes(search.trim().toLowerCase()))
  return <div className="studio-page ac-feature-page ac-project-library ac-wide-library">
    <header className="ac-page-heading"><div><h1>My projects</h1><p>Reopen podcasts, short clips and music video arrangements. Covers live inside each project.</p></div>
      <Link className="btn btn-primary" to="/new">+ New project</Link></header>
    <div className="wc-buttons"><button className="btn btn-ghost" onClick={()=>setArchived(v=>!v)}>
      {archived?'Show active projects':'Archived projects'}</button></div>
    {error&&<p role="alert">{error}</p>}
    {loading?<p role="status">Loading projects…</p>:filtered.length===0?
      <section className="ac-empty-state"><h2>No {archived?'archived':''} projects yet</h2><p>Start a new project, then reopen it from this organized library.</p><Link to="/new" className="btn btn-primary">New project</Link></section>:
      groups.map(group=>{
        const entries=filtered.filter(p=>p.kind===group.kind||(group.kind==='clips'&&p.kind==='thumbnail'))
        if(!entries.length)return null
        return <section className="ac-project-kind-group" key={group.kind}>
          <div className="ac-project-kind-heading"><h2>{group.label}</h2><small>{entries.length} project{entries.length===1?'':'s'}</small></div>
          <div className="ac-project-kind-list">{entries.map(p=>
            <div key={p.id} className="ac-project-kind-card">
              <Link to={'/projects/'+p.id} className="ac-project-kind-link" aria-label={'Open '+p.title}>
                <Icon name={group.icon}/><div><strong>{p.title}</strong>
                  <span>{cap(p.status)} · {new Date(p.created_at).toLocaleDateString()}</span>
                  <small>{p.kind==='podcast'?'Episode & media tracks':p.kind==='thumbnail'?'Artwork':'Project and edit timeline'}</small>
                </div></Link>
              <button className="btn btn-ghost" onClick={()=>{void archive(p)}}>{archived?'Restore':'Archive'}</button>
            </div>)}</div>
        </section>
      })}
  </div>
}
export function CloudProjectDetails(){
  const {projectId}=useParams(),session=useCloudSession(),db=cloudDatabase()
  const compute=useCompute()
  const computeKey=computeQuery(compute.selection)
  const {balance}=useCloudBalance(session)
  const [project,setProject]=useState<StudioProject|null>(null)
  const [recordings,setRecordings]=useState<TrackInfo[]>([])
  const [exports,setExports]=useState<Export[]>([])
  const [promos,setPromos]=useState<StudioProject[]>([])
  const [jobs,setJobs]=useState<Job[]>([])
  const [preview,setPreview]=useState('')
  const [clipUrls,setClipUrls]=useState<Record<string,string>>({})
  const signedCache=useRef<{key:string;expires:number;urls:Record<string,string>}|null>(null)
  const [quote,setQuote]=useState<{
    credits:number;base:number;multicam_surcharge:number;max_clips?:number;source_seconds?:number
  }|null>(null)
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false)
  const [loading,setLoading]=useState(true)
  const requestId=useRef('')
  useEffect(()=>{setQuote(null);requestId.current=''},[computeKey])
  const tier=balance?.paid_until&&new Date(balance.paid_until).getTime()>Date.now()?balance.tier:'free'
  const pro=['pro','business','enterprise_launch','enterprise_agency','enterprise_network'].includes(tier)
  const load=useCallback(async()=>{
    if(!projectId)return
    const [projectData,recordData,exportData,links]=await Promise.all([
      db.from('autoclip_projects').select('id,title,kind,status,archived,created_at,updated_at,profile_id,settings')
        .eq('id',projectId).eq('user_id',session.user.id).maybeSingle(),
      db.from('autoclip_project_recordings').select('id,project_id,name,media_type,size_bytes,duration_seconds,width,height,audio_count,storage_path,offset_seconds,created_at')
        .eq('project_id',projectId).eq('user_id',session.user.id).order('created_at'),
      db.from('autoclip_exports').select('id,project_id,storage_path,created_at,metadata')
        .eq('project_id',projectId).eq('user_id',session.user.id).order('created_at',{ascending:false}),
      db.from('autoclip_project_render_links').select('job_id').eq('project_id',projectId).eq('user_id',session.user.id),
    ])
    if(projectData.error||recordData.error||exportData.error||links.error)throw Error(
      projectData.error?.message||recordData.error?.message||exportData.error?.message||links.error?.message)
    setProject((projectData.data||null) as StudioProject|null)
    setRecordings((recordData.data||[]) as TrackInfo[])
    const items=(exportData.data||[]) as Export[]
    setExports(items)
    if(['music','podcast'].includes(projectData.data?.kind||'')){
      const children=await db.from('autoclip_projects').select('id,title,kind,status,archived,created_at,updated_at,profile_id,settings')
        .eq('user_id',session.user.id).eq('kind','clips').eq('settings->>source_project',projectId)
        .order('created_at',{ascending:false})
      if(!children.error)setPromos((children.data||[]) as StudioProject[])
    }else setPromos([])
    const ids=(links.data||[]).map(item=>item.job_id)
    if(ids.length){
      const found=await db.from('autoclip_jobs').select('id,status,error,result,created_at')
        .eq('user_id',session.user.id).in('id',ids).order('created_at',{ascending:false})
      if(found.error)throw found.error
      setJobs((found.data||[]) as Job[])
    }else setJobs([])
    if(auth&&items.length&&projectData.data?.kind==='clips'){
      // One signed URL batch, cached across the 30-second status polls.
      // Every genuine generated clip has its own saved export record.
      const videos=items.filter(item=>Boolean(item.storage_path))
      const key=videos.map(item=>item.id+':'+item.storage_path).join('|')
      const cached=signedCache.current
      if(cached&&cached.key===key&&cached.expires>Date.now()){
        setClipUrls(cached.urls)
      }else if(videos.length){
        const signed=await auth.storage.from('autoclip-media')
          .createSignedUrls(videos.map(item=>item.storage_path!),600)
        if(!signed.error&&signed.data){
          const urls:Record<string,string>={}
          signed.data.forEach((item,index)=>{
            if(item.signedUrl)urls[videos[index].id]=item.signedUrl
          })
          signedCache.current={key,expires:Date.now()+8*60*1000,urls}
          setClipUrls(urls)
        }else setClipUrls({})
      }else setClipUrls({})
      setPreview('')
    }else if(auth&&items.length&&items[0].storage_path){
      const signed=await auth.storage.from('autoclip-media')
        .createSignedUrl(items[0].storage_path,600)
      if(!signed.error)setPreview(signed.data.signedUrl)
      setClipUrls({})
    }else{
      setPreview('')
      setClipUrls({})
    }
  },[db,projectId,session.user.id])
  useEffect(()=>{
    let mounted=true
    void load().catch(e=>{if(mounted)setError(String(e))}).finally(()=>{if(mounted)setLoading(false)})
    const interval=window.setInterval(()=>{void load().catch(()=>undefined)},30000)
    return()=>{mounted=false;window.clearInterval(interval)}
  },[load])
  async function updateMix(value:MediaMix){
    if(!project)return
    const settings={...project.settings,production:value}
    setProject({...project,settings})
    const {error:failure}=await db.from('autoclip_projects').update({settings})
      .eq('id',project.id).eq('user_id',session.user.id)
    if(failure)setError(failure.message)
  }
  async function price(){
    if(!projectId||busy)return
    setBusy(true);setError('');setQuote(null)
    try{
      const suffix=project?.kind==='clips'?'/highlights/quote':
        project?.kind==='video'?'/scene/quote':'/quote'
      const answer=await call<{
        credits:number;base?:number;multicam_surcharge?:number;max_clips?:number;source_seconds?:number
      }>(session,'/v1/studio/projects/'+projectId+suffix+(project?.kind==='video'?'':'?'+computeKey))
      setQuote({credits:answer.credits,base:answer.base??answer.credits,
        multicam_surcharge:answer.multicam_surcharge??0,
        max_clips:answer.max_clips,source_seconds:answer.source_seconds})
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy(false)}
  }
  async function render(timeline=false){
    if(!projectId||!quote||busy)return
    setBusy(true);setError('');setNotice('')
    try{
      const suffix=project?.kind==='clips'?'/highlights/render':
        project?.kind==='video'?'/scene/render':'/render'
      const res=await call<{job_id:string;status:string}>(
        session,'/v1/studio/projects/'+projectId+suffix,'POST',
        {request_id:requestId.current|| (requestId.current=crypto.randomUUID()),
          max_credits:quote.credits,use_pro_timeline:timeline,
          ...(project?.kind==='video'?{}:computeBody(compute.selection))})
      setNotice('Media processing '+res.status+'. Job '+res.job_id+
        '. You can reopen this project to watch progress.')
      // A confirmed successful submission gets a fresh ID for the NEXT job.
      // On an ambiguous network error, retain the same ID for safe retry.
      requestId.current=''
      setQuote(null);await load()
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy(false)}
  }
  if(loading)return <div className="studio-page" role="status">Loading your project…</div>
  if(!project)return <div className="studio-page ac-empty-state"><h2>Project unavailable</h2><Link to="/projects">My projects</Link>{error&&<p role="alert">{error}</p>}</div>
  const kind=groups.find(g=>g.kind===project.kind)
  const settings=project.settings as Partial<PodcastSetup>
  const hasEpisode=!!settings.main
  const lastJob=jobs[0]
  const done=project.status==='completed'||exports.length>0
  const canEdit=done&&project.kind!=='thumbnail'&&pro
  return <div className="studio-page ac-feature-page ac-studio-detail">
    <header className="ac-page-heading"><div><small>{kind?.label} / Project</small><h1>{project.title}</h1>
      <p>{cap(project.status)} · Created {new Date(project.created_at).toLocaleDateString()}</p></div>
      <Link to="/projects" className="btn btn-ghost">← My projects</Link></header>
    <section className="ac-panel ac-form">
      <h2>{done?'Completed export':'Project draft & recordings'}</h2>
      {preview&&<div className="ac-editor-player">{exports[0]?.metadata?.kind==='audio'?
        <audio src={preview} controls/>:<video src={preview} controls playsInline/>}</div>}
      {recordings.length>0&&<div className="ac-media-library-rows">{recordings.map((r,i)=>
        <div className="ac-project-row" key={r.id}><div className="ac-project-row-title">
          <strong>{i+1}. {r.name}</strong><small>{r.media_type} · {format(r.duration_seconds)} · {r.audio_count?'audio available':'silent camera'}</small>
        </div></div>)}</div>}
      {lastJob&&<p>Latest processing job: {cap(lastJob.status)}
        {lastJob.error&&<span className="ac-error-text"> · {lastJob.error}</span>}</p>}
      <div className="ac-project-detail-actions">
        {project.kind==='music'?<Link to={'/new?mode=music&draft='+project.id} className="btn btn-primary">Open music project</Link>:canEdit&&<Link to={'/projects/'+project.id+'/edit'} className="btn btn-primary">Open Multitrack Timeline Editor</Link>}
        {!canEdit&&project.kind!=='thumbnail'&&<Link to="/billing" className="btn btn-ghost">{pro?'Timeline after export':'Pro: unlock Multitrack Timeline'}</Link>}
        {exports[0]?.storage_path&&exports[0]?.metadata?.kind!=='audio'&&['podcast','music'].includes(project.kind)&&<Link to={'/new?mode=clips&source_project='+project.id+'&source_export='+exports[0].id}
          className="btn btn-primary">Make social clips · 9:16</Link>}
        {exports[0]?.storage_path&&['podcast','music'].includes(project.kind)&&<Link className="btn btn-ghost" to={'/upload?export_id='+exports[0].id}>Publish finished video</Link>}
        {done&&preview&&<a className="btn btn-ghost" href={preview} target="_blank" rel="noreferrer">Open long-form export</a>}
      </div>
    </section>
    {['podcast','music'].includes(project.kind)&&promos.length>0&&<section className="ac-panel ac-form">
      <h2>Social clips from this project</h2><p>Short clips remain linked to the original project and its specific exported version.</p>
      {promos.map(p=><Link className="ac-project-row" key={p.id} to={'/projects/'+p.id}><strong>{p.title}</strong><small>{cap(p.status)} · View clips and publishing options</small></Link>)}
    </section>}
    {project.kind==='clips'&&exports.length>0&&<section className="ac-panel ac-form">
      <h2>Rendered highlights ({exports.length})</h2>
      <p>These are separate, real video exports. Choose a clip to preview or download it, or
        select its export in the Upload Queue to schedule YouTube publishing.</p>
      <div className="ac-rendered-clip-grid">
        {exports.map((item,index)=>{
          const start=Number(item.metadata?.start_seconds)
          const end=Number(item.metadata?.end_seconds)
          const title=String(item.metadata?.title||'Highlight '+(index+1))
          const src=clipUrls[item.id]
          return <article key={item.id} className="ac-rendered-clip">
            <strong>{title}</strong>
            {Number.isFinite(start)&&Number.isFinite(end)&&end>start&&
              <small>Source {format(start)} ? {format(end)} ? {Math.round(end-start)} seconds</small>}
            {src?<video controls playsInline preload="metadata" src={src} aria-label={'Preview '+title}/>:
              <p className="ac-muted">Preview unavailable. Reload to request a new private media link.</p>}
            <div className="wc-buttons">
              {src&&<a className="btn btn-ghost" href={src} download={title+'.mp4'}>Download clip</a>}
              <Link className="btn btn-primary" to={"/upload?export_id="+item.id}>Publish this export</Link>
            </div>
          </article>
        })}
      </div>
    </section>}
    {project.kind==='podcast'&&!hasEpisode&&<section className="ac-panel ac-form"><h2>Continue podcast setup</h2>
      <p>Finish uploading and assigning cameras and microphones before creating this episode.</p>
      <Link className="btn btn-primary" to={'/new?mode=podcast&draft='+project.id}>Resume camera / mic setup</Link></section>}
    {(project.kind==='podcast'||project.kind==='clips'||(project.kind==='video'&&generationEnabled))&&<section className="ac-panel ac-form">
      <h2>{project.kind==='podcast'?'Create the finished episode':
        project.kind==='video'?'Animate your source video with Wan':
        project.settings.source_project?'Create vertical clips from this finished video':'Create clips from source media'}</h2>
      <p>{project.kind==='podcast'?
        'Keep the full podcast for publishing. Automatically remove silence and switch between active speakers.':
        project.kind==='video'?
        'The configured RunPod Wan worker animates your real uploaded footage using its saved prompt, duration and aspect. Your private export becomes available after the genuine render completes.':
        project.settings.source_project?
        'Clip the completed podcast directly without uploading another copy of the large recording.':
        'Find and render individual short-form highlights from this video or YouTube source.'}</p>
      {project.kind!=='video'&&<ProcessingPanel disabled={busy}/>}
      <div className="wc-buttons">
        <button className="btn btn-primary" disabled={!configured||busy||(project.kind!=='video'&&!compute.ready)||(project.kind==='podcast'&&(!hasEpisode||!recordings.length))}
          onClick={()=>{void price()}}>{busy?'Checking…':'Get processing quote'}</button>
        {done&&pro&&<Link to={'/projects/'+project.id+'/edit'} className="btn btn-ghost">Refine edit in Pro timeline</Link>}
      </div>
      {quote&&<div className="ac-render-price"><div><strong>{quote.credits.toLocaleString()} {project.kind!=='video'&&compute.selection.compute_target==='local'?'cloud processing credits · Local':'credits'}</strong>
        {project.kind==='clips'?
          <small>Up to {quote.max_clips||1} real highlight candidates.
            Unused clip surcharges are released when a source yields fewer moments.
            Each separate export appears above after processing.</small>:
          project.kind==='video'?
          <small>Scene animation uses the saved duration, appearance and aspect ratio.
            Nothing is reserved until you confirm.</small>:
          <small>Base {quote.base} + extra camera/microphone charge {quote.multicam_surcharge}</small>}</div>
        <button className="btn btn-primary" disabled={busy||(balance?.credits_available??0)<quote.credits}
          onClick={()=>{void render(false)}}>{project.kind==='clips'?'Confirm & create clips':
            project.kind==='video'?'Confirm & animate scene':'Confirm & render episode'}</button>
        {(balance?.credits_available??0)<quote.credits&&<Link to="/billing">Add credits</Link>}
      </div>}
      {project.kind==='podcast'&&!hasEpisode&&<p className="ac-muted">This is a saved draft. Return to New project to finish the episode information.</p>}
      {!configured&&<p className="ac-muted">Online processing is temporarily unavailable. Your saved project remains in your account.</p>}
    </section>}
    {project.kind==='video'&&!generationEnabled&&<section className="ac-panel ac-form"><h2>Scene generation is not available yet</h2><p>Your saved scene is preserved. The current studio supports podcast editing, clipping and arranging existing footage into music videos.</p></section>}
    {project.kind!=='thumbnail'&&<section className="ac-panel ac-form"><h2>Project thumbnail (optional)</h2>
      <ProjectThumbnailPicker projectId={project.id} hasVideo={done}/></section>}
    <MediaPicker profileId={project.profile_id||undefined} mix={{
      ...emptyMix,...(settings.production||{}),
    }} onChange={v=>{void updateMix(v)}} compact/>
    {project.kind==='thumbnail'&&<p className="ac-muted">Thumbnail projects use the image editor; they do not need a video timeline.</p>}
    {project.kind==='music'&&<section className="ac-panel ac-form"><h2>Music Video Studio</h2>
      <p>Reopen your independent camera tracks, master song, adaptive grading, lyrics, and editable edit timeline before rendering.</p>
      <div className="wc-buttons"><Link className="btn btn-primary"
        to={'/new?mode=music&draft='+project.id}>Open Music Video Studio</Link></div>
      {!configured&&<p className="ac-muted">Your saved edits remain available while the processing connection is restored.</p>}
    </section>}
    {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </div>
}
