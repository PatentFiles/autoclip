import { useState } from 'react'
import { api, type Job } from '../api'
import { Icon } from './Icon'
import './project-previews.css'

export function ProjectThumbnail({job}: {job: Job}) {
  const [failed, setFailed] = useState(false)
  return <span className="ac-project-thumbnail" aria-hidden="true">
    {job.source?.has_video && !failed
      ? <img src={`/api/jobs/${job.id}/thumbnail`} alt="" loading="lazy" onError={() => setFailed(true)} />
      : <Icon name="fileVideo" size={20} />}
  </span>
}

export function DeleteProject({job, onDeleted, onError}: {
  job: Job
  onDeleted: (id: string) => void
  onError: (error: Error) => void
}) {
  const [busy, setBusy] = useState(false)
  const processing = job.status === 'queued' || job.status === 'running'
  const title = job.source?.title || 'Untitled project'
  const remove = async () => {
    if (!window.confirm(`Move “${title}” to Deleted projects? You can restore it from My projects.`)) return
    setBusy(true)
    try { await api.deleteJob(job.id); onDeleted(job.id) }
    catch (error) { onError(error as Error) }
    finally { setBusy(false) }
  }
  return <button type="button" className="btn btn-ghost" disabled={processing || busy}
    aria-label={`Delete ${title}`} title={processing ? 'Cancel processing to delete this project' : 'Move to Deleted projects'}
    onClick={() => void remove()}>{busy ? 'Deleting…' : 'Delete'}</button>
}
