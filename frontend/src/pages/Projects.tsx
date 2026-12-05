import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { api, formatDuration, type Job } from '../api'
import { ErrorNote } from '../components/ErrorNote'
import { DeleteProject, ProjectThumbnail } from '../components/ProjectPreview'
import { useWorkspace } from '../workspace'

export function PreviewBoundary({children}: {title:string; children:ReactNode}) { return <>{children}</> }

export function Projects({library=false}: {library?:boolean}) {
  const {search,setProjectTitle}=useWorkspace()
  const [jobs,setJobs]=useState<Job[]>([])
  const [archived,setArchived]=useState(false)
  const [loading,setLoading]=useState(true)
  const [error,setError]=useState<Error|null>(null)
  const [reload,setReload]=useState(0)
  const [rename,setRename]=useState<string|null>(null)
  const [title,setTitle]=useState('')
  useEffect(()=>{setProjectTitle(library?'Clip library':'My projects')},[library,setProjectTitle])
  useEffect(()=>{let cancelled=false;setLoading(true);api.listJobs(200,archived).then(items=>{if(!cancelled)setJobs(items)}).catch(e=>{if(!cancelled)setError(e)}).finally(()=>{if(!cancelled)setLoading(false)});return()=>{cancelled=true}},[archived,reload])
  const visible=jobs.filter(j=>(!library||j.status==='done')&&(j.source?.title||'Untitled').toLowerCase().includes(search.toLowerCase()))
  const act=async(fn:()=>Promise<unknown>)=>{try{setError(null);await fn();setReload(x=>x+1);setRename(null)}catch(e){setError(e as Error)}}
  return <>
    <div className="ac-page-heading"><h1>{library?'Clip library':'My projects'} ({visible.length})</h1><div className="ac-toolbar"><button className="btn btn-ghost" onClick={()=>setArchived(x=>!x)}>{archived?'Back to projects':'Deleted projects'}</button><Link className="btn btn-primary" to="/new">+ New project</Link></div></div>
    {error&&<ErrorNote error={error} onDismiss={()=>setError(null)}/>}
    {loading?<div className="ac-empty-state">Loading projects…</div>:visible.length?<div className="ac-project-list">{visible.map(job=><div className="ac-project-row" key={job.id}>
      <ProjectThumbnail job={job}/>
      {rename===job.id?<form className="ac-project-row-title flex gap-2" onSubmit={e=>{e.preventDefault();void act(()=>api.renameJob(job.id,title))}}><input autoFocus className="field" value={title} onChange={e=>setTitle(e.target.value)} maxLength={250} aria-label="Project name"/><button className="btn btn-primary" disabled={!title.trim()}>Save</button><button type="button" className="btn btn-ghost" onClick={()=>setRename(null)}>Cancel</button></form>:
      <Link className="ac-project-row-title" to={'/jobs/'+job.id+(job.status==='done'?'/clips':'')}><strong>{job.source?.title||'Untitled project'}</strong><small>{job.source?.channel||job.source?.type||'Source video'} · {formatDuration(job.source?.duration_s||0)}</small></Link>}
      <span className="ac-badge">{job.status}</span>
      {archived?<button className="btn btn-ghost" onClick={()=>void act(()=>api.restoreJob(job.id))}>Restore</button>:<><button className="btn btn-ghost" onClick={()=>{setTitle(job.source?.title||'');setRename(job.id)}}>Rename</button><DeleteProject job={job} onDeleted={id=>setJobs(items=>items.filter(item=>item.id!==id))} onError={setError}/></>}
    </div>)}</div>:<div className="ac-empty-state"><h2>{archived?'No deleted projects':'No matching projects'}</h2><p>Import an existing video to start clipping.</p></div>}
  </>
}
