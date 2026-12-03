import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

import { api, formatDuration, type Job } from '../api'
import { ErrorNote } from '../components/ErrorNote'
import { Icon } from '../components/Icon'
import { useWorkspace } from '../workspace'

/** A hosted visual preview never pretends to have a running private worker. */
export function PreviewBoundary({ title, children }: { title: string; children: ReactNode }) {
  const { previewOnly, setProjectTitle } = useWorkspace()
  useEffect(() => { setProjectTitle(title) }, [setProjectTitle, title])
  if (!previewOnly) return <>{children}</>
  return <section className="ac-empty-state"><Icon name="film" size={32} /><h1>{title}</h1><p>This private preview shows the workspace design. Importing, processing, and live project settings are available when this frontend runs with your clipping engine.</p><Link className="btn btn-primary" to="/demo">Open sample workspace</Link><a className="btn btn-ghost" href="https://github.com/PatentFiles/autoclip/tree/feat/reference-clip-workspace" target="_blank" rel="noreferrer">Open project source</a></section>
}

export function Projects({ library = false }: { library?: boolean }) {
  const { search, previewOnly, setProjectTitle } = useWorkspace()
  const [jobs, setJobs] = useState<Job[]>([])
  const [loading, setLoading] = useState(!previewOnly)
  const [error, setError] = useState<Error | null>(null)
  const [reload, setReload] = useState(0)
  useEffect(() => { setProjectTitle(library ? 'Clip library' : 'My projects') }, [library, setProjectTitle])
  useEffect(() => {
    if (previewOnly) return
    let cancelled = false
    setLoading(true); setError(null)
    api.listJobs(100).then((items) => { if (!cancelled) setJobs(items) }).catch((reason) => { if (!cancelled) setError(reason as Error) }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [previewOnly, reload])
  if (previewOnly) return <PreviewBoundary title={library ? 'Clip library' : 'My projects'}><></></PreviewBoundary>
  const visible = jobs.filter((job) => (!library || job.status === 'done') && (job.source?.title ?? 'Untitled project').toLowerCase().includes(search.toLowerCase()))
  return <>
    <div className="ac-page-heading"><h1>{library ? 'Clip library' : 'My projects'} ({visible.length})</h1><div className="ac-toolbar"><Link className="btn btn-ghost" to="/demo">View sample workspace</Link><Link className="btn btn-primary" to="/new"><Icon name="plus" size={15} />New project</Link></div></div>
    {loading ? <div className="ac-empty-state" role="status">Loading projects…</div> : error ? <div className="ac-empty-state"><ErrorNote error={error} /><p>Check that your clipping engine is running, then try again.</p><button className="btn btn-primary" onClick={() => setReload((value) => value + 1)}>Try again</button><Link className="btn btn-ghost" to="/demo">View sample workspace</Link></div> : visible.length ? <div className="ac-project-list">{visible.map((job) => <Link key={job.id} className="ac-project-row" to={'/jobs/' + job.id + (job.status === 'done' ? '/clips' : '')}><span className="ac-project-icon"><Icon name="film" size={22} /></span><span className="ac-project-row-title"><strong>{job.source?.title || 'Untitled project'}</strong><small>{job.source?.channel || job.source?.type || 'Source video'} · {formatDuration(job.source?.duration_s ?? 0)}</small></span><span className={'ac-badge ' + (job.status === 'done' ? 'is-ready' : 'is-pending')}>{job.status}</span><Icon name="chevron" size={16} /></Link>)}</div> : <div className="ac-empty-state"><Icon name="film" size={32} /><h2>{search ? 'No matching projects' : library ? 'Your completed clips will appear here' : 'Start with a video'}</h2><p>Import an existing video to find, edit, and export its best moments.</p><Link className="btn btn-primary" to="/new">Create a project</Link></div>}
  </>
}
