import {useCallback,useEffect,useRef,useState,type ChangeEvent,type FormEvent} from 'react'
import {Link,useNavigate,useSearchParams} from 'react-router-dom'
import {MediaPicker,emptyMix,type MediaMix} from './CloudMediaLibrary'
import {cloudDatabase,useCloudSession} from './CloudData'
import {auth,call,configured} from './client'
import {ProjectThumbnailPicker} from './ProjectThumbnailPicker'
import './studio-media.css'

export type InputSlot = {
  id:string;user_id:string;project_id:string;kind:'camera'|'microphone';
  label:string;position:number;recording_id:string|null;
  target_camera_id:string|null;mix_role:'off'|'shared'|'linked'|'voice';
  created_at:string
}
export type TrackInfo={
  id:string;name:string;media_type:'video'|'audio';audio_count:number;duration_seconds:number;
  width:number;height:number;size_bytes:number;offset_seconds:number|null;storage_path:string
}
type Profile={id:string;name:string;active:boolean}
export type PodcastSetup={
  main:string;remove_silence:boolean;min_silence:number;threshold_db:number;
  padding:number;min_speaker_seconds:number;rotate_shared:boolean;angle_seconds:number;
  captions_enabled:boolean;production:MediaMix
}
export const podcastDefaults:PodcastSetup={
  main:'',remove_silence:true,min_silence:.85,threshold_db:-40,
  padding:.14,min_speaker_seconds:2.2,rotate_shared:false,
  angle_seconds:16,captions_enabled:true,production:emptyMix,
}
function humanTime(n:number){return new Date(Math.max(0,Math.floor(n))*1000).toISOString().slice(11,19)}

export function CloudPodcastCreatorV2(){
  const session=useCloudSession(),db=cloudDatabase(),navigate=useNavigate()
  const [params,setParams]=useSearchParams()
  const draftId=params.get('draft')
  const [projectId,setProjectId]=useState('')
  const [title,setTitle]=useState('')
  const [profiles,setProfiles]=useState<Profile[]>([]),[profileId,setProfileId]=useState('')
  const [slots,setSlots]=useState<InputSlot[]>([]),[recordings,setRecordings]=useState<TrackInfo[]>([])
  const [primarySlot,setPrimarySlot]=useState('')
  const [settings,setSettings]=useState<PodcastSetup>(podcastDefaults)
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [loading,setLoading]=useState(!!draftId),[preview,setPreview]=useState<{url:string;kind:string}|null>(null)
  const readyForAutosave=useRef(false)
  const hasDraft=!!projectId
  const byId=(slot:InputSlot)=>recordings.find(r=>r.id===slot.recording_id)
  const cams=slots.filter(s=>s.kind==='camera')
  const camerasReady=cams.filter(s=>byId(s))
  const readyInputs=slots.filter(s=>byId(s))
  const rolesOn=readyInputs.filter(s=>s.mix_role!=='off'&&!!byId(s)?.audio_count)
  const mainCandidate=readyInputs.find(s=>s.id===primarySlot)
  const allowsAudio=rolesOn.length>0
  const canCreate=Boolean(title.trim()&&hasDraft&&mainCandidate
    &&(camerasReady.length===0||mainCandidate.kind==='camera')
    &&allowsAudio&&!busy)
  const refresh=useCallback(async(id:string)=>{
    const [a,b]=await Promise.all([
      db.from('autoclip_podcast_inputs').select('*').eq('user_id',session.user.id)
        .eq('project_id',id).order('position',{ascending:true}).order('created_at',{ascending:true}),
      db.from('autoclip_project_recordings')
        .select('id,name,media_type,audio_count,duration_seconds,width,height,size_bytes,offset_seconds,storage_path')
        .eq('user_id',session.user.id).eq('project_id',id),
    ])
    if(a.error||b.error)throw Error(a.error?.message||b.error?.message)
    setSlots((a.data||[]) as InputSlot[])
    setRecordings((b.data||[]) as TrackInfo[])
    const available=(a.data||[]) as InputSlot[]
    const uploaded=available.filter(s=>(b.data||[]).some(r=>r.id===s.recording_id))
    const best=uploaded.find(s=>s.kind==='camera')||uploaded[0]
    setPrimarySlot(current=>current&&available.some(s=>s.id===current&&s.recording_id)?current:best?.id||'')
  },[db,session.user.id])
  useEffect(()=>{
    let active=true
    void db.from('autoclip_profiles').select('id,name,active')
      .eq('user_id',session.user.id).order('created_at',{ascending:false})
      .then(({data})=>{
        if(!active)return
        const list=(data||[]) as Profile[]
        setProfiles(list)
        setProfileId(p=>p||list.find(v=>v.active)?.id||list[0]?.id||'')
      })
    return()=>{active=false}
  },[db,session.user.id])
  useEffect(()=>{
    let active=true
    readyForAutosave.current=false
    if(!draftId){setLoading(false);return}
    setLoading(true)
    async function load(){
      const currentDraft=draftId as string
      const [project,episode]=await Promise.all([
        db.from('autoclip_projects').select('id,title,kind,profile_id,settings')
          .eq('user_id',session.user.id).eq('id',currentDraft).maybeSingle(),
        db.from('autoclip_podcast_episodes').select('id')
          .eq('user_id',session.user.id).eq('project_id',currentDraft).limit(1),
      ])
      if(!active)return
      if(project.error||episode.error)throw Error(project.error?.message||episode.error?.message)
      if(!project.data||project.data.kind!=='podcast')throw Error('Podcast setup not found.')
      if(episode.data?.length){navigate('/projects/'+currentDraft,{replace:true});return}
      setProjectId(currentDraft);setTitle(project.data.title)
      setProfileId(project.data.profile_id||'')
      setSettings({...podcastDefaults,...(project.data.settings||{})})
      await refresh(currentDraft)
      if(active)readyForAutosave.current=true
    }
    void load().catch(e=>{if(active)setError(String(e))})
      .finally(()=>{if(active)setLoading(false)})
    return()=>{active=false}
  },[db,draftId,refresh,session.user.id,navigate])
  function patch<K extends keyof PodcastSetup>(key:K,value:PodcastSetup[K]){
    setSettings(old=>({...old,[key]:value}))
  }
  useEffect(()=>{
    if(!projectId||!readyForAutosave.current||loading)return
    const handler=window.setTimeout(()=>{
      const main=slots.find(s=>s.id===primarySlot)
      const source=recordings.find(r=>r.id===main?.recording_id)
      const values={...settings,main:source?.id||''}
      void db.from('autoclip_projects').update({title:title.trim()||'Untitled podcast',settings:values})
        .eq('user_id',session.user.id).eq('id',projectId)
        .then(({error:failure})=>{if(failure)setError(failure.message)})
    },700)
    return()=>window.clearTimeout(handler)
  },[db,loading,primarySlot,projectId,recordings,session.user.id,settings,slots,title])
  async function makeDraft(){
    if(projectId)return projectId
    if(!title.trim())throw Error('Enter the episode name before adding cameras or microphones.')
    const {data,error:failure}=await db.from('autoclip_projects')
      .insert({user_id:session.user.id,profile_id:profileId||null,
        title:title.trim(),kind:'podcast',status:'draft',settings:podcastDefaults})
      .select('id').single()
    if(failure)throw failure
    const id=String(data.id)
    const {error:inputsError}=await db.from('autoclip_podcast_inputs').insert([
      {user_id:session.user.id,project_id:id,kind:'camera',label:'Camera 1',position:0,mix_role:'off'},
      {user_id:session.user.id,project_id:id,kind:'microphone',label:'Microphone 1',position:1,mix_role:'off'},
    ])
    if(inputsError)throw inputsError
    setProjectId(id)
    await refresh(id)
    const next=new URLSearchParams(params);next.set('mode','podcast');next.set('draft',id)
    setParams(next,{replace:true,preventScrollReset:true})
    readyForAutosave.current=true
    return id
  }
  async function addSlot(kind:InputSlot['kind']){
    if(busy)return
    setBusy('slot');setError('');setNotice('')
    try{
      if(!projectId){await makeDraft();setNotice('Camera 1 and Microphone 1 are ready. Rename them or add more inputs.');return}
      if(slots.length>=64)throw Error('The current processing worker supports up to 64 combined inputs per episode.')
      const index=slots.filter(s=>s.kind===kind).length+1
      const {error:failure}=await db.from('autoclip_podcast_inputs').insert({
        user_id:session.user.id,project_id:projectId,kind,
        label:(kind==='camera'?'Camera ':'Microphone ')+index,
        position:slots.length,mix_role:'off',
      })
      if(failure)throw failure
      await refresh(projectId)
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  async function editSlot(slot:InputSlot,values:Partial<Pick<InputSlot,'label'|'mix_role'|'target_camera_id'>>){
    if(busy)return
    setBusy(slot.id);setError('');setNotice('')
    try{
      if(values.label!==undefined&&!(values.label.trim().length>=1&&values.label.trim().length<=100))
        throw Error('Use a name between 1 and 100 characters.')
      const {error:failure}=await db.from('autoclip_podcast_inputs')
        .update(values).eq('id',slot.id).eq('user_id',session.user.id)
      if(failure)throw failure
      await refresh(projectId)
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  // The browser/phone file chooser is activated synchronously by the native
  // <input type=file>. Never wait for a network call before opening it: iOS
  // and Android revoke transient user activation after an async boundary.
  // The secure API remains mandatory for uploading or registering media.
  async function uploadRecording(slot:InputSlot,file:File,id:string){
    if(!configured||!auth)
      throw Error('The secure media upload API is not deployed. The file chooser works, but uploading requires VITE_CLOUD_API_URL and a live AutoClip API.')
    if(slot.recording_id)throw Error('Delete this recording first to replace it.')
    if(file.size<1||file.size>1024**3)
      throw Error('Each camera or microphone file must be larger than zero and at most 1 GiB. Larger media needs the resumable importer.')
    const ticket=await call<{bucket:string;path:string;token:string}>(
      session,'/v1/uploads','POST',{name:file.name})
    const sent=await auth.storage.from(ticket.bucket).uploadToSignedUrl(
      ticket.path,ticket.token,file,{contentType:file.type||'application/octet-stream'})
    if(sent.error)throw sent.error
    const registered=await call<TrackInfo>(
      session,'/v1/studio/projects/'+id+'/recordings','POST',
      {slot_id:slot.id,path:ticket.path,name:file.name})
    await refresh(id)
    if(!primarySlot&&(!camerasReady.length||slot.kind==='camera'))setPrimarySlot(slot.id)
    setNotice(slot.label+' uploaded: '+registered.name+
      '. Match its camera/microphone before creating the episode.')
  }

  async function upload(slot:InputSlot,e:ChangeEvent<HTMLInputElement>){
    const file=e.target.files?.[0]
    e.target.value='' // Selecting the same file again must still fire change.
    if(!file||busy||!projectId)return
    setBusy(slot.id);setError('');setNotice('')
    try{await uploadRecording(slot,file,projectId)}
    catch(err){setError(err instanceof Error?err.message:String(err))}
    finally{setBusy('')}
  }

  async function uploadNew(kind:InputSlot['kind'],e:ChangeEvent<HTMLInputElement>){
    const file=e.target.files?.[0]
    e.target.value=''
    if(!file||busy)return
    setBusy('new-'+kind);setError('');setNotice('')
    try{
      if(!title.trim())throw Error('Name the episode before uploading a recording.')
      if(!configured||!auth)
        throw Error('The file picker is working. To save and upload recordings, deploy the secure AutoClip API and set VITE_CLOUD_API_URL in the site build.')
      // New episodes receive Camera 1 and Microphone 1 default slots.
      // Reuse the matching first slot when a user chooses a file directly,
      // rather than creating duplicate empty microphone inputs.
      const newDraft=!projectId
      const id=projectId||await makeDraft()
      let slot:InputSlot
      if(newDraft){
        const {data,error:failure}=await db.from('autoclip_podcast_inputs')
          .select('*').eq('user_id',session.user.id).eq('project_id',id)
          .eq('kind',kind).is('recording_id',null)
          .order('position',{ascending:true}).limit(1).single()
        if(failure||!data)throw Error(failure?.message||'The new recording slot could not be found.')
        slot=data as InputSlot
      }else{
        if(slots.length>=64)throw Error('This worker supports up to 64 recording inputs.')
        const number=slots.filter(s=>s.kind===kind).length+1
        const {data,error:failure}=await db.from('autoclip_podcast_inputs')
          .insert({user_id:session.user.id,project_id:id,kind,
            label:(kind==='camera'?'Camera ':'Microphone ')+number,
            position:slots.length,mix_role:'off'}).select('*').single()
        if(failure||!data)throw Error(failure?.message||'Unable to add recording slot.')
        slot=data as InputSlot
      }
      await uploadRecording(slot,file,id)
    }catch(err){setError(err instanceof Error?err.message:String(err))}
    finally{setBusy('')}
  }
  async function deleteSlot(slot:InputSlot){
    if(busy)return
    if(slot.recording_id&&!window.confirm('Delete '+slot.label+' and its uploaded recording from this episode?'))return
    setBusy(slot.id);setError('');setNotice('')
    try{
      if(slot.recording_id){
        if(!configured)throw Error('The secure media API is required to remove uploaded recordings.')
        await call(session,'/v1/studio/projects/'+projectId+'/inputs/'+slot.id,'DELETE')
      }else{
        const {error:failure}=await db.from('autoclip_podcast_inputs').delete()
          .eq('user_id',session.user.id).eq('id',slot.id)
        if(failure)throw failure
      }
      await refresh(projectId)
      setNotice(slot.label+' removed.')
    }catch(e){setError(String(e))}
    finally{setBusy('')}
  }
  async function updateOffset(record:TrackInfo,value:string){
    if(busy)return
    const raw=value.trim()
    const offset=raw===''?null:Number(raw)
    if(offset!==null&&(!Number.isFinite(offset)||Math.abs(offset)>7200)){
      setError('Offsets must be within ±7,200 seconds.');return
    }
    const {error:failure}=await db.from('autoclip_project_recordings')
      .update({offset_seconds:offset}).eq('id',record.id).eq('user_id',session.user.id)
    if(failure)setError(failure.message)
    else await refresh(projectId)
  }
  async function previewTrack(record:TrackInfo){
    setError('')
    try{
      if(!configured)throw Error('Secure media preview API is not connected.')
      const value=await call<{url:string}>(session,'/v1/studio/recordings/'+record.id+'/preview')
      setPreview({url:value.url,kind:record.media_type})
    }catch(e){setError(String(e))}
  }
  function validSetup(){
    const uploaded=slots.filter(s=>byId(s))
    const camsReady=uploaded.filter(s=>s.kind==='camera')
    const main=uploaded.find(s=>s.id===primarySlot)
    if(!main||(camsReady.length&&main.kind!=='camera'))
      throw Error('Choose the primary camera (or microphone for an audio-only podcast).')
    const active=uploaded.filter(s=>s.mix_role!=='off')
    if(!active.length)throw Error('Enable at least one real microphone input or a camera microphone.')
    if(active.some(s=>!byId(s)?.audio_count))
      throw Error('One enabled track has no microphone audio. Mute it or upload its microphone.')
    if(active.some(s=>s.mix_role==='shared')&&active.length>1)
      throw Error('Choose one shared mix OR individual microphones, not both. For multi-mic audio-only shows choose Voice mix.')
    for(const mic of active.filter(s=>s.mix_role==='linked'&&s.kind==='microphone')){
      if(!camsReady.some(c=>c.id===mic.target_camera_id))
        throw Error('Choose an uploaded speaker camera for '+mic.label+'.')
    }
    return byId(main)!
  }
  async function create(e:FormEvent){
    e.preventDefault()
    if(busy||!projectId||!title.trim())return
    setBusy('create');setError('');setNotice('')
    try{
      const main=validSetup()
      const savedSettings:PodcastSetup={...settings,main:main.id}
      const {error:projectError}=await db.from('autoclip_projects')
        .update({title:title.trim(),settings:savedSettings})
        .eq('user_id',session.user.id).eq('id',projectId)
      if(projectError)throw projectError
      const {error:episodeError}=await db.from('autoclip_podcast_episodes').insert({
        user_id:session.user.id,project_id:projectId,title:title.trim(),
        settings:savedSettings,status:'draft',
      })
      if(episodeError)throw episodeError
      navigate('/projects/'+projectId)
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy('')}
  }
  function slotCard(slot:InputSlot){
    const media=byId(slot)
    const isCamera=slot.kind==='camera'
    const hasAudio=!!media?.audio_count
    const target=cams.find(c=>c.id===slot.target_camera_id)
    const label=slot.label
    return <article key={slot.id} className="ac-podcast-track ac-input-slot">
      <header className="ac-podcast-track-heading">
        <span className="ac-input-type">{isCamera?'VIDEO CAMERA':'AUDIO MICROPHONE'}</span>
        <button className="btn btn-ghost ac-remove-input" type="button"
          disabled={!!busy} onClick={()=>{void deleteSlot(slot)}} aria-label={'Delete '+slot.label}>Delete</button>
      </header>
      <label className="ac-input-name-label">Name this {isCamera?'camera':'microphone'}
        <input key={slot.id+slot.label} type="text" defaultValue={label} maxLength={100}
          disabled={!!busy} aria-label={(isCamera?'Camera':'Microphone')+' name'}
          placeholder={isCamera?'Adam camera, Room wide, Camera 3':'Adam mic, Center mic, Mic 2'}
          onBlur={e=>{if(e.target.value.trim()!==slot.label)void editSlot(slot,{label:e.target.value.trim()})}}
          onKeyDown={e=>{if(e.key==='Enter')e.currentTarget.blur()}}/>
      </label>
      <div className="ac-podcast-input-status">
        {media?<><strong>{media.name}</strong>
          <small>{humanTime(media.duration_seconds)} · {media.size_bytes/(1024*1024)<1?'<1':(media.size_bytes/(1024*1024)).toFixed(0)} MiB
            {isCamera?' · '+media.width+'×'+media.height:''}
            {hasAudio?' · contains audio':' · no audio track'}</small></>:
          <p>{isCamera?'No camera footage uploaded':'No microphone recording uploaded'}</p>}
        <div className="wc-buttons">
          {!media&&<label className="btn btn-primary ac-input-upload">
            <span>+ Upload {isCamera?'camera footage':'mic recording'}</span>
            <input type="file" className="ac-native-file-picker"
              aria-label={'Choose '+slot.label+' recording from your device'}
              data-testid={'upload-'+slot.id}
              accept={isCamera?'video/*,.mp4,.mkv,.m4v,.mov,.webm':'audio/*,.mp3,.wav,.aac,.flac,.aiff,.m4a'}
              disabled={!!busy} onChange={e=>{void upload(slot,e)}}/>
          </label>}
          {media&&<button className="btn btn-ghost" type="button" disabled={!!busy}
            onClick={()=>{void previewTrack(media)}}>Preview recording</button>}
        </div>
      </div>
      {media&&<div className="ac-podcast-track-controls">
        <label>Use audio from this input
          <select value={slot.mix_role} disabled={!!busy||!hasAudio} onChange={e=>{
            const role=e.target.value as InputSlot['mix_role']
            void editSlot(slot,{mix_role:role,
              target_camera_id:role==='linked'&&!isCamera?(slot.target_camera_id||cams[0]?.id||null):null})
          }}>
            <option value="off">Off / visual only</option>
            <option value="shared">Shared mix — single recording</option>
            <option value="linked">{isCamera?'Isolated camera microphone':'Isolated microphone → speaker camera'}</option>
            {!isCamera&&<option value="voice">Audio-only voice mix / don't switch cameras</option>}
          </select>
        </label>
        {!isCamera&&slot.mix_role==='linked'&&<label>Speaker appears on camera
          <select value={slot.target_camera_id||''} disabled={!!busy}
            onChange={e=>{void editSlot(slot,{target_camera_id:e.target.value||null})}}>
            <option value="">Choose speaker camera</option>
            {cams.map(c=><option key={c.id} value={c.id}>{c.label}{byId(c)?'':' (no footage yet)'}</option>)}
          </select>
        </label>}
        <label>Manual start offset (seconds)
          <input key={media.id+media.offset_seconds} type="number" step=".1" min="-7200" max="7200"
            defaultValue={media.offset_seconds??''} placeholder="Automatic alignment"
            onBlur={e=>{if(e.target.value!==String(media.offset_seconds??''))void updateOffset(media,e.target.value)}}/>
        </label>
      </div>}
      {isCamera&&media&&slot.mix_role==='off'&&hasAudio&&
        <p className="ac-muted">Built-in camera audio can be enabled above. Leave it off if you recorded the speaker on a separate microphone.</p>}
      {!isCamera&&slot.mix_role==='linked'&&<p className="ac-muted">
        This microphone controls speaker-based switching to {target?.label||'the selected camera'} when speech holds long enough. More than one microphone may point to the same camera.</p>}
    </article>
  }
  const mainOptions=(camerasReady.length?camerasReady:readyInputs)
  return <div className="studio-page ac-feature-page ac-podcast-creator">
    <header className="ac-page-heading"><div><h1>New podcast episode</h1>
      <p>Build your podcast from any combination of cameras and microphones, then publish long-form and create short clips.</p></div>
      <Link className="btn btn-ghost" to="/projects">My projects</Link></header>
    {loading?<p role="status">Loading your session…</p>:<>
      <section className="ac-panel ac-form">
        <h2>1. Name the episode</h2>
        <div className="ac-podcast-first-fields">
          <label>Episode name<input value={title} maxLength={150} required onChange={e=>setTitle(e.target.value)}
            placeholder="e.g. Episode 12 — A conversation with Steve"/></label>
          <label>Channel or artist profile
            <select value={profileId} disabled={!!projectId} onChange={e=>setProfileId(e.target.value)}>
              <option value="">My account</option>
              {profiles.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
        </div>
        {!projectId?<button className="btn btn-primary" type="button" disabled={!title.trim()||!!busy}
          onClick={()=>{void addSlot('camera')}}>Start with Camera 1 &amp; Microphone 1</button>:
          <p className="ac-muted">This setup is saved under My projects. You can return and continue uploading before creating the finished episode.</p>}
      </section>
      <MediaPicker profileId={profileId||undefined} mix={settings.production}
        onChange={v=>patch('production',v)}/>
      <section className="ac-panel ac-form ac-input-group">
        <div className="ac-page-heading"><div><h2>2. Cameras ({cams.length})</h2>
          <p>Upload any number of available camera angles within your plan's resource limits. Rename each camera for its speaker or room angle.</p></div>
          <div className="wc-buttons">
            <label className="btn btn-primary ac-input-upload">
              <span>+ Add camera</span>
              <input className="ac-native-file-picker" type="file"
                aria-label="Choose new camera footage from this device"
                data-testid="add-camera-file"
                accept="video/*,.mp4,.mkv,.m4v,.mov,.webm"
                disabled={!!busy} onChange={e=>{void uploadNew('camera',e)}}/>
            </label>
            <button className="btn btn-ghost" type="button" disabled={!title.trim()||!!busy}
              onClick={()=>{void addSlot('camera')}}>Add empty camera slot</button>
          </div></div>
        <div className="ac-podcast-input-grid">
          {cams.length?cams.map(slotCard):<div className="ac-empty-state">No camera slots yet. For audio-only episodes, add microphone slots instead.</div>}
        </div>
      </section>
      <section className="ac-panel ac-form ac-input-group">
        <div className="ac-page-heading"><div><h2>3. Microphones ({slots.length-cams.length})</h2>
          <p>Map each isolated microphone to a speaker camera, keep a shared room mic, or mix multiple audio-only voices.</p></div>
          <div className="wc-buttons">
            <label className="btn btn-primary ac-input-upload">
              <span>+ Add microphone</span>
              <input className="ac-native-file-picker" type="file"
                aria-label="Choose new microphone audio from this device"
                data-testid="add-microphone-file"
                accept="audio/*,.mp3,.wav,.aac,.flac,.aiff,.m4a"
                disabled={!!busy} onChange={e=>{void uploadNew('microphone',e)}}/>
            </label>
            <button className="btn btn-ghost" type="button" disabled={!title.trim()||!!busy}
              onClick={()=>{void addSlot('microphone')}}>Add empty microphone slot</button>
          </div></div>
        <div className="ac-podcast-input-grid">
          {slots.filter(s=>s.kind==='microphone').length?
            slots.filter(s=>s.kind==='microphone').map(slotCard):
            <div className="ac-empty-state">No separate microphones added. A camera's built-in microphone can be used by itself.</div>}
        </div>
        {error&&<p className="ac-upload-status" role="alert">{error}</p>}
        {notice&&<p className="ac-upload-status" role="status">{notice}</p>}
      </section>
      {preview&&<section className="ac-panel ac-form"><div className="ac-page-heading">
        <h2>Recorded media preview</h2><button className="btn btn-ghost" onClick={()=>setPreview(null)}>Close</button>
      </div>{preview.kind==='video'?<video controls src={preview.url} style={{maxWidth:'100%',maxHeight:440}}/>:
        <audio controls src={preview.url} style={{width:'100%'}}/>}</section>}
      <section className="ac-panel ac-form">
        <h2>4. Automatic edit settings</h2>
        <div className="ac-podcast-settings-grid">
          <label>Primary camera / master clock<select value={primarySlot}
            onChange={e=>setPrimarySlot(e.target.value)}>
            {!mainOptions.length&&<option value="">Upload one camera or microphone</option>}
            {mainOptions.map(s=><option key={s.id} value={s.id}>{s.label}</option>)}
          </select></label>
          <label>Speaker must hold the floor for<select value={settings.min_speaker_seconds}
            onChange={e=>patch('min_speaker_seconds',Number(e.target.value))}>
            <option value={1.5}>1.5 seconds</option><option value={2.2}>2.2 seconds (recommended)</option>
            <option value={3}>3 seconds</option><option value={5}>5 seconds</option>
          </select></label>
          <label>Minimum silence removed<select value={settings.min_silence}
            onChange={e=>patch('min_silence',Number(e.target.value))}>
            <option value={.5}>0.5 seconds</option><option value={.85}>0.85 seconds</option>
            <option value={1.5}>1.5 seconds</option><option value={2}>2 seconds</option>
          </select></label>
          <label>Silence threshold<select value={settings.threshold_db}
            onChange={e=>patch('threshold_db',Number(e.target.value))}>
            <option value={-50}>Gentle —50 dB</option>
            <option value={-40}>Normal —40 dB</option>
            <option value={-30}>Aggressive —30 dB</option>
          </select></label>
        </div>
        <div className="ac-podcast-toggles">
          <label><input type="checkbox" checked={settings.remove_silence}
            onChange={e=>patch('remove_silence',e.target.checked)}/>Remove silent gaps from both audio and all camera cuts</label>
          <label><input type="checkbox" checked={settings.captions_enabled}
            onChange={e=>patch('captions_enabled',e.target.checked)}/>Generate editable subtitles when the speech model is configured</label>
          {cams.length>1&&<label><input type="checkbox" checked={settings.rotate_shared}
            onChange={e=>patch('rotate_shared',e.target.checked)}/>Use timed cutaways for shared-room microphone setups (not speaker-aware)</label>}
        </div>
        <p className="ac-muted">Each imported source keeps its original synchronization offset. When dead air is removed, the edit engine applies the same cut to all associated video and audio. With isolated microphones, sustained speech decides which camera is shown. Room/wide shots can remain available as manual cutaways.</p>
      </section>
      <section className="ac-panel ac-form">
        <h2>5. Thumbnail (optional)</h2>
        <p>Upload your own cover now, or choose a frame from the completed episode later. A thumbnail is useful for YouTube, but it isn't required to publish.</p>
        {projectId?<ProjectThumbnailPicker projectId={projectId} compact/>:
          <p className="ac-muted">Start your session to add an optional thumbnail.</p>}
      </section>
      <section className="ac-panel ac-form ac-podcast-create-end">
        <h2>6. Create episode</h2>
        <p>{canCreate?'Your session has a master recording and at least one active microphone. Create it to see the exact processing quote.':
          'Upload camera/audio recordings, select the master clock and enable the microphones you want to use.'}</p>
        <form onSubmit={e=>{void create(e)}}>
          <button className="btn btn-primary" type="submit" disabled={!canCreate}>
            {busy==='create'?'Saving episode…':'Create episode'}</button>
        </form>
        <p className="ac-muted">Creating the project draft never spends processing credits. Choose a connected computer or online cloud processing on the project page. Review the processing quote before starting the episode.</p>
      </section>
      {busy&&<p role="status">Working: {busy}…</p>}
      {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
    </>}
  </div>
}
