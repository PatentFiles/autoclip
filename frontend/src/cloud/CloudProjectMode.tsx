import {useEffect,useState,type FormEvent} from 'react'
import {Link,useNavigate,useSearchParams} from 'react-router-dom'
import {CloudPodcastCreatorV2} from './CloudPodcastCreatorV2'
import {CloudMusicVideoStudio} from './CloudMusicVideoStudio'
import {MediaPicker,emptyMix,type MediaMix} from './CloudMediaLibrary'
import {cloudDatabase,useCloudSession} from './CloudData'
import {auth,call,configured} from './client'

type Mode='clips'|'podcast'|'video'|'music'
type Profile={id:string;name:string;active:boolean}
const descriptions:Record<Mode,string>={
  clips:'Turn a long recording, finished podcast or music video into short vertical highlights for Reels, Shorts and TikTok.',
  podcast:'Build a complete episode with any combination of cameras and microphones.',
  video:'Animate scenes from your source footage and edit the finished video.',
  music:'Arrange existing footage around your music, then refine the cut timing and color.',
}
export function CloudModePanel({mode}:{mode:Mode}){
  if(mode==='podcast')return <CloudPodcastCreatorV2/>
  if(mode==='music')return <CloudMusicVideoStudio/>
  return <CloudDraftMode key={mode} mode={mode}/>
}
async function signedUpload(session:ReturnType<typeof useCloudSession>,file:File){
  if(!auth||!configured)throw Error('The secure hosted media API is not connected.')
  const ticket=await call<{bucket:string;path:string;token:string}>(
    session,'/v1/uploads','POST',{name:file.name})
  const sent=await auth.storage.from(ticket.bucket).uploadToSignedUrl(ticket.path,ticket.token,file,
    {contentType:file.type||'application/octet-stream'})
  if(sent.error)throw sent.error
  return ticket.path
}
function CloudDraftMode({mode}:{mode:Exclude<Mode,'podcast'>}){
  const session=useCloudSession(),db=cloudDatabase(),navigate=useNavigate()
  const [params]=useSearchParams()
  const [profiles,setProfiles]=useState<Profile[]>([]),[profileId,setProfileId]=useState('')
  const [title,setTitle]=useState(''),[sourceUrl,setSourceUrl]=useState('')
  const [file,setFile]=useState<File|null>(null),[coverFile,setCoverFile]=useState<File|null>(null)
  const [maxClips,setMaxClips]=useState(10),[sourceMinutes,setSourceMinutes]=useState('')
  const [scenePrompt,setScenePrompt]=useState(''),[sceneSeconds,setSceneSeconds]=useState(5)
  const [sceneAspect,setSceneAspect]=useState<'16:9'|'9:16'|'1:1'>('16:9')
  const [mix,setMix]=useState<MediaMix>(emptyMix)
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[progress,setProgress]=useState('')
  const sourceProject=params.get('source_project')
  const sourceExport=params.get('source_export')
  useEffect(()=>{
    let active=true
    void db.from('autoclip_profiles').select('id,name,active').eq('user_id',session.user.id)
      .order('created_at',{ascending:false}).then(({data})=>{
        if(!active)return
        const list=(data||[]) as Profile[]
        setProfiles(list);setProfileId(list.find(p=>p.active)?.id||list[0]?.id||'')
      })
    if(sourceProject&&mode==='clips'){
      void db.from('autoclip_projects').select('title').eq('id',sourceProject)
        .eq('user_id',session.user.id).maybeSingle().then(({data})=>{
          if(active&&data?.title)setTitle('Clips from '+data.title)
        })
    }
    return()=>{active=false}
  },[db,session.user.id,sourceProject,mode])
  async function create(e:FormEvent){
    e.preventDefault()
    if(busy||!title.trim())return
    setBusy(true);setError('');setProgress('')
    try{
      if(file&&(!configured||file.size<=0||file.size>1024**3))
        throw Error('Source upload needs the hosted API and a file under 1 GiB.')
      if(coverFile&&(!configured||coverFile.size<=0||coverFile.size>2*1024*1024||
        !['image/jpeg','image/png','image/webp'].includes(coverFile.type)))
        throw Error('A thumbnail must be a JPG, PNG or WebP under 2 MB and requires the hosted API.')
      if(mode==='video'){
        if(!file)throw Error('Upload the original scene footage for Wan animation.')
        if(scenePrompt.trim().length<10)
          throw Error('Enter at least ten characters describing the motion you want generated.')
      }
      if(mode==='clips' && !sourceProject && sourceUrl.trim()){
        if(file)throw Error('Select either an uploaded source video or a YouTube link.')
        const minutes=Number(sourceMinutes)
        if(!sourceMinutes.trim()||!Number.isFinite(minutes)||minutes<1||minutes>120)
          throw Error('Enter the source video length (1 to 120 minutes) so credits can be reserved accurately.')
      }
      const settings={
        production:Object.fromEntries(Object.entries(mix).filter(([key,value])=>key==='gain_db'||!!value)),
        ...(sourceProject?{source_project:sourceProject,...(sourceExport?{source_export:sourceExport}:{})}:{}),
        ...(sourceUrl.trim()?{source_url:sourceUrl.trim(),source_minutes:Number(sourceMinutes)}:{}),
        ...(mode==='clips'?{max_clips:maxClips}:{}),
        ...(mode==='video'?{scene_prompt:scenePrompt.trim(),scene_seconds:sceneSeconds,
          scene_aspect:sceneAspect}:{}),
      }
      const {data:project,error:failure}=await db.from('autoclip_projects')
        .insert({user_id:session.user.id,profile_id:profileId||null,
          title:title.trim(),kind:mode,status:'draft',settings})
        .select('id').single()
      if(failure)throw failure
      if(file){
        setProgress('Uploading source media…')
        const path=await signedUpload(session,file)
        const source=await db.from('autoclip_sources').insert({
          user_id:session.user.id,project_id:project.id,title:file.name.slice(0,250),
          source_type:'upload',storage_path:path,
        })
        if(source.error)throw source.error
      }else if(mode==='clips'&&sourceUrl.trim()){
        const source=await db.from('autoclip_sources').insert({
          user_id:session.user.id,project_id:project.id,source_type:'youtube',
          source_url:sourceUrl.trim(),title:title.trim(),
        })
        if(source.error)throw source.error
      }
      if(coverFile){
        setProgress('Uploading thumbnail…')
        const path=await signedUpload(session,coverFile)
        await call(session,'/v1/studio/projects/'+project.id+'/thumbnail/upload','POST',{path})
      }
      navigate('/projects/'+project.id)
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setBusy(false);setProgress('')}
  }
  return <div className="studio-page ac-feature-page">
    <section className="ac-panel ac-form">
      <h2>{mode==='clips'?'Create short clips':mode==='video'?'Scene animation':'Music video'}</h2>
      <p>{descriptions[mode]}</p>
      <form id="new-media-project" className="ac-form" onSubmit={e=>{void create(e)}}>
        <label>Project name<input maxLength={250} required value={title}
          onChange={e=>setTitle(e.target.value)} placeholder="Name this project"/></label>
        <label>Artist profile<select value={profileId} onChange={e=>setProfileId(e.target.value)}>
          <option value="">My account</option>
          {profiles.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
        </select></label>
        {mode==='clips'&&<>{sourceProject?
          <p className="ac-muted">The finished video export is linked as the source. No second upload is necessary. Clips use the 9:16 vertical format.</p>:
          <label>YouTube source URL (optional)<input type="url" value={sourceUrl}
            onChange={e=>setSourceUrl(e.target.value)} placeholder="https://www.youtube.com/watch?v=…"/></label>}
          {!sourceProject&&sourceUrl.trim()&&<label>YouTube source length (minutes)
            <input type="number" min="1" max="120" step="1" required
              value={sourceMinutes} onChange={e=>setSourceMinutes(e.target.value)}
              placeholder="Enter the actual duration"/>
            <small className="ac-muted">This is the maximum processing length used in the credit quote.
              Unused source minutes are released after the worker verifies the real duration.</small>
          </label>}
          <label>Maximum highlight candidates per run
            <select value={maxClips} onChange={e=>setMaxClips(Number(e.target.value))}>
              {[1,3,5,10,15,20].map(v=><option key={v} value={v}>{v} clips</option>)}
            </select>
          </label>
          <p className="ac-muted">Each processing job can create up to 20 candidate clips. For more highlights, you can start another run or adjust your source. Each job has its own credit quote.</p>
        </>}
        {mode==='video'&&<div className="ac-form">
          <label>Describe the animated scene
            <textarea rows={3} value={scenePrompt} maxLength={6000} minLength={10} required
              onChange={e=>setScenePrompt(e.target.value)}
              placeholder="Animate the camera moving through the scene, with realistic motion and cinematic lighting."/>
          </label>
          <div className="wc-buttons">
            <label>Generated video duration
              <select value={sceneSeconds} onChange={e=>setSceneSeconds(Number(e.target.value))}>
                {[3,5,8,10,15,20].map(value=><option key={value} value={value}>{value} seconds</option>)}
              </select></label>
            <label>Output aspect ratio
              <select value={sceneAspect} onChange={e=>setSceneAspect(e.target.value as '16:9'|'9:16'|'1:1')}>
                <option value="16:9">16:9 ? Landscape</option>
                <option value="9:16">9:16 ? Portrait</option>
                <option value="1:1">1:1 ? Square</option>
              </select></label>
          </div>
        </div>}
        {!sourceProject&&<label>{mode==='music'?'Performance audio or source video':
          mode==='video'?'Original scene video (required)':'Source footage (optional)'}
          <input type="file" required={mode==='video'}
            accept={mode==='video'?'video/*,.mkv,.mov,.mp4,.webm':'video/*,audio/*,.mkv,.m4a,.wav'}
            onChange={e=>setFile(e.target.files?.[0]||null)}/></label>}
      </form>
    </section>
    <MediaPicker profileId={profileId||undefined} mix={mix} onChange={setMix}/>
    <section className="ac-panel ac-form">
      <h2>Optional thumbnail</h2>
      <p>You may upload a cover with this project, choose a frame from its finished video later, or generate one using the configured AI model. It is not required for every social platform.</p>
      <label>Upload your own thumbnail (JPG, PNG or WebP, under 2 MB)
        <input type="file" accept="image/jpeg,image/png,image/webp"
          onChange={e=>setCoverFile(e.target.files?.[0]||null)}/></label>
    </section>
    <section className="ac-panel ac-form ac-podcast-create-end">
      <div className="wc-buttons"><button type="submit" form="new-media-project" className="btn btn-primary"
        disabled={busy||!title.trim()}>{busy?'Saving project…':'Create project draft'}</button>
        <Link to="/projects" className="btn btn-ghost">My projects</Link></div>
      {progress&&<p role="status">{progress}</p>}
      {!configured&&<p className="ac-muted">Drafts can be saved now; uploads, AI generation and paid rendering require the hosted API. No processing credits are spent for creating a draft.</p>}
      {error&&<p role="alert">{error}</p>}
    </section>
  </div>
}
