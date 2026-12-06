import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { cloudDatabase, useCloudSession, asError } from './CloudData'

type Mode = 'clips' | 'podcast' | 'video' | 'music' | 'thumbnail'
type Episode = { id: string; title: string; project_id: string; status: string }
const descriptions: Record<Mode, string> = {
  clips: 'Import a YouTube link or upload footage to prepare short-form highlights.',
  podcast: 'Assemble a full episode from camera recordings or audio tracks.',
  video: 'Recreate footage in a new visual style and carry over the original soundtrack.',
  music: 'Plan shots around your song and assemble a finished music video.',
  thumbnail: 'Choose a frame from footage and create a cover image.',
}
export function CloudModePanel({ mode }: { mode: Mode }) {
  const session = useCloudSession()
  const db = cloudDatabase()
  const [title,setTitle] = useState('')
  const [sourceUrl,setSourceUrl] = useState('')
  const [episodes,setEpisodes] = useState<Episode[]>([])
  const [selected,setSelected] = useState('')
  const [busy,setBusy] = useState(false)
  const [notice,setNotice] = useState('')
  const [error,setError] = useState('')
  useEffect(() => {
    if (mode !== 'podcast') return
    let active = true
    void db.from('autoclip_podcast_episodes')
      .select('id,title,project_id,status').eq('user_id',session.user.id)
      .order('created_at',{ascending:false}).then(({data,error:failure})=>{
        if (!active) return
        if (failure) setError(failure.message)
        else {
          const items = (data || []) as Episode[]
          setEpisodes(items)
          setSelected(items[0]?.id || '')
        }
      })
    return () => {active = false}
  },[db,session.user.id,mode])
  async function create(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    setBusy(true);setError('');setNotice('')
    try {
      const name = title.trim() || (mode === 'podcast' ? 'New podcast episode' : 'Untitled project')
      const {data:project,error:projectError} = await db.from('autoclip_projects')
        .insert({user_id:session.user.id,title:name,kind:mode,status:'draft',
          settings:sourceUrl.trim()?{source_url:sourceUrl.trim()}:{} })
        .select('id').single()
      if (projectError) throw projectError
      if(mode === 'podcast'){
        const {data:episode,error:episodeError} = await db.from('autoclip_podcast_episodes')
          .insert({user_id:session.user.id,project_id:project.id,title:name,status:'draft'})
          .select('id,title,project_id,status').single()
        if(episodeError) throw episodeError
        setEpisodes(items=>[episode as Episode,...items])
        setSelected(episode.id)
      }
      if(mode==='clips' && sourceUrl.trim()){
        const {error:sourceError} = await db.from('autoclip_sources').insert({
          user_id:session.user.id,project_id:project.id,source_type:'youtube',
          source_url:sourceUrl.trim(),title:name
        })
        if(sourceError) throw sourceError
      }
      setTitle('');setSourceUrl('')
      setNotice('Saved to your Supabase projects. Media processing will become available when the cloud API is connected.')
    }catch(err){setError(asError(err))}finally{setBusy(false)}
  }
  if(mode==='podcast'){
    const active=episodes.find(e=>e.id===selected)
    return <div className="studio-page">
      <section className="ac-panel ac-form">
        <h2>Podcast sessions</h2>
        <p>{descriptions.podcast}</p>
        <form onSubmit={create}>
          <div className="wc-buttons" style={{alignItems:'end'}}>
            <label style={{flex:1}}>Saved episode
              <select value={selected} onChange={e=>setSelected(e.target.value)}>
                {!episodes.length && <option value="">No saved episodes</option>}
                {episodes.map(ep=><option key={ep.id} value={ep.id}>{ep.title} · {ep.status}</option>)}
              </select>
            </label>
            <label style={{flex:1}}>New episode name
              <input value={title} maxLength={250} onChange={e=>setTitle(e.target.value)} placeholder="Episode title" required />
            </label>
            <button className="btn btn-primary" disabled={busy||!title.trim()} type="submit">Create episode</button>
          </div>
        </form>
      </section>
      <section className="ac-panel ac-form">
        <details><summary>Music, intro & outro</summary>
          <p>Reusable music, intros, and outros will become available with private media storage and processing.</p>
        </details>
      </section>
      <section className="ac-panel ac-form">
        <div className="ac-page-heading"><div><h2>{active?.title||'Episode 1'}</h2><p>0 recordings</p></div>
          <button type="button" className="btn btn-ghost" disabled title="Requires the hosted media API">Add recordings</button>
        </div>
        <div className="ac-empty-state"><strong>Add your camera and microphone files</strong>
          <p>For video, include the camera that covers the whole episode. Scratch audio helps align additional angles. Uploads will be enabled when private cloud storage is configured.</p>
        </div>
      </section>
      {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    </div>
  }
  return <div className="studio-page">
    <section className="ac-panel ac-form">
      <h2>{mode==='clips'?'Create clips':mode==='video'?'Scene animation':mode==='music'?'Music video':'Thumbnails'}</h2>
      <p>{descriptions[mode]}</p>
      <form onSubmit={create} className="ac-form">
        <label>Project title
          <input value={title} maxLength={250} onChange={e=>setTitle(e.target.value)} placeholder="Name this project" required />
        </label>
        {mode==='clips'&&<label>YouTube source link
          <input type="url" value={sourceUrl} onChange={e=>setSourceUrl(e.target.value)} placeholder="https://www.youtube.com/watch?v=..." />
        </label>}
        <div className="wc-buttons">
          <button type="submit" className="btn btn-primary" disabled={busy||!title.trim()}>{busy?'Saving…':'Save project draft'}</button>
          <button type="button" className="btn btn-ghost" disabled title="Requires the media processing API">Upload media</button>
          <Link to="/projects" className="btn btn-ghost">My projects</Link>
        </div>
      </form>
      <p>Drafts are saved online to your account. Video rendering, transcription, and export are not available until the cloud processing API is deployed.</p>
      {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    </section>
  </div>
}
