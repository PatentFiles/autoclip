import {useCallback,useEffect,useRef,useState,type ChangeEvent} from 'react'
import {Link} from 'react-router-dom'
import {auth,call,configured} from './client'
import {cloudDatabase,useCloudSession} from './CloudData'
import './studio-media.css'

type Cover = {project_id:string;storage_path:string;mime_type:string;size_bytes:number;origin:string;updated_at:string}
type CoverJob = {job_id:string}
type Job = {id:string;status:string;error?:string|null}

export function ProjectThumbnailPicker({projectId,compact=false,hasVideo=false}:{
  projectId:string;compact?:boolean;hasVideo?:boolean
}) {
  const session=useCloudSession(),db=cloudDatabase()
  const [cover,setCover]=useState<Cover|null>(null),[url,setUrl]=useState('')
  const [prompt,setPrompt]=useState(''),[frame,setFrame]=useState(5)
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [estimate,setEstimate]=useState<number|null>(null),[job,setJob]=useState('')
  const requestId=useRef('')
  const refresh=useCallback(async()=>{
    const {data,error:failure}=await db.from('autoclip_project_thumbnails')
      .select('project_id,storage_path,mime_type,size_bytes,origin,updated_at')
      .eq('project_id',projectId).eq('user_id',session.user.id).maybeSingle()
    if(failure)throw failure
    setCover(data as Cover|null)
    if(data?.storage_path&&auth) {
      const response=await auth.storage.from('autoclip-media').createSignedUrl(data.storage_path,600)
      if(response.error)throw response.error
      setUrl(response.data.signedUrl)
    }else setUrl('')
    const pending=await db.from('autoclip_thumbnail_jobs').select('job_id')
      .eq('project_id',projectId).eq('user_id',session.user.id)
      .order('created_at',{ascending:false}).limit(1)
    if(!pending.error&&pending.data?.[0])setJob((pending.data[0] as CoverJob).job_id)
  },[db,projectId,session.user.id])
  useEffect(()=>{
    void refresh().catch(e=>setError(String(e)))
    const timer=window.setInterval(()=>{void refresh().catch(()=>undefined)},60000)
    return()=>window.clearInterval(timer)
  },[refresh])
  useEffect(()=>{
    if(!job||!configured)return
    let active=true
    const timer=window.setInterval(()=>{
      void call<Job>(session,'/v1/jobs/'+job).then(async result=>{
        if(!active)return
        if(result.status==='completed') {
          try{
            await call(session,'/v1/studio/projects/'+projectId+'/thumbnail/attach/'+job,'POST',{})
            await refresh();if(active){setNotice('AI thumbnail created and saved to this project.');setJob('')}
          }catch{/* Scheduled server reconciler also picks this up. */}
        }
        if(result.status==='failed'&&active){setError('AI thumbnail generation failed: '+(result.error||'provider error'));setJob('')}
      }).catch(()=>undefined)
    },10000)
    return()=>{active=false;window.clearInterval(timer)}
  },[job,projectId,refresh,session])
  async function upload(e:ChangeEvent<HTMLInputElement>){
    const file=e.target.files?.[0];e.target.value=''
    if(!file)return
    if(!configured||!auth){setError('Thumbnail upload requires the hosted media API.');return}
    if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>2*1024*1024||file.size<1) {
      setError('Choose a JPG, PNG or WebP image smaller than 2 MB.');return
    }
    setBusy('upload');setError('');setNotice('')
    try{
      const ticket=await call<{bucket:string;path:string;token:string}>(session,'/v1/uploads','POST',{name:file.name})
      const sent=await auth.storage.from(ticket.bucket).uploadToSignedUrl(ticket.path,ticket.token,file,
        {contentType:file.type})
      if(sent.error)throw sent.error
      await call(session,'/v1/studio/projects/'+projectId+'/thumbnail/upload','POST',{path:ticket.path})
      await refresh()
      setNotice('Your cover image is ready for this project.')
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  async function chooseFrame(){
    if(!configured)return
    setBusy('frame');setError('');setNotice('')
    try{
      await call(session,'/v1/studio/projects/'+projectId+'/thumbnail/frame','POST',{second:frame})
      await refresh()
      setNotice('A frame from your finished video was saved as the thumbnail.')
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  async function quoteGeneration(){
    if(!configured||prompt.trim().length<12)return
    setBusy('quote');setError('');setNotice('')
    try {
      requestId.current=crypto.randomUUID()
      const result=await call<{credits:number}>(session,
        '/v1/studio/projects/'+projectId+'/thumbnail/quote','POST',
        {request_id:requestId.current,prompt:prompt.trim(),max_credits:500})
      setEstimate(result.credits)
    }catch(e){setError(String(e));setEstimate(null)}
    finally{setBusy('')}
  }
  async function generate(){
    if(!configured||!requestId.current||estimate==null)return
    setBusy('generate');setError('');setNotice('')
    try{
      const result=await call<{job_id:string;status:string}>(session,
        '/v1/studio/projects/'+projectId+'/thumbnail/generate','POST',
        {request_id:requestId.current,prompt:prompt.trim(),max_credits:estimate})
      setJob(result.job_id);setEstimate(null)
      setNotice('AI thumbnail request '+result.status+'. It will be saved when the provider confirms the output.')
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  async function remove(){
    if(!configured||!window.confirm('Remove this project thumbnail?'))return
    setBusy('remove');setError('')
    try{
      await call(session,'/v1/studio/projects/'+projectId+'/thumbnail','DELETE')
      await refresh();setNotice('Project thumbnail selection removed.')
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  return <section className={'ac-project-thumbnail'+(compact?' is-compact':'')}>
    <header><h3>Optional thumbnail / cover</h3>
      <p>YouTube uses custom thumbnails on eligible channels. Other platforms may choose their own cover frame. You can leave this blank.</p></header>
    <div className="ac-cover-layout">
      <div className="ac-cover-visual">{url?<img src={url} alt="Current project thumbnail"/>:
        <div className="ac-cover-empty">16:9 cover preview <small>1280 × 720</small></div>}</div>
      <div className="ac-cover-tools">
        {cover&&<p className="ac-muted">Current cover: {cover.origin}, saved {new Date(cover.updated_at).toLocaleString()}.</p>}
        <label className="btn btn-ghost ac-cover-upload">Upload a JPG, PNG or WebP
          <input type="file" accept="image/png,image/jpeg,image/webp" hidden disabled={!configured||!!busy}
            onChange={e=>{void upload(e)}}/>
        </label>
        {hasVideo&&<div className="ac-cover-frame">
          <label>Use a frame from your final video (seconds)
            <input type="number" min={0} step={.5} max={7200} value={frame}
              onChange={e=>setFrame(Number(e.target.value))}/></label>
          <button className="btn btn-ghost" type="button" disabled={!configured||!!busy}
            onClick={()=>{void chooseFrame()}}>Choose frame</button>
        </div>}
        <label>AI thumbnail idea (optional)
          <textarea rows={2} value={prompt} maxLength={1800}
            onChange={e=>{setPrompt(e.target.value);setEstimate(null);requestId.current=''}}
            placeholder="Cinematic interview thumbnail, expressive portrait, warm studio lighting, no text…"/>
        </label>
        {estimate==null?<button className="btn btn-ghost" type="button" disabled={!configured||!!busy||prompt.trim().length<12}
          onClick={()=>{void quoteGeneration()}}>Get AI thumbnail credit quote</button>:
          <div className="wc-buttons"><strong>{estimate} credits</strong>
            <button className="btn btn-primary" disabled={!!busy} onClick={()=>{void generate()}}>Generate thumbnail</button></div>}
        {cover&&<button className="btn btn-ghost" type="button" disabled={!configured||!!busy}
          onClick={()=>{void remove()}}>Remove thumbnail</button>}
      </div>
    </div>
    {job&&<p className="ac-muted">Latest AI thumbnail job: <Link to="/projects">View project</Link> · {job.slice(0,8)}…</p>}
    {!configured&&<p className="ac-muted">Secure image uploads and AI thumbnail generation require the hosted media and model APIs.</p>}
    {busy&&<p role="status">Working: {busy}…</p>}
    {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </section>
}
