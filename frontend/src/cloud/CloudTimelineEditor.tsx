import { ProcessingPanel, useCompute, computeQuery, computeBody } from './Compute'
import {useCallback,useEffect,useMemo,useRef,useState,type ChangeEvent} from 'react'
import {Link,useParams} from 'react-router-dom'
import {Timeline,type TimelineState} from '@xzdarcy/react-timeline-editor'
import '@xzdarcy/react-timeline-editor/dist/react-timeline-editor.css'
import {auth,call,configured} from './client'
import {useCloudSession,cloudDatabase} from './CloudData'
import {useCloudBalance} from './CloudAccount'
import './studio-media.css'

type Action={id:string;start:number;end:number;effectId:string;source_start:number}
type Track={id:string;label:string;kind:'video'|'audio'|'caption';actions:Action[]}
export type Caption={id:string;start:number;end:number;text:string}
export type EditDocument={
  version:1;tracks:Track[];captions:Caption[];captions_enabled:boolean;
  duration:number;source_job_id?:string;captions_status?:string
}
const effects={video:{id:'video',name:'Video'},audio:{id:'audio',name:'Audio'},caption:{id:'caption',name:'Caption'}}
function clock(s:number) {
  const secs=Math.max(0,Math.floor(Number.isFinite(s)?s:0))
  return Math.floor(secs/3600).toString().padStart(2,'0')+':'+
    Math.floor((secs%3600)/60).toString().padStart(2,'0')+':'+(secs%60).toString().padStart(2,'0')
}
function stamp(s:number){
  const ms=Math.max(0,Math.round(s*1000)),fraction=(ms%1000).toString().padStart(3,'0')
  return clock(ms/1000)+','+fraction
}
export function parseSrt(contents:string):Caption[]{
  const text=contents.replace(/\r/g,'').replace(/^\uFEFF/,'')
  const blocks=text.split(/\n\s*\n/)
  const result:Caption[]=[]
  const pattern=/(\d{2}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[.,](\d{1,3})/
  function secs(h:string,m:string,s:string,ms:string) {
    return Number(h)*3600+Number(m)*60+Number(s)+Number(ms.padEnd(3,'0'))/1000
  }
  for(const block of blocks){
    const lines=block.trim().split('\n')
    const at=lines.findIndex(l=>pattern.test(l))
    if(at<0)continue
    const match=lines[at].match(pattern)!
    const start=secs(match[1],match[2],match[3],match[4])
    const end=secs(match[5],match[6],match[7],match[8])
    const words=lines.slice(at+1).join(' ').trim().slice(0,350)
    if(Number.isFinite(start)&&end>start&&words&&result.length<10000) {
      result.push({id:'subtitle-'+result.length,start,end,text:words})
    }
  }
  return result
}
export function downloadableSrt(captions:Caption[]){
  return captions.filter(c=>c.text.trim()&&c.end>c.start).map((c,i)=>
    (i+1)+'\n'+stamp(c.start)+' --> '+stamp(c.end)+'\n'+c.text.trim()+'\n'
  ).join('\n')
}
export function TimelineFeatureDemo() {
  return <div className="ac-timeline-feature-preview" aria-label="Multitrack timeline editor feature preview">
    <div className="ac-timeline-demo-controls"><span>◀</span><span>▶</span><span>00:04:26 / 00:48:12</span><span>▮▮</span><span>100%</span></div>
    <div className="ac-timeline-demo-tracks">
      <div className="ac-timeline-demo-track"><span>CAMERA 01</span><i style={{flex:1.2}}>Intro / Wide</i><i style={{flex:.7}}>Camera 01</i><i style={{flex:.9}}>Wide</i></div>
      <div className="ac-timeline-demo-track"><span>CAMERA 02</span><i style={{flex:.6}}>Speaker A</i><i style={{flex:1.4}}>Angle 02</i><i style={{flex:.4}}>Close-up</i></div>
      <div className="ac-timeline-demo-track is-audio"><span>MIC 01</span><i style={{flex:3}}>▁▃▆▇▆▂▁▃▅▇▅▂▁▃▆▇▅▂▁▂▆▇▃▁</i></div>
      <div className="ac-timeline-demo-track is-audio"><span>MIC 02</span><i style={{flex:3}}>▂▁▁▃▇▆▃▂▁▂▆▇▆▂▁▁▃▇▆▂▁▃▇▁</i></div>
      <div className="ac-timeline-demo-track is-captions"><span>CAPTIONS</span><i style={{flex:1}}>Opening title</i><i style={{flex:1.5}}>Editable subtitles</i></div>
    </div>
    <small className="ac-muted">Example interface visualization. Real projects show their own audio/video tracks and captions.</small>
  </div>
}
export function CloudTimelineEditor(){
  const {projectId}=useParams(),session=useCloudSession(),db=cloudDatabase()
  const compute=useCompute()
  const computeKey=computeQuery(compute.selection)
  const {balance}=useCloudBalance(session)
  const tier=balance?.paid_until&&new Date(balance.paid_until).getTime()>Date.now()?balance.tier:'free'
  const permitted=['pro','business','enterprise_launch','enterprise_agency','enterprise_network'].includes(tier)
  const timelineRef=useRef<TimelineState>(null)
  const videoRef=useRef<HTMLVideoElement>(null)
  const audioRef=useRef<HTMLAudioElement>(null)
  const history=useRef<EditDocument[]>([])
  const captionInput=useRef<HTMLInputElement>(null)
  const [project,setProject]=useState<{title:string;kind:string;status:string}|null>(null)
  const [document,setDocument]=useState<EditDocument>({version:1,tracks:[],captions:[],captions_enabled:true,duration:0})
  const [revision,setRevision]=useState(0),[selected,setSelected]=useState<{row:string;action:string}|null>(null)
  const [time,setTime]=useState(0),[playing,setPlaying]=useState(false),[speed,setSpeed]=useState(1),[zoom,setZoom]=useState(1)
  const [mediaUrl,setMediaUrl]=useState(''),[audioOnly,setAudioOnly]=useState(false)
  const [waveforms,setWaveforms]=useState<Record<string,number[]>>({})
  const [loading,setLoading]=useState(true),[dirty,setDirty]=useState(false)
  const [error,setError]=useState(''),[notice,setNotice]=useState('')
  const [busy,setBusy]=useState(false),[quote,setQuote]=useState<number|null>(null)
  const request=useRef('')
  useEffect(()=>{setQuote(null);request.current=''},[computeKey])
  const duration=useMemo(()=>Math.max(document.duration,
    ...document.tracks.flatMap(row=>row.actions.map(a=>a.end)),0),[document])
  const currentCaption=document.captions.find(c=>time>=c.start&&time<c.end)
  const player=()=>audioOnly?audioRef.current:videoRef.current
  const jump=(sec:number)=>{
    const next=Math.max(0,Math.min(duration,sec))
    const el=player()
    if(el)el.currentTime=next
    setTime(next);timelineRef.current?.setTime(next)
  }
  const onProgress=()=>{
    const el=player()
    if(el){setTime(el.currentTime);timelineRef.current?.setTime(el.currentTime)}
  }
  const toggle=()=>{
    const el=player();if(!el)return
    if(el.paused){void el.play().catch(e=>setError(String(e)))}else el.pause()
  }
  function mutate(update:(d:EditDocument)=>EditDocument){
    history.current.push(document)
    if(history.current.length>25)history.current.shift()
    setDocument(update(document));setDirty(true)
  }
  function setRows(rows:Array<{id:string;actions:Array<{id:string;start:number;end:number;effectId:string}>}>){
    mutate(d=>({...d,tracks:d.tracks.map(row=>{
      const newer=rows.find(r=>r.id===row.id)
      if(!newer)return row
      return {...row,actions:newer.actions.map(action=>{
        const old=row.actions.find(a=>a.id===action.id)
        return {...action,source_start:old?.source_start??0}
      })}
    })}))
  }
  const load=useCallback(async()=>{
    if(!projectId||!permitted)return
    setLoading(true);setError('')
    try{
      const [p,t,files,rec]=await Promise.all([
        db.from('autoclip_projects').select('title,kind,status').eq('id',projectId).eq('user_id',session.user.id).maybeSingle(),
        db.from('autoclip_project_timelines').select('document,revision').eq('project_id',projectId).eq('user_id',session.user.id).maybeSingle(),
        db.from('autoclip_exports').select('id,storage_path,metadata').eq('project_id',projectId).eq('user_id',session.user.id).order('created_at',{ascending:false}).limit(1),
        db.from('autoclip_project_recordings').select('id,name,media_type,duration_seconds,waveform').eq('project_id',projectId).eq('user_id',session.user.id),
      ])
      if(p.error||t.error||files.error||rec.error)throw Error(p.error?.message||t.error?.message||files.error?.message||rec.error?.message)
      if(!p.data)throw Error('Project was not found.')
      setProject(p.data)
      const master=files.data?.[0]
      const timeLength=Number(master?.metadata?.duration||0)
      const initial:EditDocument=t.data?.document as EditDocument||{
        version:1,
        duration:timeLength,
        tracks:(rec.data?.length?rec.data.map(r=>({
          id:r.id,label:r.name,kind:r.media_type as 'video'|'audio',actions:[
            {id:'source-'+r.id,start:0,end:Math.min(7200,timeLength||Number(r.duration_seconds)),
              source_start:0,effectId:r.media_type},
          ],
        })):[{
          id:'master',label:p.data.title+' / Master',
          kind:master?.metadata?.kind==='audio'?'audio' as const:'video' as const,
          actions:[{id:'master-edit',start:0,end:Math.min(7200,timeLength||5),source_start:0,
            effectId:master?.metadata?.kind==='audio'?'audio':'video'}],
        }]),
        captions:[],captions_enabled:false,captions_status:'none',
      }
      setDocument(initial);setRevision(t.data?.revision||0);setDirty(false)
      setWaveforms(Object.fromEntries((rec.data||[]).map(r=>[
        r.id,Array.isArray(r.waveform)?r.waveform.filter((v:unknown)=>typeof v==='number'&&Number.isFinite(v)).slice(0,200):[],
      ])))
      const saved=master?.storage_path
      if(saved&&auth){
        const {data,error:failure}=await auth.storage.from('autoclip-media').createSignedUrl(saved,600)
        if(failure)throw failure
        setMediaUrl(data.signedUrl)
        setAudioOnly(master?.metadata?.kind==='audio')
      }
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setLoading(false)}
  },[db,projectId,permitted,session.user.id])
  useEffect(()=>{void load()},[load])
  async function save(){
    if(!permitted||!projectId||busy)return false
    setBusy(true);setError('');setNotice('')
    try{
      const clean:EditDocument={...document,
        tracks:document.tracks.map(t=>({...t,actions:t.actions.map(a=>({
          id:a.id,start:a.start,end:a.end,effectId:a.effectId,source_start:a.source_start,
        }))})),
        captions:document.captions.filter(c=>c.end>c.start).map(c=>({
          id:c.id,start:c.start,end:c.end,text:c.text.slice(0,350),
        })),
      }
      if(JSON.stringify(clean).length>950000)throw Error('The timeline is too large to save in one edit revision.')
      if(revision){
        const {data,error:failure}=await db.from('autoclip_project_timelines')
          .update({document:clean,revision:revision+1,updated_at:new Date().toISOString()})
          .eq('user_id',session.user.id).eq('project_id',projectId).eq('revision',revision)
          .select('revision').maybeSingle()
        if(failure)throw failure
        if(!data)throw Error('This timeline was changed in another tab. Reload to avoid overwriting newer edits.')
        setRevision(data.revision)
      }else{
        const {data,error:failure}=await db.from('autoclip_project_timelines')
          .insert({user_id:session.user.id,project_id:projectId,document:clean,revision:1})
          .select('revision').single()
        if(failure)throw failure
        setRevision(data.revision)
      }
      setDirty(false);setNotice('Timeline and caption edits saved to your private Pro workspace.')
      return true
    }catch(e){setError(e instanceof Error?e.message:String(e));return false}
    finally{setBusy(false)}
  }
  async function importCaptions(e:ChangeEvent<HTMLInputElement>){
    const file=e.target.files?.[0];e.target.value=''
    if(!file)return
    if(file.size>3*1024*1024){setError('Caption file exceeds 3 MiB.');return}
    const entries=parseSrt(await file.text())
    if(!entries.length){setError('No timed SRT/VTT caption cues were recognized.');return}
    mutate(d=>({...d,captions:entries,captions_enabled:true,captions_status:'imported'}))
    setNotice(entries.length+' subtitle cues loaded. Save to keep them.')
  }
  function exportCaptions(){
    const data=downloadableSrt(document.captions)
    if(!data){setError('No subtitle cues to export.');return}
    const blob=new Blob([data],{type:'text/plain;charset=utf-8'})
    const url=URL.createObjectURL(blob)
    const anchor=window.document.createElement('a');anchor.href=url;anchor.download='autoclip-captions.srt'
    anchor.click();setTimeout(()=>URL.revokeObjectURL(url),500)
  }
  function split(){
    if(!selected)return
    mutate(d=>({...d,tracks:d.tracks.map(row=>{
      if(row.id!==selected.row)return row
      return {...row,actions:row.actions.flatMap(action=>{
        if(action.id!==selected.action||time<=action.start+.2||time>=action.end-.2)return [action]
        return [
          {...action,end:time},
          {...action,id:crypto.randomUUID(),start:time,
            source_start:action.source_start+(time-action.start)},
        ]
      })}
    })}))
  }
  function drop(){
    if(!selected)return
    mutate(d=>({...d,tracks:d.tracks.map(row=>row.id!==selected.row?row:
      {...row,actions:row.actions.filter(a=>a.id!==selected.action)} )}))
    setSelected(null)
  }
  function undo(){
    const old=history.current.pop();if(old){setDocument(old);setDirty(true)}
  }
  async function quoteRevision(){
    if(!configured||!projectId||project?.kind!=='podcast')return
    if(dirty){setError('Save the current timeline changes before requesting a revised render.');return}
    setBusy(true);setError('')
    try{
      const res=await call<{credits:number}>(session,'/v1/studio/projects/'+projectId+'/quote?'+computeKey)
      setQuote(res.credits)
    }catch(e){setError(String(e))}
    finally{setBusy(false)}
  }
  async function renderRevision(){
    if(!projectId||quote===null)return
    setBusy(true);setError('');setNotice('')
    try{
      const answer=await call<{job_id:string}>(session,'/v1/studio/projects/'+projectId+'/render','POST',
        {request_id:request.current||(request.current=crypto.randomUUID()),
          max_credits:quote,use_pro_timeline:true,...computeBody(compute.selection)})
      setNotice('Revised podcast render queued: '+answer.job_id+'. Reopen the project to see progress.')
      setQuote(null);request.current=''
    }catch(e){setError(String(e))}
    finally{setBusy(false)}
  }
  if(!permitted)return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><h1>Multitrack Timeline Editor</h1></header>
    <div className="ac-timeline-upgrade"><h2>Available on Pro or higher</h2>
      <p>Drag and trim camera cuts, inspect microphone tracks, edit timed subtitles, scrub the video and save revisions. Upgrade to Pro for the editable timeline.</p>
      <TimelineFeatureDemo/><Link className="btn btn-primary" to="/billing">Explore Pro plans</Link>
    </div></div>
  if(loading)return <div className="studio-page" role="status">Opening your timeline…</div>
  if(!project)return <div className="studio-page ac-empty-state"><h2>Project unavailable</h2><Link to="/projects">Back to projects</Link>{error&&<p role="alert">{error}</p>}</div>
  return <div className="studio-page ac-feature-page ac-timeline-page">
    <header className="ac-page-heading"><div><small>PRO / MULTITRACK TIMELINE EDITOR</small><h1>{project.title}</h1>
      <p>Drag camera cuts to reorder; drag an edge to trim. Edit subtitles below. Your previous rendered master remains available for reference.</p></div>
      <Link to={'/projects/'+projectId} className="btn btn-ghost">← Back to project</Link></header>
    <section className="ac-studio-preview">
      <div className="ac-editor-player">
        {mediaUrl?(audioOnly?<audio ref={audioRef} src={mediaUrl} onTimeUpdate={onProgress}
          onPlay={()=>setPlaying(true)} onPause={()=>setPlaying(false)} />:
          <video ref={videoRef} src={mediaUrl} playsInline onTimeUpdate={onProgress}
            onPlay={()=>setPlaying(true)} onPause={()=>setPlaying(false)} />):
          <p className="ac-muted">Render the project first to get a playable video or podcast master.</p>}
        {document.captions_enabled&&currentCaption&&<div className="ac-caption-overlay">{currentCaption.text}</div>}
      </div>
      <div className="ac-editor-side">
        <h3>Transport &amp; preview</h3>
        <div className="ac-transport">
          <button onClick={()=>jump(time-5)} aria-label="Rewind 5 seconds">−5s</button>
          <button onClick={toggle} aria-label={playing?'Pause':'Play'}>{playing?'Ⅱ Pause':'▶ Play'}</button>
          <button onClick={()=>jump(time+5)} aria-label="Forward 5 seconds">+5s</button>
          <time>{clock(time)} / {clock(duration)}</time>
        </div>
        <label>Play speed<select value={speed} onChange={e=>{
          const v=Number(e.target.value);setSpeed(v);const el=player();if(el)el.playbackRate=v
        }}><option value={.5}>0.5×</option><option value={1}>1×</option><option value={1.5}>1.5×</option><option value={2}>2×</option></select></label>
        <label>Timeline zoom<input type="range" min={.5} max={3} step={.25} value={zoom} onChange={e=>setZoom(Number(e.target.value))}/></label>
        <div className="wc-buttons">
          <button className="btn btn-ghost" onClick={split} disabled={!selected}>Split at playhead</button>
          <button className="btn btn-ghost" onClick={drop} disabled={!selected}>Remove segment</button>
          <button className="btn btn-ghost" onClick={undo} disabled={!history.current.length}>Undo</button>
        </div>
        <p className="ac-muted">Green audio and orange video edits are stored privately. Move or trim changes require a new render to update the final exported file.</p>
      </div>
    </section>
    <section className="ac-panel ac-form">
      <div className="ac-page-heading"><h2>Video &amp; audio tracks</h2><span className="ac-editor-status">{document.tracks.length} tracks · {dirty?'Unsaved changes':'Saved revision '+revision}</span></div>
      <div className="ac-timeline-layout">
        <div className="ac-timeline-chart">
          <Timeline ref={timelineRef}
            editorData={document.tracks} effects={effects}
            scale={zoom} scaleWidth={150} minScaleCount={20} rowHeight={49}
            startLeft={138} gridSnap={true} dragLine={true} autoScroll
            onChange={rows=>{setRows(rows);return true}}
            getActionRender={(action,row)=>{
              const tr=document.tracks.find(t=>t.id===row.id)
              return <div className={'ac-timeline-action ac-action-'+tr?.kind}>
                <strong>{tr?.label||'Clip'}</strong>
                {tr?.kind==='audio'&&waveforms[tr.id]?.length?
                  <div className="ac-real-waveform" title="Actual RMS audio waveform">
                    {waveforms[tr.id].map((value,i)=><i key={i} style={{height:Math.max(2,Math.round(value*20))+'px'}}/>)}
                  </div>:
                  <small>{clock(action.start)} – {clock(action.end)}</small>}
              </div>
            }}
            getScaleRender={num=><span>{clock(num)}</span>}
            onClickTimeArea={n=>{jump(n);return true}}
            onCursorDrag={n=>jump(n)}
            onClickAction={(_e,{action,row,time:n})=>{setSelected({row:row.id,action:action.id});jump(n)}}
            onClickRow={(_e,{time:n})=>jump(n)}
            style={{height:Math.max(230,document.tracks.length*49+60)}}/>
        </div>
      </div>
      {project.kind==='podcast'&&<ProcessingPanel disabled={busy}/>}
      <div className="wc-buttons"><button className="btn btn-primary" disabled={busy||!dirty} onClick={()=>{void save()}}>{busy?'Saving…':'Save timeline'}</button>
        {project.kind==='podcast'&&<button className="btn btn-ghost" disabled={busy||!configured||!compute.ready} onClick={()=>{void quoteRevision()}}>Get revised render quote</button>}
      </div>
      {quote!==null&&<div className="ac-render-price"><strong>{quote.toLocaleString()} {compute.selection.compute_target==='local'?'cloud processing credits · Local':'credits'}</strong>
        <small>Reapply saved edit cuts and render new finished podcast.</small>
        <button className="btn btn-primary" disabled={busy} onClick={()=>{void renderRevision()}}>Confirm revised render</button>
      </div>}
    </section>
    <section className="ac-panel ac-form">
      <div className="ac-page-heading"><h2>Captions &amp; subtitles</h2>
        <label className="ac-podcast-toggles"><input type="checkbox" checked={document.captions_enabled}
          onChange={e=>mutate(d=>({...d,captions_enabled:e.target.checked}))}/>Show captions</label></div>
      <div className="ac-captions-actions">
        <button className="btn btn-ghost" onClick={()=>mutate(d=>({...d,captions:[
          ...d.captions,{id:crypto.randomUUID(),start:time,end:Math.min(duration,time+2),text:'New caption'},
        ]}))}>+ Add caption at playhead</button>
        <button className="btn btn-ghost" onClick={()=>captionInput.current?.click()}>Import .srt/.vtt</button>
        <button className="btn btn-ghost" onClick={exportCaptions} disabled={!document.captions.length}>Export .srt</button>
        <input ref={captionInput} type="file" accept=".srt,.vtt,text/plain" hidden onChange={e=>{void importCaptions(e)}}/>
      </div>
      {document.captions_status&&document.captions_status!=='generated'&&
        <p className="ac-muted">Caption status: {document.captions_status.replaceAll('_',' ')}. Automatic speech recognition requires the configured Whisper model; import captions or add them manually when unavailable.</p>}
      {document.captions.length?<div className="ac-editor-captions">
        {document.captions.map(c=><div key={c.id} className="ac-editor-caption">
          <div><button onClick={()=>jump(c.start)}>{clock(c.start)} ↗</button>
            <div className="ac-editor-caption-meta">
              <input type="number" aria-label="Caption start seconds" min={0} step={.1} value={c.start} onChange={e=>mutate(d=>({...d,captions:d.captions.map(t=>t.id===c.id?{...t,start:Number(e.target.value)}:t)}))}/>
              <input type="number" aria-label="Caption end seconds" min={0} step={.1} value={c.end} onChange={e=>mutate(d=>({...d,captions:d.captions.map(t=>t.id===c.id?{...t,end:Number(e.target.value)}:t)}))}/>
            </div></div>
          <div><textarea value={c.text} aria-label={'Caption at '+clock(c.start)} onChange={e=>
            mutate(d=>({...d,captions:d.captions.map(t=>t.id===c.id?{...t,text:e.target.value}:t)}))}/>
            <button className="btn btn-ghost" onClick={()=>mutate(d=>({...d,captions:d.captions.filter(t=>t.id!==c.id)}))}>Delete</button>
          </div>
        </div>)}</div>:<div className="ac-empty-state"><h2>No timed captions yet</h2>
        <p>Generate captions through the configured speech worker, or import an SRT file. Click a caption to jump directly to its video time.</p></div>}
      <button className="btn btn-primary" disabled={busy||!dirty} onClick={()=>{void save()}}>Save caption changes</button>
    </section>
    {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </div>
}
