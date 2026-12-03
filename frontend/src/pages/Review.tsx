import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import { api, type CaptionStyle, type Clip, type Job } from '../api'
import { ClipEditor } from '../components/ClipEditor'
import { ClipGallery } from '../components/ClipGallery'
import { ErrorNote } from '../components/ErrorNote'
import { Modal } from '../components/Modal'
import { useWorkspace } from '../workspace'

const DIRTY_KEY = 'autoclip:pending-export-edits'

function loadDirtyIds(): Set<string> {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(DIRTY_KEY) ?? '[]')
    return new Set(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === 'string') : [])
  } catch { return new Set() }
}

/** The live review route uses the same cards as the sample workspace, but every
 * action and score comes from the existing Python API. API failures remain errors. */
export function Review() {
  const { jobId } = useParams()
  const currentJobId = useRef(jobId)
  currentJobId.current = jobId
  const { search, setProjectTitle, openPanel } = useWorkspace()
  const [job, setJob] = useState<Job | null>(null)
  const [clips, setClips] = useState<Clip[]>([])
  const [styles, setStyles] = useState<CaptionStyle[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [scoreClip, setScoreClip] = useState<Clip | null>(null)
  const [exporting, setExporting] = useState<Set<string>>(new Set())
  const exportLocks = useRef(new Set<string>())
  const [dirtyIds, setDirtyIds] = useState(loadDirtyIds)
  const [error, setError] = useState<Error | null>(null)
  const [reload, setReload] = useState(0)
  const [sort, setSort] = useState('score')
  const [filter, setFilter] = useState('all')

  useEffect(() => {
    try { localStorage.setItem(DIRTY_KEY, JSON.stringify([...dirtyIds])) } catch { /* Browsing still works if local storage is unavailable. */ }
  }, [dirtyIds])

  useEffect(() => {
    let cancelled = false
    setJob(null); setClips([]); setError(null); setEditingId(null)
    if (!jobId) return
    void Promise.all([api.getJob(jobId), api.listClips(jobId), api.captionStyles()])
      .then(([loadedJob, loadedClips, loadedStyles]) => {
        if (cancelled) return
        setJob(loadedJob); setClips(loadedClips); setStyles(loadedStyles)
        setSelectedId(loadedClips[0]?.id ?? null)
        setProjectTitle(loadedJob.source?.title || 'Untitled project')
      }).catch((reason) => { if (!cancelled) setError(reason instanceof Error ? reason : new Error(String(reason))) })
    return () => { cancelled = true }
  }, [jobId, reload, setProjectTitle])

  const updateClip = useCallback((updated: Clip, mediaChanged = false) => {
    setClips((current) => current.map((clip) => clip.id === updated.id ? updated : clip))
    if (mediaChanged) setDirtyIds((current) => new Set(current).add(updated.id))
  }, [])

  const exportClip = useCallback(async (clip: Clip) => {
    // Ref-based locking prevents two clicks in one React render from queueing two exports.
    if (exportLocks.current.has(clip.id)) return
    exportLocks.current.add(clip.id)
    setExporting((current) => new Set(current).add(clip.id))
    setError(null)
    try {
      await api.exportClip(clip.id, clip.ratio, clip.caption_style)
      updateClip(await api.getClip(clip.id))
      setDirtyIds((current) => { const next = new Set(current); next.delete(clip.id); return next })
    } catch (reason) {
      const nextError = reason instanceof Error ? reason : new Error(String(reason))
      if (currentJobId.current === clip.job_id) setError(nextError)
      throw nextError
    } finally {
      exportLocks.current.delete(clip.id)
      setExporting((current) => { const next = new Set(current); next.delete(clip.id); return next })
    }
  }, [updateClip])

  if (error && !job) return <div className="ac-empty-state"><ErrorNote error={error} /><div className="ac-toolbar"><button className="btn btn-primary" onClick={() => setReload((value) => value + 1)}>Try again</button><Link className="btn btn-ghost" to="/">My projects</Link></div></div>
  if (!job) return <div className="ac-empty-state" role="status">Loading clips…</div>

  const visible = clips.filter((clip) => {
    const matches = (clip.title + ' ' + clip.hook + ' ' + clip.reason).toLowerCase().includes(search.toLowerCase())
    const hasCurrentExport = clip.exports.some((entry) => entry.ratio === clip.ratio && entry.style === clip.caption_style)
    return matches && (filter === 'all' || (filter === 'kept' ? clip.status === 'kept' : hasCurrentExport && !dirtyIds.has(clip.id)))
  }).sort((a, b) => sort === 'duration' ? b.duration_s - a.duration_s : b.score - a.score)
  const editing = clips.find((clip) => clip.id === editingId)
  const kept = clips.filter((clip) => clip.status === 'kept')

  return <>
    <div className="ac-page-heading"><h1>Clips ({visible.length})</h1><div className="ac-toolbar">
      <select className="ac-filter-select" aria-label="Filter clips" value={filter} onChange={(event) => setFilter(event.target.value)}><option value="all">All clips</option><option value="kept">Kept</option><option value="ready">Ready exports</option></select>
      <select className="ac-filter-select" aria-label="Sort clips" value={sort} onChange={(event) => setSort(event.target.value)}><option value="score">Highest score</option><option value="duration">Longest first</option></select>
      {kept.length > 0 && <button className="btn btn-primary" disabled={exporting.size > 0} onClick={() => { void (async () => { for (const clip of kept) await exportClip(clip) })().catch(() => undefined) }}>Export kept ({kept.length})</button>}
    </div></div>
    {error && <div className="mb-4"><ErrorNote error={error} onDismiss={() => setError(null)} /></div>}
    {visible.length ? <ClipGallery clips={visible} selectedId={selectedId} onSelect={(clip) => setSelectedId(clip.id)} onEdit={(clip) => { setSelectedId(clip.id); setEditingId(clip.id) }} onScore={setScoreClip} onSchedule={() => openPanel('calendar')} onExport={(clip) => { void exportClip(clip).catch(() => undefined) }} exporting={exporting} dirtyIds={dirtyIds} /> : <div className="ac-empty-state"><h2>{clips.length ? 'No matching clips' : 'No clips in this project yet'}</h2><p>{clips.length ? 'Adjust the search or filter to see more clips.' : 'Open project progress to check processing or retry a failed job.'}</p><Link className="btn btn-ghost" to={'/jobs/' + job.id}>Project progress</Link></div>}
    {scoreClip && <Modal title={'Selection score · ' + scoreClip.score} subtitle={scoreClip.title} onClose={() => setScoreClip(null)}><p>{scoreClip.reason || 'No selection explanation was returned for this clip.'}</p>{scoreClip.hook && <blockquote className="ac-score-hook">“{scoreClip.hook}”</blockquote>}<p className="ac-demo-note">Scores rank candidate clips. Separate quality grades are not available for this analysis, and no performance prediction is implied.</p></Modal>}
    {editing && <ClipEditor key={editing.id} clip={editing} job={job} styles={styles} onUpdate={updateClip} onClose={() => setEditingId(null)} onExport={exportClip} exporting={exporting.has(editing.id)} needsRender={dirtyIds.has(editing.id)} />}
  </>
}
