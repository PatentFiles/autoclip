import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams, useNavigate, useSearchParams } from 'react-router-dom'

import { api, type CaptionStyle, type Clip, type Job } from '../api'
import { ClipEditor } from '../components/ClipEditor'
import { ClipGallery } from '../components/ClipGallery'
import { ErrorNote } from '../components/ErrorNote'
import { Modal } from '../components/Modal'
import { useWorkspace } from '../workspace'
import { cleanMaster, preferredExport } from '../exportVersions'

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
  const [initialParams] = useSearchParams()
  const openedFromLibrary = useRef<string | null>(null)
  const requestedClip = initialParams.get('edit')
  const currentJobId = useRef(jobId)
  currentJobId.current = jobId
  const { search, setProjectTitle } = useWorkspace()
  const navigate=useNavigate()
  const [batchIds,setBatchIds]=useState<string[]>([])
  const [intro,setIntro]=useState<File|null>(null)
  const [batchBusy,setBatchBusy]=useState(false)
  const [exportChoices,setExportChoices]=useState<Record<string,string>>(()=>{try{return JSON.parse(localStorage.getItem("autoclip:export-choices")||"{}")}catch{return {}}})
  useEffect(()=>{localStorage.setItem("autoclip:export-choices",JSON.stringify(exportChoices))},[exportChoices])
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
        const selected = loadedClips.find(c => c.id === requestedClip)
        setSelectedId(selected?.id ?? loadedClips[0]?.id ?? null)
        if (selected && openedFromLibrary.current !== selected.id) {
          setEditingId(selected.id)
          openedFromLibrary.current = selected.id
        }
        setProjectTitle(loadedJob.source?.title || 'Untitled project')
      }).catch((reason) => { if (!cancelled) setError(reason instanceof Error ? reason : new Error(String(reason))) })
    return () => { cancelled = true }
  }, [jobId, reload, requestedClip, setProjectTitle])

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

  if (error && !job) return <div className="ac-empty-state"><ErrorNote error={error} /><div className="ac-toolbar"><button className="btn btn-primary" onClick={() => setReload((value) => value + 1)}>Try again</button><Link className="btn btn-ghost" to="/projects">My projects</Link></div></div>
  if (!job) return <div className="ac-empty-state" role="status">Loading clips…</div>

  const visible = clips.filter((clip) => {
    const matches = (clip.title + ' ' + clip.hook + ' ' + clip.reason).toLowerCase().includes(search.toLowerCase())
    const hasCurrentExport = clip.exports.some((entry) => entry.ratio === clip.ratio && entry.style === clip.caption_style)
    return matches && (filter === 'all' || (filter === 'kept' ? clip.status === 'kept' : hasCurrentExport && !dirtyIds.has(clip.id)))
  }).sort((a, b) => sort === 'duration' ? b.duration_s - a.duration_s : b.score - a.score)
  const selected= batchIds.map(id=>clips.find(c=>c.id===id)).filter((c):c is Clip=>!!c)
  const latest=(c:Clip)=>dirtyIds.has(c.id)?undefined:preferredExport(c,exportChoices[c.id])
  const saveIntro=async()=>{if(!intro)return;setBatchBusy(true);setError(null);try{const form=new FormData();form.append("export_ids",JSON.stringify(selected.map(c=>cleanMaster(c)?.id)));form.append("intro",intro);const r=await fetch("/api/intro-versions",{method:"POST",body:form});if(!r.ok)throw new Error((await r.json()).detail||"Intro render failed");const versions=await r.json() as {id:string;clip_id:string}[];const updated=await Promise.all(selected.map(c=>api.getClip(c.id)));updated.forEach(c=>updateClip(c));setExportChoices(p=>({...p,...Object.fromEntries(versions.map(v=>[v.clip_id,v.id]))}));setIntro(null)}catch(e){setError(e as Error)}finally{setBatchBusy(false)}}
  const toggle=(c:Clip)=>setBatchIds(ids=>ids.includes(c.id)?ids.filter(id=>id!==c.id):[...ids,c.id])
  const downloadBatch=async()=>{setBatchBusy(true);setError(null);try{const form=new FormData();form.append("export_ids",JSON.stringify(selected.map(c=>latest(c)?.id)));const r=await fetch("/api/batch-export",{method:"POST",body:form});if(!r.ok){const x=await r.json();throw new Error(x.detail||"Batch export failed")}const url=URL.createObjectURL(await r.blob());const a=document.createElement("a");a.href=url;a.download="autoclip-batch.zip";a.click();setTimeout(()=>URL.revokeObjectURL(url),30000)}catch(e){setError(e as Error)}finally{setBatchBusy(false)}}
  const addQueue=async(items:Clip[])=>{if(items.some(c=>!latest(c))||!items.length){setError(new Error("Export the selected clips first."));return}try{const r=await fetch("/api/publishing-draft/add",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({exports:Object.fromEntries(items.map(c=>[c.id,latest(c)!.id]))})});if(!r.ok)throw new Error((await r.json()).detail||"Could not add clips");navigate("/upload")}catch(e){setError(e as Error)}}
  const renameClip=async(c:Clip)=>{const title=window.prompt("Clip name",c.title);if(title?.trim())try{updateClip(await api.patchClip(c.id,{title:title.trim()}))}catch(e){setError(e as Error)}}
  const editing = clips.find((clip) => clip.id === editingId)
  const kept = clips.filter((clip) => clip.status === 'kept')

  return <>
    <div className="ac-page-heading"><h1>Clips ({visible.length})</h1><div className="ac-toolbar">
      <select className="ac-filter-select" aria-label="Filter clips" value={filter} onChange={(event) => setFilter(event.target.value)}><option value="all">All clips</option><option value="kept">Kept</option><option value="ready">Ready exports</option></select>
      <select className="ac-filter-select" aria-label="Sort clips" value={sort} onChange={(event) => setSort(event.target.value)}><option value="score">Highest score</option><option value="duration">Longest first</option></select>
      {kept.length > 0 && <button className="btn btn-primary" disabled={exporting.size > 0} onClick={() => { void (async () => { for (const clip of kept) await exportClip(clip) })().catch(() => undefined) }}>Export kept ({kept.length})</button>}
    </div></div>
    <div className="ac-panel mb-4 flex flex-wrap items-center gap-3"><button className="btn btn-ghost" onClick={()=>setBatchIds(visible.map(c=>c.id))}>Select all</button><button className="btn btn-ghost" onClick={()=>setBatchIds([])}>Clear</button><span>{selected.length} selected</span><label className="btn btn-ghost">Optional intro video<input type="file" accept="video/*" onChange={e=>setIntro(e.target.files?.[0]||null)} /></label>{intro&&<button className="btn btn-ghost" onClick={()=>setIntro(null)}>Remove intro</button>}<button className="btn btn-ghost" disabled={!intro||!selected.length||selected.some(c=>dirtyIds.has(c.id)||!cleanMaster(c))||batchBusy||exporting.size>0} onClick={()=>void saveIntro()}>Save intro to selected</button><button className="btn btn-primary" disabled={!selected.length||selected.some(c=>!latest(c))||batchBusy||exporting.size>0} onClick={()=>void downloadBatch()}>{batchBusy?"Building ZIP?":"Download selected ZIP"}</button><button className="btn btn-ghost" disabled={!selected.length||selected.some(c=>!latest(c))} onClick={()=>addQueue(selected)}>Add selected to upload queue</button><span className="text-xs text-ink-400">Save an intro to create a reusable version, then download or queue it.</span></div>
    {error && <div className="mb-4"><ErrorNote error={error} onDismiss={() => setError(null)} /></div>}
    {visible.length ? <ClipGallery clips={visible} selectedId={selectedId} onSelect={(clip) => setSelectedId(clip.id)} onEdit={(clip) => { setSelectedId(clip.id); setEditingId(clip.id) }} onScore={setScoreClip} onSchedule={clip=>addQueue([clip])} batchIds={batchIds} exportChoices={exportChoices} onExportChoice={(c,id)=>setExportChoices(p=>({...p,[c.id]:id}))} onBatchToggle={toggle} onRename={clip=>void renameClip(clip)} onExport={(clip) => { void exportClip(clip).catch(() => undefined) }} exporting={exporting} dirtyIds={dirtyIds} /> : <div className="ac-empty-state"><h2>{clips.length ? 'No matching clips' : 'No clips in this project yet'}</h2><p>{clips.length ? 'Adjust the search or filter to see more clips.' : 'Open project progress to check processing or retry a failed job.'}</p><Link className="btn btn-ghost" to={'/jobs/' + job.id}>Project progress</Link></div>}
    {scoreClip && <Modal title={'Selection score · ' + scoreClip.score} subtitle={scoreClip.title} onClose={() => setScoreClip(null)}><p>{scoreClip.reason || 'No selection explanation was returned for this clip.'}</p>{scoreClip.hook && <blockquote className="ac-score-hook">“{scoreClip.hook}”</blockquote>}<p className="ac-demo-note">Scores rank candidate clips. Separate quality grades are not available for this analysis, and no performance prediction is implied.</p></Modal>}
    {editing && <ClipEditor key={editing.id} clip={editing} job={job} styles={styles} onUpdate={updateClip} onClose={() => setEditingId(null)} onExport={exportClip} exporting={exporting.has(editing.id)} needsRender={dirtyIds.has(editing.id)} />}
  </>
}
