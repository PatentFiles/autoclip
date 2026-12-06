import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { cloudDatabase, useCloudSession } from './CloudData'
import { call, configured } from './client'

type Export = { id:string; project_id:string; storage_path:string|null; created_at:string; metadata?:{title?:string;rank?:number} }
type Queue = { id:string; export_id:string|null; platform:string; status:string; scheduled_at:string|null; published_url:string|null; last_error:string|null; privacy:string; created_at:string; thumbnail_status:string }
export function CloudPublishingPage(){
  const session=useCloudSession(), db=cloudDatabase()
  const [params]=useSearchParams(),requestedExport=params.get('export_id')
  const [exports,setExports]=useState<Export[]>([]), [titles,setTitles]=useState<Record<string,string>>({})
  const [queue,setQueue]=useState<Queue[]>([]), [connected,setConnected]=useState('')
  const [selected,setSelected]=useState(''),[description,setDescription]=useState(''),[scheduled,setScheduled]=useState('')
  const [privacy,setPrivacy]=useState<'private'|'unlisted'>('private')
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState('')
  const refresh=useCallback(async()=>{
    const [a,b,c,d]=await Promise.all([
      db.from('autoclip_exports').select('id,project_id,storage_path,created_at,metadata').eq('user_id',session.user.id).order('created_at',{ascending:false}).limit(100),
      db.from('autoclip_projects').select('id,title').eq('user_id',session.user.id).limit(200),
      db.from('autoclip_upload_queue').select('id,export_id,platform,status,scheduled_at,published_url,last_error,privacy,created_at,thumbnail_status').eq('user_id',session.user.id).order('created_at',{ascending:false}).limit(100),
      db.from('autoclip_connections').select('provider,connection_status,account_label').eq('user_id',session.user.id),
    ])
    const failure=a.error||b.error||c.error||d.error
    if(failure)throw failure
    const ready=(a.data||[]).filter(item=>!!item.storage_path) as Export[]
    setExports(ready)
    setSelected(v=>v&&ready.some(e=>e.id===v)?v:(requestedExport&&ready.some(e=>e.id===requestedExport)?requestedExport:ready[0]?.id||''))
    setTitles(Object.fromEntries((b.data||[]).map(p=>[p.id,p.title])))
    setQueue((c.data||[]) as Queue[])
    setConnected(d.data?.find(p=>p.provider==='youtube'&&p.connection_status==='connected')?.account_label||'')
  },[db,session.user.id,requestedExport])
  useEffect(()=>{
    void refresh().catch(e=>setError(String(e)))
    const timer=window.setInterval(()=>{void refresh().catch(()=>undefined)},30000)
    return ()=>window.clearInterval(timer)
  },[refresh])
  const name=(id:string|null)=>{
    const item=exports.find(e=>e.id===id)
    const project=titles[item?.project_id||'']||'Video export'
    return item?.metadata?.title?project+' / '+item.metadata.title:project
  }
  async function submit(e:FormEvent){
    e.preventDefault()
    if(!configured||!selected||!connected||busy)return
    setBusy(true);setError('');setNotice('')
    try {
      const time=scheduled?new Date(scheduled):null
      if(time&&Number.isNaN(time.getTime()))throw Error('Invalid scheduled time')
      await call(session,'/v1/publishing/youtube/schedule','POST',{export_id:selected,description,privacy,scheduled_at:time?.toISOString()||null})
      setDescription('');setScheduled('')
      await refresh()
      setNotice('Upload scheduled for YouTube ('+privacy+' visibility).')
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy(false)}
  }
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Upload queue</h1><p>Plan and track uploads to your YouTube channel.</p></div></header>
    <section className="ac-panel ac-form">
      <h2>Schedule a YouTube video</h2>
      <p>{connected?'Connected: '+connected:<><Link to="/socials">Connect YouTube</Link> in Social accounts first.</>}</p>
      <form className="ac-form" onSubmit={e=>{void submit(e)}}>
        <label>Finished export<select value={selected} onChange={e=>setSelected(e.target.value)} required>
          {!exports.length&&<option value="">No finished video exports yet</option>}
          {exports.map(item=><option key={item.id} value={item.id}>{name(item.id)} · {new Date(item.created_at).toLocaleDateString()}</option>)}
        </select></label>
        <p className="ac-muted">A thumbnail selected inside the source project is attached to this YouTube upload automatically. Leave it blank to use YouTube's default cover. <Link to={selected?'/projects/'+exports.find(e=>e.id===selected)?.project_id:'/projects'}>Manage project thumbnail</Link>.</p>
        <label>YouTube description<textarea rows={3} maxLength={4900} value={description} onChange={e=>setDescription(e.target.value)} placeholder="Description, hashtags and credits"/></label>
        <div className="ac-publish-form-grid">
          <label>Upload time (blank = next cycle)<input type="datetime-local" value={scheduled} onChange={e=>setScheduled(e.target.value)}/></label>
          <label>Visibility<select value={privacy} onChange={e=>setPrivacy(e.target.value as 'private'|'unlisted')}>
            <option value="private">Private (default)</option><option value="unlisted">Unlisted</option>
          </select></label>
        </div>
        <button type="submit" className="btn btn-primary" disabled={busy||!selected||!connected||!configured}>{busy?'Scheduling…':'Schedule upload'}</button>
      </form>
      {!configured&&<p className="ac-muted">Uploading needs the hosted cloud API and publishing worker. No video is published by the browser alone.</p>}
    </section>
    <section className="ac-panel ac-form">
      <header className="ac-page-heading"><h2>Recent uploads ({queue.length})</h2>
        <button className="btn btn-ghost" onClick={()=>{void refresh().catch(e=>setError(String(e)))}}>Refresh</button></header>
      {queue.length?queue.map(item=><div className="ac-project-row" key={item.id}>
        <div className="ac-project-row-title"><strong>{name(item.export_id)} · {item.status}</strong>
          <small>{item.scheduled_at?new Date(item.scheduled_at).toLocaleString():'Next worker cycle'} · {item.privacy}</small>
          <small>Custom thumbnail: {item.thumbnail_status==='applied'?'Applied on YouTube':item.thumbnail_status==='pending'?'Waiting to upload':item.thumbnail_status==='failed'?'Needs manual action':'Not selected'}</small>
          {item.last_error&&<small className="ac-error-text">{item.last_error}</small>}
          {item.published_url&&<a href={item.published_url} target="_blank" rel="noreferrer">Open on YouTube</a>}
        </div>
      </div>):<p className="ac-muted">Nothing queued yet. A finished export is required to upload.</p>}
    </section>
    {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </div>
}
