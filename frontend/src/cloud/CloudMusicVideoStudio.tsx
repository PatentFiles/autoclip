import {useCallback,useEffect,useRef,useState} from 'react'
import {Link,useNavigate,useParams,useSearchParams} from 'react-router-dom'
import {auth,call,configured} from './client'
import {cloudDatabase,useCloudSession} from './CloudData'
import {ProjectThumbnailPicker} from './ProjectThumbnailPicker'
import './music-video-studio.css'
import { ProcessingPanel, useCompute, computeQuery, computeBody } from './Compute'

type Source={
  id:string;name:string;media_type:'audio'|'video';duration_seconds:number;
  width:number;height:number;audio_count:number;storage_path:string
}
type Grade={exposure:number;contrast:number;saturation:number;gamma:number;warmth:number;look:string}
type Shot={
  id:string;source_id:string;start:number;end:number;source_start:number;
  transition:string;transition_seconds:number;grade:Grade;sync:string
}
type Cue={id:string;start:number;end:number;text:string}
type Doc={
  version:2;type:'music_video';song_id:string;duration:number;style:string;look:string;
  shots:Shot[];captions:Cue[];captions_enabled:boolean;
  beat_analysis:{bpm:number|null;confidence:number;reliable:boolean;rms:number[];energy:number[]}
}
type Quote={
  available:boolean;total:number;render:number;shot_grading:number;lyric_captions:number;
  dense_editing:number;resolution:string;revision:number;width:number;height:number;
  render_format:string;codec:string;minutes:number
}
type Profile={id:string;name:string;active:boolean}
type QueuedVideo={id:string;file:File;clip:number;origin:string}
const VIDEO_FORMAT=/\.(mp4|mov|m4v|mkv|webm)$/i
function inferClip(name:string,fallback:number){
  const m=name.match(/(?:^|[\\/ _-])(?:clip|shot|scene)[ _-]*(\d+)(?=$|[\\/ _.-])/i)
  return m?Math.max(1,Math.min(12,Number(m[1]))):fallback
}


const STYLES=[
  ['cinematic','Cinematic','Long takes and dramatic dissolves'],
  ['drill','Drill / Grime','Hard 808 hits and rapid cuts'],
  ['west_coast','West Coast','Cruising cuts and sunlit warmth'],
  ['trap','Trap / Hip-Hop','Heavy kicks, flashes and sharp rhythm'],
  ['rnb','R&B / Soul','Slow movement and soft transitions'],
  ['afrobeats','Afrobeats / Dancehall','Bright movement and rhythmic dancing'],
  ['pop','Pop','Punchy, vivid commercial editing'],
  ['rock','Rock / Alternative','Raw performance and energetic cuts'],
  ['edm','EDM / Festival','Quick cuts and festival energy'],
  ['lofi','Lo-fi / Vintage','Soft faded and nostalgic footage'],
  ['documentary','Documentary','Narrative-driven longer shots'],
  ['fashion','Fashion / Editorial','Polished poses and match cuts'],
  ['psychedelic','Experimental','Dissolves, ghosts and double exposures'],
  ['performance','Live Performance','Artist-focused music synchronization'],
] as const
const LOOKS=[
  ['natural','Natural'],['filmic','Filmic'],['punch','High contrast'],
  ['golden','Golden hour'],['vibrant','Vivid color'],['soft','Soft R&B'],
  ['vintage','Vintage film'],['cool','Blue / cool'],['noir','Black & white'],
] as const
const RESOLUTIONS=[
  ['1080p','Full HD · 1080p'],['1440p','QHD · 1440p'],['4k','UHD · 4K'],
  ['6k','Ultra HD · 6K'],['8k','Ultra HD · 8K'],
] as const
const ASPECTS=[
  ['16:9','Landscape · YouTube'],['9:16','Portrait · Reels / Shorts'],
  ['1:1','Square'],['4:5','Portrait feed'],['21:9','Cinema widescreen'],
] as const
const TRANSITIONS=[
  ['cut','Hard cut'],['dissolve','Crossfade'],['fade_black','Fade to black'],
  ['ghost','Ghost / double exposure'],['wipe','Wipe'],
] as const
const fmt=(n:number)=>Number.isFinite(n)?(Math.floor(n/60)+':'+String(Math.floor(n%60)).padStart(2,'0')):'—'

function contiguous(shots:Shot[]):Shot[]{
  let offset=0
  return shots.map((s,index)=>{
    const span=Math.max(.1,s.end-s.start)
    const shot={...s,start:+offset.toFixed(3),end:+(offset+span).toFixed(3),
      transition:index===0?'cut':s.transition,
      transition_seconds:index===0?0:s.transition_seconds}
    offset+=span
    return shot
  })
}
function filterCss(grade:Grade){
  // Fast browser preview approximation. Actual FFmpeg grade uses real pixels.
  return 'brightness('+Math.max(.65,1+grade.exposure*2)+') contrast('+
    grade.contrast+') saturate('+grade.saturation+')'
}

export function CloudMusicVideoStudio({editorOnly=false}:{editorOnly?:boolean}){
  const session=useCloudSession(),db=cloudDatabase()
  const compute=useCompute()
  const computeKey=computeQuery(compute.selection)
  const [params,setParams]=useSearchParams()
  const navigate=useNavigate()
  const {projectId:routeProjectId}=useParams()
  const draft=routeProjectId||params.get('draft')
  const [projectId,setProjectId]=useState(draft||'')
  const [title,setTitle]=useState('')
  const [profileId,setProfileId]=useState('')
  const [profiles,setProfiles]=useState<Profile[]>([])
  const [sources,setSources]=useState<Source[]>([])
  const [signed,setSigned]=useState<Record<string,string>>({})
  const [songId,setSongId]=useState('')
  const [roles,setRoles]=useState<Record<string,'performance'|'broll'>>({})
  const [style,setStyle]=useState('cinematic')
  const [look,setLook]=useState('natural')
  const [density,setDensity]=useState(1)
  const [captionsOn,setCaptionsOn]=useState(false)
  const [lyrics,setLyrics]=useState('')
  const [doc,setDoc]=useState<Doc|null>(null)
  const [revision,setRevision]=useState(0)
  const [dirty,setDirty]=useState(false)
  const [selected,setSelected]=useState('')
  const [time,setTime]=useState(0)
  const [playing,setPlaying]=useState(false)
  const [resolution,setResolution]=useState('1080p')
  const [aspect,setAspect]=useState('16:9')
  const [codec,setCodec]=useState('h264')
  const [quote,setQuote]=useState<Quote|null>(null)
  const [pendingId,setPendingId]=useState('')
  useEffect(()=>{setQuote(null);setPendingId('')},[computeKey])
  const [busy,setBusy]=useState('')
  const [analysisProgress,setAnalysisProgress]=useState(-1)
  const [analysisPhase,setAnalysisPhase]=useState('')
  const [dragged,setDragged]=useState('')
  const [timelineZoom,setTimelineZoom]=useState(16)
  const [notice,setNotice]=useState('')
  const [error,setError]=useState('')
  const video=useRef<HTMLVideoElement|null>(null)
  const song=useRef<HTMLAudioElement|null>(null)
  const inputs=useRef<HTMLInputElement|null>(null)
  const media=useRef<HTMLInputElement|null>(null)
  const zipInput=useRef<HTMLInputElement|null>(null)
  const [uploadOpen,setUploadOpen]=useState(false)
  const [queued,setQueued]=useState<QueuedVideo[]>([])
  const [extracting,setExtracting]=useState(false)
  const [intensityInfo,setIntensityInfo]=useState(false)
  const activeShot=doc?.shots.find(s=>s.start<=time&&time<s.end)||
    (doc?.shots.length&&time>=doc.duration?doc.shots[doc.shots.length-1]:undefined)
  const selectedShot=doc?.shots.find(s=>s.id===selected)||doc?.shots[0]
  const audio=sources.filter(s=>s.media_type==='audio')
  const footage=sources.filter(s=>s.media_type==='video')
  const canPlan=Boolean(projectId&&songId&&footage.length&&configured&&!busy)
  const codecOptions=resolution==='8k'||resolution==='6k'?['hevc']:['h264','hevc','vp9']
  const outputFormat=codec==='vp9'?'webm':'mp4'

  const refresh=useCallback(async(id:string)=>{
    const {data,error:failure}=await db.from('autoclip_project_recordings')
      .select('id,name,media_type,duration_seconds,width,height,audio_count,storage_path')
      .eq('user_id',session.user.id).eq('project_id',id).order('created_at')
    if(failure)throw failure
    const all=(data||[]) as Source[]
    setSources(all)
    setSongId(prev=>prev&&all.some(s=>s.id===prev)?prev:all.find(s=>s.media_type==='audio')?.id||'')
    if(auth&&all.length){
      const links=await auth.storage.from('autoclip-media')
        .createSignedUrls(all.map(s=>s.storage_path),600)
      if(!links.error&&links.data){
        const files:Record<string,string>={}
        all.forEach((s,i)=>{if(links.data?.[i]?.signedUrl)files[s.id]=links.data[i].signedUrl})
        setSigned(files)
      }
    }
  },[db,session.user.id])

  useEffect(()=>{
    let mounted=true
    void db.from('autoclip_profiles').select('id,name,active').eq('user_id',session.user.id)
      .order('created_at',{ascending:false}).then(({data})=>{
        if(!mounted)return
        const profiles=(data||[]) as Profile[]
        setProfiles(profiles)
        setProfileId(profiles.find(x=>x.active)?.id||profiles[0]?.id||'')
      })
    return()=>{mounted=false}
  },[db,session.user.id])

  useEffect(()=>{
    if(!draft)return
    let active=true
    async function load(){
      const [p,t]=await Promise.all([
        db.from('autoclip_projects').select('id,title,kind,profile_id,settings')
          .eq('id',draft).eq('user_id',session.user.id).maybeSingle(),
        db.from('autoclip_project_timelines').select('document,revision')
          .eq('project_id',draft).eq('user_id',session.user.id).maybeSingle(),
      ])
      if(!active)return
      if(p.error||t.error)throw Error(p.error?.message||t.error?.message)
      if(!p.data||p.data.kind!=='music')throw Error('This music video project is unavailable.')
      setProjectId(draft!)
      setTitle(p.data.title)
      setProfileId(p.data.profile_id||'')
      await refresh(draft!)
      if(!active)return
      const document=t.data?.document
      if(document?.type==='music_video'){
        setDoc(document as Doc)
        setRevision(Number(t.data?.revision)||1)
        setSongId(document.song_id)
        setStyle(document.style)
        setLook(document.look)
        setSelected(document.shots[0]?.id||'')
        setCaptionsOn(!!document.captions_enabled)
      }
    }
    void load().catch(e=>{if(active)setError(String(e))})
    return()=>{active=false}
  },[draft,db,refresh,session.user.id])

  async function createDraft(file?:File):Promise<string>{
    if(projectId)return projectId
    const nextTitle=(title.trim()||file?.name.replace(/\.[^.]+$/,'')||'Untitled music video').slice(0,250)
    if(!nextTitle)throw Error('Enter a title for your music video.')
    const {data,error:failure}=await db.from('autoclip_projects')
      .insert({user_id:session.user.id,profile_id:profileId||null,title:nextTitle,
        kind:'music',status:'draft',settings:{workflow:'music_video',version:2}})
      .select('id').single()
    if(failure||!data)throw Error(failure?.message||'Unable to create music video project.')
    const id=String(data.id)
    setProjectId(id);setTitle(nextTitle)
    const next=new URLSearchParams(params)
    next.set('mode','music');next.set('draft',id)
    setParams(next,{replace:true,preventScrollReset:true})
    return id
  }

  async function queueFootage(selection:FileList|null,archive=false){
    const files=selection?Array.from(selection):[]
    if(!files.length)return
    setExtracting(true);setError('')
    try{
      let incoming:{file:File;origin:string}[]=[]
      if(archive){
        if(files.length!==1||!files[0].name.toLowerCase().endsWith('.zip'))
          throw Error('Select one ZIP archive.')
        if(files[0].size>250*1024*1024)
          throw Error('ZIP archives must be 250 MB or smaller. Upload larger videos directly.')
        const JSZip=(await import('jszip')).default
        const zip=await JSZip.loadAsync(files[0])
        const entries=Object.values(zip.files).filter(e=>!e.dir&&!e.name.startsWith('__MACOSX/')&&
          !e.name.split('/').at(-1)?.startsWith('.'))
        if(entries.some(e=>!VIDEO_FORMAT.test(e.name)))
          throw Error('The ZIP must contain only supported video files.')
        if(entries.length+queued.length+footage.length>12)
          throw Error('The editor currently supports a total of 12 videos.')
        for(const entry of entries){
          const blob=await entry.async('blob')
          if(!blob.size||blob.size>1024**3)throw Error(entry.name+': maximum 1 GiB per video.')
          const name=entry.name.split('/').pop()||'video.mp4'
          incoming.push({file:new File([blob],name,{type:blob.type||'video/mp4'}),origin:entry.name})
        }
      }else incoming=files.map(file=>({file,origin:file.name}))
      if(incoming.length+queued.length+footage.length>12)
        throw Error('The editor currently supports a total of 12 videos.')
      for(const x of incoming){
        if(!VIDEO_FORMAT.test(x.file.name)||!x.file.size||x.file.size>1024**3)
          throw Error(x.file.name+': unsupported format or video exceeds the 1 GiB limit.')
      }
      setQueued(previous=>[...previous,...incoming.map((item,i)=>({
        ...item,id:crypto.randomUUID(),
        clip:inferClip(item.origin,Math.min(12,previous.length+i+1))
      }))])
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setExtracting(false)}
  }
  async function upload(selection:FileList|File[]|null,kind:'audio'|'video'){
    // The native input is reset immediately after its change event. A FileList
    // is live, so snapshot File objects before the first awaited API call.
    const files=selection?Array.from(selection):[]
    if(!files.length||busy)return
    setBusy('upload');setError('');setNotice('');setQuote(null)
    try{
      if(!auth||!configured)
        throw Error('File selection works, but uploading needs the deployed AutoClip media API.')
      if(files.length>12)
        throw Error('Choose up to 12 video files in one upload.')
      if(kind==='audio'&&files.length!==1)
        throw Error('Choose a single finished song.')
      if(kind==='video'&&footage.length+files.length>12)
        throw Error('The current editor supports up to 12 video recordings.')
      const id=await createDraft(files[0])
      for(const file of files){
        if(!file.size||file.size>1024**3)
          throw Error(file.name+': maximum 1 GiB per file. Use a smaller source.')
        if(kind==='audio'&&!/\.(wav|mp3|flac|m4a|aac|aiff)$/i.test(file.name))
          throw Error('The finished song must be WAV, MP3, FLAC, M4A or AAC.')
        if(kind==='video'&&!/\.(mp4|mov|m4v|mkv|webm)$/i.test(file.name))
          throw Error('Choose supported MP4, MOV, MKV or WebM footage.')
        const ticket=await call<{bucket:string;path:string;token:string}>(
          session,'/v1/uploads','POST',{name:file.name})
        const sent=await auth.storage.from(ticket.bucket).uploadToSignedUrl(
          ticket.path,ticket.token,file,{contentType:file.type||'application/octet-stream'})
        if(sent.error)throw sent.error
        const created=await call<Source>(
          session,'/v1/studio/projects/'+id+'/recordings','POST',
          {path:ticket.path,name:file.name})
        if(created.media_type!==kind)
          throw Error(file.name+' was registered as '+created.media_type+
            '. Select an actual '+kind+' file.')
        if(kind==='audio')setSongId(created.id)
      }
      await refresh(id)
      if(kind==='video'){setQueued([]);setUploadOpen(false)}
      setNotice('Media registered and analyzed by the secure API. Your files stay private.')
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  async function draftOnly(){
    if(busy)return
    setBusy('draft');setError('')
    try{await createDraft();setNotice('Your music video project is saved.')}
    catch(e){setError(String(e))}
    finally{setBusy('')}
  }

  async function plan(){
    if(!canPlan||!projectId)return
    setBusy('plan');setError('');setNotice('');setQuote(null)
    setAnalysisProgress(0);setAnalysisPhase('Preparing source media and instructions')
    try{
      if(doc&&!window.confirm('Rebuilding the automatic edit will replace your existing manual edits. Continue?')){
        setAnalysisProgress(-1);return
      }
      setAnalysisProgress(10);setAnalysisPhase('Analyzing beats, source footage, and shot timing')
      const result=await call<{document:Doc;revision:number;captions_status:string;sync_review_count:number}>(
        session,'/v1/studio/projects/'+projectId+'/music/plan','POST',
        {song_id:songId,style,look,density,captions:captionsOn,lyrics_lrc:lyrics,
          roles,overwrite:!!doc})
      setAnalysisProgress(100);setAnalysisPhase('Timeline assembled, color grading calculated, and edit saved')
      setDoc(result.document)
      setRevision(result.revision);setDirty(false)
      setSelected(result.document.shots[0]?.id||'')
      setTime(0)
      setNotice('A '+fmt(result.document.duration)+' editable edit is ready. '+
        (result.sync_review_count?
          result.sync_review_count+' shots need performance-sync review.':'All synchronized sources analyzed.'))
      navigate('/music/editor/'+projectId,{replace:false})
    }catch(e){setAnalysisProgress(-1);setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  function updateDoc(change:(document:Doc)=>Doc){
    setDoc(current=>current?change(current):current)
    setDirty(true);setQuote(null)
  }
  function patchShot(id:string,patch:Partial<Shot>){
    updateDoc(current=>({...current,
      shots:current.shots.map(s=>s.id===id?{...s,...patch}:s)}))
  }
  function patchGrade(key:keyof Grade,value:number){
    if(!selectedShot)return
    patchShot(selectedShot.id,{grade:{...selectedShot.grade,[key]:value}})
  }
  function reorder(index:number,direction:number){
    updateDoc(current=>{
      const rows=[...current.shots]
      const next=index+direction
      if(next<0||next>=rows.length)return current
      ;[rows[index],rows[next]]=[rows[next],rows[index]]
      return {...current,shots:contiguous(rows)}
    })
  }
  function moveShot(fromId:string,toId:string){
    if(fromId===toId)return
    updateDoc(current=>{
      const shots=[...current.shots]
      const from=shots.findIndex(x=>x.id===fromId)
      const to=shots.findIndex(x=>x.id===toId)
      if(from<0||to<0)return current
      const [item]=shots.splice(from,1)
      shots.splice(to,0,item)
      return {...current,shots:contiguous(shots)}
    })
    setSelected(fromId)
  }
  function resize(index:number,value:number){
    updateDoc(current=>{
      if(index>=current.shots.length-1)return current
      const shots=current.shots.map(s=>({...s}))
      const first=shots[index],next=shots[index+1]
      if(value<first.start+.4||value>next.end-.4)return current
      first.end=value;next.start=value
      return {...current,shots}
    })
  }
  function split(index:number){
    updateDoc(current=>{
      const shots=current.shots.map(s=>({...s}))
      if(shots.length>=160)return current
      const shot=shots[index]
      if(shot.end-shot.start<1.2)return current
      const midpoint=+(time>shot.start+.6&&time<shot.end-.6?time:shot.start+(shot.end-shot.start)/2).toFixed(3)
      const second:{[key:string]:unknown}={...shot,id:crypto.randomUUID(),
        start:midpoint,source_start:+(shot.source_start+midpoint-shot.start).toFixed(3),
        transition:'cut',transition_seconds:0}
      shot.end=midpoint
      shots.splice(index+1,0,second as Shot)
      return {...current,shots}
    })
  }
  function updateCaption(id:string,key:keyof Cue,value:string|number){
    updateDoc(current=>({...current,captions:current.captions.map(c=>c.id===id?{...c,[key]:value}:c)}))
  }
  function addCaption(){
    updateDoc(current=>({...current,captions:[...current.captions,{
      id:crypto.randomUUID(),start:Math.min(time,current.duration-.2),
      end:Math.min(current.duration,time+2),text:'New lyric',
    }]}))
  }
  async function save(){
    if(!doc||!projectId||busy)return
    setBusy('save');setError('')
    try{
      const result=await call<{revision:number;document:Doc}>(
        session,'/v1/studio/projects/'+projectId+'/music/timeline','PUT',
        {revision,document:doc})
      setRevision(result.revision);setDoc(result.document);setDirty(false);setQuote(null)
      setNotice('All edits saved as a non-destructive music-video timeline.')
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  async function getQuote(){
    if(!doc||!projectId||dirty||busy)return
    setBusy('quote');setError('')
    try{
      const query=new URLSearchParams({
        resolution,aspect,codec,format:outputFormat,...computeBody(compute.selection),
      })
      const result=await call<Quote>(session,
        '/v1/studio/projects/'+projectId+'/music/quote?'+query)
      setQuote(result)
      setNotice(result.available?'Review the quote below before approving rendering.':
        'Your edit is saved. This output is currently unavailable on the selected processing option.')
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  async function render(){
    if(!quote?.available||!doc||!projectId||busy||dirty)return
    setBusy('render');setError('')
    try{
      const id=pendingId||crypto.randomUUID()
      setPendingId(id)
      const result=await call<{job_id:string;credits:number;status:string}>(
        session,'/v1/studio/projects/'+projectId+'/music/render','POST',{
          request_id:id,revision,max_credits:quote.total,
          resolution,codec,format:outputFormat,aspect,...computeBody(compute.selection),
        })
      setPendingId('')
      setQuote(null)
      setNotice('Render '+result.status+' · '+result.credits+' credits reserved. '+
        'Open your project to watch the actual worker and retrieve the finished video.')
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  useEffect(()=>{
    const v=video.current
    if(!v||!activeShot)return
    const target=Math.max(0,activeShot.source_start+time-activeShot.start)
    if(Math.abs((v.currentTime||0)-target)>.32){
      try{v.currentTime=target}catch{/* browser hasn't loaded source yet */}
    }
  },[time,activeShot?.id,activeShot?.source_start,activeShot?.start])
  useEffect(()=>{
    const v=video.current
    if(!v||!song.current)return
    if(!song.current.paused){void v.play().catch(()=>undefined)}
  },[activeShot?.source_id])
  useEffect(()=>{
    if(!codecOptions.includes(codec))setCodec(codecOptions[0])
  },[resolution,codec,codecOptions.join(',')])

  return <div className={"mv-studio studio-page ac-feature-page "+(editorOnly?"mv-edit-screen":"mv-setup-screen")}>
    <header className="mv-top">
      <div><span className="mv-eyebrow">CREATIVE STUDIO / MUSIC VIDEO</span>
        <h1>{editorOnly?(title||'Music video editor'):'Create your music video'}</h1>
        <p>{editorOnly?'Review your arranged footage, drag clips to reorder, trim cuts, refine color, and export.':
          'Add your finished song and footage. Choose an editing style, then build the first cut from your footage.'}</p></div>
      <div className="mv-top-actions">
        {editorOnly?<Link className="btn btn-ghost" to={'/new?mode=music&draft='+projectId}>
          ← Creative setup</Link>:<button className="btn btn-ghost" disabled={!!busy||!!projectId}
          onClick={()=>{void draftOnly()}}>Save project draft</button>}
        {!editorOnly&&doc&&projectId&&<Link className="btn btn-primary" to={'/music/editor/'+projectId}>
          Open timeline editor</Link>}
        <Link className="btn btn-ghost" to="/projects">My projects</Link>
      </div>
    </header>
    {!editorOnly&&<nav className="mv-steps" aria-label="Music video production stages">
      {['1 · Source footage','2 · Creative direction','3 · Refine the edit','4 · Final render'].map(step=>
        <span key={step}>{step}</span>)}
    </nav>}
    {(error||notice)&&<div className={'mv-feedback '+(error?'mv-error':'')}
      role={error?'alert':'status'}>{error||notice}</div>}
    {editorOnly&&!doc&&<div className="mv-feedback" role="status">Loading the saved edit.
      If this project does not have an arranged timeline yet, return to
      <Link to={'/new?mode=music&draft='+projectId}> Creative setup</Link> and create one.</div>}
    <div className="mv-layout">
      <aside className="mv-panel mv-assets">
        <div className="mv-section-head"><h2>{editorOnly?'Media browser':'Source media'}</h2><span>{sources.length}/13</span></div>
        {editorOnly&&<p className="mv-muted">Select a take to assign it to the highlighted timeline shot.</p>}
        {editorOnly&&<div className="mv-browser-grid">{footage.map((f,i)=>
          <button type="button" key={f.id} className={'mv-browser-clip '+(selectedShot?.source_id===f.id?'is-active':'')}
            title={f.name} disabled={!selectedShot} onClick={()=>selectedShot&&patchShot(selectedShot.id,{source_id:f.id})}>
            <span className="mv-browser-image">{signed[f.id]&&<video src={signed[f.id]} preload="metadata" muted playsInline/>}</span>
            <strong>{f.name}</strong><small>Take {i+1} · {fmt(f.duration_seconds)}</small>
          </button>)}</div>}
        <label className="mv-field">Project name
          <input maxLength={250} value={title} onChange={e=>setTitle(e.target.value)}
            placeholder="My new music video" disabled={!!projectId}/></label>
        <label className="mv-field">Artist profile
          <select value={profileId} onChange={e=>setProfileId(e.target.value)} disabled={!!projectId}>
            <option value="">My account</option>{profiles.map(p=>
              <option key={p.id} value={p.id}>{p.name}</option>)}
          </select></label>
        <div className="mv-media-group">
          <div className="mv-source-title"><strong>Master song</strong><small>One finished WAV / MP3</small></div>
          <button type="button" className="btn btn-ghost mv-file-select"
            disabled={!!busy} onClick={()=>inputs.current?.click()}>+ Upload song</button>
          <input ref={inputs} hidden type="file" accept="audio/*,.wav,.mp3,.m4a,.flac,.aac,.aiff"
            aria-label="Choose finished song from your device"
            onChange={e=>{void upload(e.target.files,'audio');e.target.value=''}}/>
          {audio.length>0&&<select aria-label="Choose master song" value={songId}
            onChange={e=>setSongId(e.target.value)}>
            {audio.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}
          </select>}
          {audio.find(s=>s.id===songId)&&<small className="mv-caption">
            Master audio · {fmt(audio.find(s=>s.id===songId)!.duration_seconds)}</small>}
        </div>
        <div className="mv-media-group">
          <div className="mv-source-title"><strong>Footage library</strong>
            <small>Performance + B-roll · up to 12 videos</small></div>
          <button type="button" className="btn btn-ghost mv-file-select"
            disabled={!!busy||footage.length>=12} onClick={()=>setUploadOpen(true)}>
            + Add videos / mass upload</button>
          <div className="mv-source-list">{footage.map((f,i)=>
            <div className="mv-source" key={f.id}>
              <div className="mv-source-icon">{String(i+1).padStart(2,'0')}</div>
              <div className="mv-source-body"><strong title={f.name}>{f.name}</strong>
                <small>{fmt(f.duration_seconds)} · {f.width}×{f.height}</small>
                <select aria-label={'Type of footage for '+f.name}
                  value={roles[f.id]||'performance'}
                  onChange={e=>setRoles(old=>({...old,[f.id]:e.target.value as 'performance'|'broll'}))}>
                  <option value="performance">Artist performance</option>
                  <option value="broll">B-roll / atmosphere</option>
                </select>
              </div>
            </div>)}</div>
          {!footage.length&&<div className="mv-empty">Add different camera takes, closeups,
            scenery or narrative B-roll. Each file remains separate.</div>}
        </div>
      </aside>
      <main className="mv-main">
        <section className="mv-panel mv-director">
          <div className="mv-section-head"><h2>Editing direction</h2>
            <span>Beat + scene analysis</span></div>
          <div className="mv-director-grid">
            <label className="mv-field">Color direction
              <select value={look} onChange={e=>setLook(e.target.value)}>
                {LOOKS.map(x=><option key={x[0]} value={x[0]}>{x[1]}</option>)}
              </select></label>
            <div className="mv-field">
              <div className="mv-intensity-title">
                <label htmlFor="mv-intensity">Editing intensity · {density.toFixed(1)}×</label>
                <button type="button" className="mv-info" aria-label="Explain editing intensity"
                  aria-expanded={intensityInfo} aria-controls="mv-intensity-help"
                  onClick={()=>setIntensityInfo(value=>!value)}>i</button>
              </div>
              {intensityInfo&&<p id="mv-intensity-help" className="mv-info-text">
                Editing intensity determines how often the automatic edit changes shots in sync with the beat.
                0.6× means longer, calmer shots; 1.0× is balanced; 1.6× means quicker,
                more energetic cuts. It doesn't speed up the music or require every take.
              </p>}
              <input id="mv-intensity" type="range" min=".6" max="1.6" step=".1"
                value={density} onChange={e=>setDensity(Number(e.target.value))}/>
            </div>
          </div>
          <label className="mv-check"><input type="checkbox" checked={captionsOn}
            onChange={e=>setCaptionsOn(e.target.checked)}/> Include timed lyric captions</label>
          {captionsOn&&<label className="mv-field">Timed lyrics (LRC)
            <textarea value={lyrics} rows={3} onChange={e=>setLyrics(e.target.value)}
              placeholder={'[00:08.25]First lyric line\n[00:11.80]Next lyric line'}/>
            <small>Use timestamps so the words match the actual studio vocals.
              Untimed lyrics won't be invented or charged as captions.</small></label>}
          <div className="mv-actions"><button type="button" className="btn btn-primary"
            disabled={!canPlan} onClick={()=>{void plan()}}>
            {busy==='plan'?'Analyzing actual footage…':doc?'Rebuild automatic edit':'Analyze & create edit'}
          </button>
          {doc&&<span className="mv-muted">{doc.shots.length} shots ·
            {doc.beat_analysis.bpm?(' '+doc.beat_analysis.bpm+' BPM detected'):' Beat alignment uncertain'}
          </span>}</div>
          {analysisProgress>=0&&<div className="mv-analysis" role="status" aria-live="polite">
            <div className="mv-analysis-label"><strong>{analysisProgress===100?'Edit ready':'Creating your automatic edit'}</strong>
              <output>{analysisProgress}%</output></div>
            <progress max={100} value={analysisProgress}/>
            <p>{analysisPhase}</p>
            <ol><li>Analyze audio beats and camera footage</li><li>Arrange shots and remove unused material</li>
              <li>Calculate transitions and adaptive color per shot</li><li>Save the editable timeline</li></ol>
            {analysisProgress<100&&<small>Actual server processing is running. Progress advances to 100%
              when the completed edit is returned; intermediate steps are not streamed by the API.</small>}
          </div>}
        </section>
        <section className="mv-panel mv-styles">
          <div className="mv-section-head"><h2>Choose your editing style</h2><span>14 creative directions</span></div>
          <div className="mv-field">
            <div className="mv-style-cards" role="group" aria-label="Music video editing styles">
              {STYLES.map((entry,i)=><button type="button" key={entry[0]}
                className={'mv-style-card '+(style===entry[0]?'is-selected':'')}
                aria-pressed={style===entry[0]} onClick={()=>setStyle(entry[0])}>
                <span className="mv-style-example mv-style-photo"
                  role="img" aria-label={entry[1]+' style example'}
                  style={{backgroundPosition:(i%7)*(100/6)+'% '+Math.floor(i/7)*100+'%'}}/>
                <strong>{entry[1]}</strong><small>{entry[2]}</small>
              </button>)}
            </div>
            <small>These sample images help visualize each direction. Actual editing uses your own footage.</small>
          </div>
        </section>
        <section className="mv-panel mv-preview">
          <div className="mv-section-head"><h2>Music video preview</h2>
            <span>{doc?fmt(time)+' / '+fmt(doc.duration):'Awaiting footage'}</span></div>
          <div className="mv-preview-frame" data-aspect={aspect}>
            {doc&&activeShot&&signed[activeShot.source_id]?
              <video ref={video} key={activeShot.source_id}
                className="mv-video" src={signed[activeShot.source_id]}
                playsInline muted preload="auto" aria-label="Preview selected camera take"
                style={{filter:filterCss(activeShot.grade)}}/>:
              <div className="mv-preview-empty"><strong>YOUR EDIT STARTS HERE</strong>
                <p>Upload a finished song and camera footage, then arrange them into a complete cut.</p></div>}
            {doc?.captions_enabled&&doc.captions.find(c=>c.start<=time&&time<c.end)&&
              <div className="mv-preview-caption">
                {doc.captions.find(c=>c.start<=time&&time<c.end)?.text}</div>}
          </div>
          <div className="mv-transport" aria-label="Music video playback controls">
            <button type="button" className="mv-transport-button" aria-label={playing?'Pause preview':'Play preview'}
              disabled={!doc||!signed[songId]} onClick={()=>{
                const audio=song.current
                if(!audio)return
                if(audio.paused)void audio.play().catch(()=>setPlaying(false))
                else audio.pause()
              }}>{playing?'❚❚ Pause':'▶ Play'}</button>
            <button type="button" className="mv-transport-button" aria-label="Stop preview"
              disabled={!doc||!signed[songId]} onClick={()=>{
                if(song.current){song.current.pause();song.current.currentTime=0}
                if(video.current){video.current.pause();video.current.currentTime=0}
                setTime(0);setPlaying(false)
              }}>■ Stop</button>
            <span className="mv-transport-time" aria-live="off">
              {fmt(time)} / {doc?fmt(doc.duration):'0:00'}
            </span>
            <span className="mv-transport-hint">{doc?'Preview follows your song timeline':'Upload footage and a song to enable playback'}</span>
          </div>
          {signed[songId]&&<audio ref={song} controls preload="metadata"
            src={signed[songId]} className="mv-audio"
            onPlay={()=>{setPlaying(true);void video.current?.play().catch(()=>undefined)}}
            onTimeUpdate={e=>setTime(e.currentTarget.currentTime)}
            onEnded={()=>{setPlaying(false);video.current?.pause()}}
            onPause={()=>{setPlaying(false);video.current?.pause()}}/>}
          {doc?.beat_analysis?.rms?.length?
            <div className="mv-waveform" role="img" aria-label="Measured music amplitude waveform">
              {doc.beat_analysis.rms.map((amp,i)=><div key={i}
                style={{height:Math.max(4,Math.min(40,4+amp*180))+'px'}}/>)
              }</div>:null}
          {doc&&<input className="mv-scrub" type="range" min="0" max={doc.duration}
            step=".05" value={Math.min(time,doc.duration)} aria-label="Scrub music timeline"
            onChange={e=>{setTime(Number(e.target.value));if(song.current)
              song.current.currentTime=Number(e.target.value)}}/>}
          <div className="mv-preview-note">The browser previews original camera files with
            approximate grading. Final transitions, overlays, high-resolution color processing
            and lyric burn-in are calculated by the actual render worker.</div>
        </section>
        {doc&&<section className="mv-panel mv-timeline">
          <div className="mv-section-head"><h2>Magnetic timeline</h2>
            <div className="mv-row"><label className="mv-zoom">Zoom
              <input aria-label="Timeline zoom" type="range" min="8" max="44" step="2"
                value={timelineZoom} onChange={e=>setTimelineZoom(Number(e.target.value))}/>
            </label><span>Revision {revision}</span>
              <button className="btn btn-ghost" disabled={!dirty||!!busy}
                onClick={()=>{void save()}}>{busy==='save'?'Saving…':'Save edits'}</button></div></div>
          {editorOnly&&<p className="mv-muted">Magnetic primary storyline: drag shots to reorder.
            Neighboring shots close gaps automatically. Select a shot to split or trim its cut point.</p>}
          <div className="mv-timeline-scroll"><div className="mv-time-ruler"
              style={{width:Math.max(760,doc.duration*timelineZoom)}}>
              {Array.from({length:Math.floor(doc.duration/10)+1},(_,i)=>
                <span key={i} style={{left:i*10*timelineZoom}}>{fmt(i*10)}</span>)}
            </div><div className="mv-time-grid" style={{width:Math.max(760,doc.duration*timelineZoom)}}>
            {doc.shots.map((shot,i)=><button key={shot.id} draggable
              onDragStart={e=>{setDragged(shot.id);e.dataTransfer.effectAllowed='move';
                e.dataTransfer.setData('text/plain',shot.id)}}
              onDragOver={e=>{e.preventDefault();e.dataTransfer.dropEffect='move'}}
              onDrop={e=>{e.preventDefault();const from=e.dataTransfer.getData('text/plain')||dragged;
                if(from)moveShot(from,shot.id);setDragged('')}}
              onDragEnd={()=>setDragged('')}
              className={'mv-track-clip '+(dragged===shot.id?'is-dragged ':'')+
                (selectedShot?.id===shot.id?'is-selected':'')}
              style={{flexGrow:Math.max(.1,shot.end-shot.start),flexBasis:0,minWidth:32}}
              title={fmt(shot.start)+' to '+fmt(shot.end)}
              onClick={()=>{setSelected(shot.id);setTime(shot.start);
                if(song.current)song.current.currentTime=shot.start}}>
              <span>{i+1} · {footage.find(f=>f.id===shot.source_id)?.name||'Shot'}</span>
              <strong>{shot.transition==='cut'?'CUT':shot.transition.toUpperCase()}</strong>
            </button>)}
          </div></div>
          {editorOnly&&<div className="mv-audio-track"><span>♫ Master song</span>
            <div className="mv-audio-track-wave">{Array.from({length:96},(_,i)=>
              <i key={i} style={{height:(20+(doc.beat_analysis.rms[i%Math.max(1,doc.beat_analysis.rms.length)]||.2)*58)+'%'}}/>)}</div>
          </div>}
          <div className="mv-shot-table">
            {doc.shots.map((s,i)=><div key={s.id} className={'mv-shot-row '+(selectedShot?.id===s.id?'active':'')}>
              <button className="mv-shot-index" onClick={()=>setSelected(s.id)}
                aria-label={String(i+1).padStart(2,'0')+' · Edit shot'}>{String(i+1).padStart(2,'0')}</button>
              <div className="mv-shot-source">
                <select aria-label={'Footage for shot '+(i+1)} value={s.source_id}
                  onChange={e=>patchShot(s.id,{source_id:e.target.value})}>
                  {footage.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}
                </select><small>{fmt(s.start)} – {fmt(s.end)} · {s.sync}</small></div>
              <select className="mv-transition" aria-label={'Transition for shot '+(i+1)}
                disabled={i===0} value={s.transition}
                onChange={e=>patchShot(s.id,{transition:e.target.value,
                  transition_seconds:e.target.value==='cut'?0:.25})}>
                {TRANSITIONS.map(x=><option key={x[0]} value={x[0]}>{x[1]}</option>)}
              </select>
              <div className="mv-shot-tools">
                <button aria-label={'Move shot '+(i+1)+' earlier'} disabled={i===0}
                  onClick={()=>reorder(i,-1)}>↑</button>
                <button aria-label={'Move shot '+(i+1)+' later'} disabled={i===doc.shots.length-1}
                  onClick={()=>reorder(i,1)}>↓</button>
                <button aria-label={'Split shot '+(i+1)} onClick={()=>split(i)}>Split</button>
              </div>
            </div>)}
          </div>
        </section>}
      </main>
      <aside className="mv-panel mv-inspector">
        <div className="mv-section-head"><h2>Inspector</h2><span>Per-shot settings</span></div>
        {selectedShot&&doc?<div className="mv-inspector-fields">
          <strong>Shot {doc.shots.indexOf(selectedShot)+1}</strong>
          <label className="mv-field">Source in-point (seconds)
            <input type="number" step=".05" min="0" value={selectedShot.source_start}
              onChange={e=>patchShot(selectedShot.id,{source_start:Number(e.target.value)})}/></label>
          {doc.shots.indexOf(selectedShot)<doc.shots.length-1&&
            <label className="mv-field">Cut to next shot (song seconds)
              <input type="number" step=".1" min={selectedShot.start+.4}
                max={doc.shots[doc.shots.indexOf(selectedShot)+1].end-.4}
                value={selectedShot.end}
                onChange={e=>resize(doc.shots.indexOf(selectedShot),Number(e.target.value))}/></label>}
          {editorOnly&&doc.shots.indexOf(selectedShot)<doc.shots.length-1&&
            <label className="mv-slider">Magnetic trim — adjacent clips snap together
              <input type="range" min={selectedShot.start+.4}
                max={doc.shots[doc.shots.indexOf(selectedShot)+1].end-.4}
                step=".05" value={selectedShot.end}
                onChange={e=>resize(doc.shots.indexOf(selectedShot),Number(e.target.value))}/>
            </label>}
          <div className="mv-section-head"><h3>Adaptive color grade</h3>
            <span>{selectedShot.grade.look}</span></div>
          {([
            ['exposure','Exposure',-.14,.14,.01],
            ['contrast','Contrast',.75,1.25,.02],
            ['saturation','Color intensity',.5,1.6,.05],
            ['gamma','Midtones',.85,1.15,.01],
            ['warmth','Warm / cool',-.1,.1,.01],
          ] as const).map(([key,name,min,max,step])=>
            <label className="mv-slider" key={key}><span>{name}
              <output>{Number(selectedShot.grade[key]).toFixed(2)}</output></span>
              <input type="range" min={min} max={max} step={step}
                value={selectedShot.grade[key]}
                onChange={e=>patchGrade(key,Number(e.target.value))}/></label>)}
          <p className="mv-muted">Each camera was measured separately. These are its
            actual color corrections, not a static grade stamped on every source.</p>
        </div>:<p className="mv-muted">Select a shot to adjust its cut, source
          in-point and individual color grade.</p>}
        {doc&&<div className="mv-lyrics"><div className="mv-section-head">
          <h3>Timed lyrics</h3><button className="btn btn-ghost"
            onClick={addCaption} disabled={doc.captions.length>=160}>+ Cue</button></div>
          <label className="mv-check"><input type="checkbox" checked={doc.captions_enabled}
            onChange={e=>updateDoc(old=>({...old,captions_enabled:e.target.checked}))}/>
            Burn lyrics into export</label>
          {doc.captions.map(c=><div className="mv-cue" key={c.id}>
            <div className="mv-row"><label>Start <input type="number" step=".05"
              min="0" max={doc.duration} value={c.start}
              onChange={e=>updateCaption(c.id,'start',Number(e.target.value))}/></label>
              <label>End <input type="number" step=".05"
              min="0" max={doc.duration} value={c.end}
              onChange={e=>updateCaption(c.id,'end',Number(e.target.value))}/></label>
              <button aria-label="Remove this lyric cue"
                onClick={()=>updateDoc(old=>({...old,captions:old.captions.filter(x=>x.id!==c.id)}))}>×</button></div>
            <textarea aria-label="Lyric text" rows={2} value={c.text}
              onChange={e=>updateCaption(c.id,'text',e.target.value)}/>
          </div>)}
        </div>}
        <div className="mv-export">
          <div className="mv-section-head"><h2>Render & export</h2>
            <span>Review cost first</span></div>
          <ProcessingPanel disabled={!!busy}/>
          <label className="mv-field">Resolution
            <select value={resolution} onChange={e=>{setResolution(e.target.value);setQuote(null)}}>
              {RESOLUTIONS.map(r=><option key={r[0]} value={r[0]}>{r[1]}</option>)}
            </select></label>
          <label className="mv-field">Aspect ratio
            <select value={aspect} onChange={e=>{setAspect(e.target.value);setQuote(null)}}>
              {ASPECTS.map(r=><option key={r[0]} value={r[0]}>{r[1]}</option>)}
            </select></label>
          <label className="mv-field">Format / codec
            <select value={codec} onChange={e=>{setCodec(e.target.value);setQuote(null)}}>
              {codecOptions.map(c=><option key={c} value={c}>{c==='vp9'?'WebM · VP9':
                c==='hevc'?'MP4 · HEVC / H.265':'MP4 · H.264'}</option>)}
            </select></label>
          <button className="btn btn-ghost mv-wide" disabled={!doc||dirty||!!busy||!compute.ready}
            onClick={()=>{void getQuote()}}>
            {busy==='quote'?'Calculating…':'Calculate exact render quote'}</button>
          {dirty&&<p className="mv-muted">Save your timeline before requesting a new quote.</p>}
          {quote&&<div className="mv-quote">
            <strong>{quote.total.toLocaleString()} {compute.selection.compute_target==='local'?'cloud processing credits · Local':'credits'}</strong>
            <small>{quote.width} × {quote.height} · {quote.minutes} minute(s)</small>
            <dl><div><dt>Encoding / rendering</dt><dd>{quote.render}</dd></div>
              <div><dt>Per-shot color</dt><dd>{quote.shot_grading}</dd></div>
              <div><dt>Timed lyrics</dt><dd>{quote.lyric_captions}</dd></div>
              <div><dt>Dense edits</dt><dd>{quote.dense_editing}</dd></div></dl>
            <button className="btn btn-primary mv-wide" disabled={!quote.available||!!busy}
              onClick={()=>{void render()}}>Confirm & render video</button>
            {!quote.available&&<p className="mv-muted">This output is unavailable on the selected processing option. Choose another output or connected computer. Your edit can still be saved.</p>}
          </div>}
          {!configured&&<p className="mv-muted">The processing connection is temporarily unavailable. No credits are charged while editing.</p>}
        </div>
      </aside>
    </div>
    {uploadOpen&&<div className="mv-modal-backdrop" onMouseDown={e=>{
      if(e.target===e.currentTarget&&!busy&&!extracting)setUploadOpen(false)}}>
      <section className="mv-modal" role="dialog" aria-modal="true" aria-labelledby="mv-upload-title">
        <div className="mv-section-head"><h2 id="mv-upload-title">Add video footage</h2>
          <button type="button" className="mv-modal-close" aria-label="Close upload window"
            disabled={!!busy||extracting} onClick={()=>setUploadOpen(false)}>×</button></div>
        <p className="mv-muted">Label shots Clip 1, Clip 2, Clip 3, etc. For multiple recordings
          of the same shot, assign the same clip number to each take. The automatic edit can select
          a version or use sections from different takes in the final edit. You can adjust
          shot selections on the timeline afterwards.</p>
        <div className="mv-modal-options">
          <button type="button" className="btn btn-ghost" disabled={!!busy||extracting}
            onClick={()=>media.current?.click()}>+ Mass upload videos</button>
          <button type="button" className="btn btn-ghost" disabled={!!busy||extracting}
            onClick={()=>zipInput.current?.click()}>+ Upload ZIP folder</button>
        </div>
        <input ref={media} hidden type="file" multiple accept="video/*,.mp4,.mov,.m4v,.mkv,.webm"
          aria-label="Choose multiple video files"
          onChange={e=>{void queueFootage(e.target.files);e.target.value=''}}/>
        <input ref={zipInput} hidden type="file" accept=".zip,application/zip"
          aria-label="Choose a ZIP folder of video files"
          onChange={e=>{void queueFootage(e.target.files,true);e.target.value=''}}/>
        <p className="mv-muted">Select several videos at once, or upload a ZIP with folders such as
          Clip 1/Take A.mp4 and Clip 1/Take B.mp4. Folder names suggest clip groups automatically.
          Review and edit each label before uploading. Limit: 12 videos total, 1 GiB each;
          ZIP archive up to 250 MB.</p>
        {error&&<p role="alert" className="mv-feedback mv-error">{error}</p>}
        {extracting&&<p role="status" className="mv-muted">Reading video files…</p>}
        {queued.length>0&&<div className="mv-staged-list" aria-label="Selected footage">
          {queued.map(item=><div className="mv-staged-row" key={item.id}>
            <div><strong>{item.file.name}</strong><small>{item.origin}</small></div>
            <label>Clip group
              <select value={item.clip} aria-label={'Clip group for '+item.file.name}
                onChange={e=>setQueued(old=>old.map(x=>x.id===item.id?
                  {...x,clip:Number(e.target.value)}:x))}>
                {Array.from({length:12},(_,n)=><option key={n} value={n+1}>Clip {n+1}</option>)}
              </select></label>
            <button type="button" className="mv-modal-close" disabled={!!busy}
              aria-label={'Remove '+item.file.name}
              onClick={()=>setQueued(old=>old.filter(x=>x.id!==item.id))}>×</button>
          </div>)}
        </div>}
        <div className="mv-modal-footer"><span className="mv-muted">
          {footage.length+queued.length} / 12 videos · {new Set(queued.map(x=>x.clip)).size} clip groups
        </span><button type="button" className="btn btn-primary"
          disabled={!queued.length||!!busy||extracting} onClick={()=>{
            const counts:Record<number,number>={}
            const files=queued.map(item=>{
              counts[item.clip]=(counts[item.clip]||0)+1
              return new File([item.file],
                'Clip '+item.clip+' - Take '+counts[item.clip]+' - '+item.file.name,
                {type:item.file.type||'video/mp4'})
            })
            void upload(files,'video')
          }}>{busy==='upload'?'Uploading…':'Upload '+queued.length+' video(s)'}</button></div>
      </section>
    </div>}
    {projectId&&<section className="mv-cover-section">
      <ProjectThumbnailPicker projectId={projectId} compact hasVideo={!!doc}/>
    </section>}
  </div>
}
