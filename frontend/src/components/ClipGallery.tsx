import { Fragment, useEffect, useRef, useState } from 'react'

import { type Clip, formatDuration } from '../api'
import { Icon } from './Icon'
import { currentVersions, preferredExport } from '../exportVersions'

export interface SampleMedia {
  src: string
  poster: string
  start: number
  position: string
  grades: string[]
}

interface ClipCardProps {
  clip: Clip
  selected: boolean
  onSelect: () => void
  onEdit: () => void
  onScore: () => void
  onSchedule: () => void
  onExport: () => void
  exporting?: boolean
  needsRender?: boolean
  sample?: SampleMedia
  batchSelected?: boolean
  onBatchToggle?: () => void
  onRename?: () => void
  exportChoice?: string
  onExportChoice?: (id:string) => void
}

/** Cards play already-rendered assets. Source footage and full editor state are
 * loaded only in the editor, so browsing many cards does not mount many workers. */
function ClipCard({ clip, selected, onSelect, onEdit, onScore, onSchedule, onExport, exporting, needsRender, sample, batchSelected, onBatchToggle, onRename, exportChoice, onExportChoice }: ClipCardProps) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [playing, setPlaying] = useState(false)
  const [failed, setFailed] = useState(false)
  const [playError, setPlayError] = useState('')
  // The API returns newest first; explicitly sorting also supports older cached responses.
  const matching = preferredExport(clip, exportChoice)
  const versions = currentVersions(clip)
  const media = sample?.src ?? (!needsRender ? matching?.download_url : undefined)

  const poster = sample?.poster ?? `/api/clips/${clip.id}/thumbnail${matching && !needsRender ? `?export_id=${matching.id}` : ''}`
  useEffect(() => {
    setFailed(false)
    setPlaying(false)
    setPlayError('')
  }, [media])

  const togglePlayback = async () => {
    onSelect()
    const video = videoRef.current
    if (!video) return
    if (!video.paused) { video.pause(); return }
    if (sample && (video.ended || video.currentTime < sample.start)) video.currentTime = sample.start
    try { await video.play(); setPlayError('') }
    catch { setPlayError('Playback could not start. Try again or open the editor.') }
  }

  return (
    <article className={'ac-clip-card' + (selected ? ' is-selected' : '') + (clip.status === 'discarded' ? ' is-discarded' : '')} tabIndex={0} aria-label={clip.title || 'Untitled clip'} onClick={onSelect} onKeyDown={(event) => {
      if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); onSelect() }
    }}>
      <div className="ac-card-top"><span className={'ac-badge ' + (sample ? 'is-sample' : needsRender ? 'is-pending' : matching ? 'is-ready' : '')}>{sample ? 'Sample clip' : needsRender ? 'Edits saved' : clip.status === 'discarded' ? 'Discarded' : matching ? 'Ready clip' : 'Selected clip'}</span><span className="ac-card-duration">{formatDuration(clip.duration_s)} {onBatchToggle && <input type="checkbox" aria-label={"Select "+clip.title} checked={!!batchSelected} onClick={e=>e.stopPropagation()} onChange={onBatchToggle}/>}</span></div>
      <div className="ac-card-media">
        <div className="ac-video-frame">
          {media && !failed ? <>
            <video ref={videoRef} data-clip-preview src={media} poster={poster} preload={sample ? 'none' : 'metadata'} playsInline muted={Boolean(sample)} controls={playing} style={sample ? { objectFit: 'cover', objectPosition: sample.position } : undefined}
              aria-label={'Preview: ' + clip.title}
              onLoadedMetadata={(event) => { if (sample) event.currentTarget.currentTime = Math.min(sample.start, Math.max(0, event.currentTarget.duration - 1)) }}
              onPlay={(event) => {
                document.querySelectorAll<HTMLVideoElement>('video[data-clip-preview]').forEach((video) => { if (video !== event.currentTarget) video.pause() })
                setPlaying(true); onSelect()
              }}
              onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} onError={() => setFailed(true)} />
            {!playing && <button type="button" className="ac-play-button" onClick={(event) => { event.stopPropagation(); void togglePlayback() }} aria-label={'Play ' + clip.title}><Icon name="play" /></button>}
            <span className="ac-media-check" title={sample ? 'Sample footage' : 'Rendered export'}><Icon name="checkCircle" size={15} /></span>
          </> : <button type="button" className="ac-media-missing ac-poster-button" onClick={(event) => { event.stopPropagation(); onEdit() }}><img src={poster} alt="" loading="lazy" onError={event => { event.currentTarget.hidden = true }} /><span>{failed ? 'Preview unavailable' : needsRender ? 'Export to apply edits' : 'Open clip preview'}</span></button>}
        </div>
      </div>
      <div className="ac-card-meta">
        <button className={'ac-score' + (clip.score >= 85 ? ' is-high' : '')} type="button" onClick={(event) => { event.stopPropagation(); onScore() }} aria-label={'View ' + (sample ? 'sample ' : '') + 'score ' + clip.score + ' for ' + clip.title} title={sample ? 'Illustrative sample score' : 'View selection rationale'}><span aria-hidden="true">{clip.score >= 85 ? '🔥' : '🚀'}</span>{clip.score}</button>
        <div className="ac-card-actions">
          <button className="ac-icon-button" onClick={(event) => { event.stopPropagation(); onSchedule() }} aria-label={'Add to upload queue ' + clip.title} title="Add to upload queue"><Icon name="calendar" /></button>
          {media && !needsRender ? <a className="ac-icon-button" href={media} download={sample ? 'sample-skateboarding.mp4' : undefined} onClick={(event) => event.stopPropagation()} aria-label={sample ? 'Download sample footage for ' + clip.title : 'Download ' + clip.title} title={sample ? 'Download original sample footage' : 'Download export'}><Icon name="download" /></a> : <button className="ac-icon-button" onClick={(event) => { event.stopPropagation(); onExport() }} disabled={exporting} aria-label={'Export ' + clip.title} title={exporting ? 'Rendering…' : 'Render export'}><Icon name={exporting ? 'refresh' : 'download'} className={exporting ? 'ac-spinning' : ''} /></button>}
          <button className="ac-icon-button" onClick={(event) => { event.stopPropagation(); onEdit() }} aria-label={'Edit ' + clip.title} title="Edit clip"><Icon name="scissors" /></button>
        </div>
      </div>
      <div className="flex items-center justify-between gap-2"><h2 className="ac-card-title" title={clip.title}>{clip.title || 'Untitled clip'}</h2>{onRename&&<button type="button" className="btn btn-quiet" onClick={e=>{e.stopPropagation();onRename()}}>Rename</button>}</div>
      {versions.length>1&&<select aria-label={"Export version for "+clip.title} className="ac-filter-select" value={matching?.id||""} onClick={e=>e.stopPropagation()} onChange={e=>onExportChoice?.(e.target.value)}>{versions.map(v=><option key={v.id} value={v.id}>{v.base_export_id?"Intro: "+v.intro_name:"Clean master"}</option>)}</select>}
      <div className="ac-quality-tags" aria-label="Quality dimensions">
        {['Hook', 'Flow', 'Value', 'Trend'].map((label, index) => <span key={label} className={'ac-quality-tag' + (sample ? '' : ' is-unscored')} title={sample ? 'Illustrative sample grade; not a measured result' : label + ' has not been separately scored'}>{sample?.grades[index] ?? '—'} {label}</span>)}
      </div>
      {playError && <p role="alert" className="ac-inline-error">{playError}</p>}
    </article>
  )
}

interface GalleryProps {
  clips: Clip[]
  selectedId: string | null
  onSelect: (clip: Clip) => void
  onEdit: (clip: Clip) => void
  onScore: (clip: Clip) => void
  onSchedule: (clip: Clip) => void
  onExport: (clip: Clip) => void
  exporting?: Set<string>
  dirtyIds?: Set<string>
  samples?: Record<string, SampleMedia>
  batchIds?: string[]
  onBatchToggle?: (clip: Clip) => void
  onRename?: (clip: Clip) => void
  exportChoices?: Record<string,string>
  onExportChoice?: (clip:Clip,id:string)=>void
}

export function ClipGallery({ clips, selectedId, onSelect, onEdit, onScore, onSchedule, onExport, exporting, dirtyIds, samples, batchIds, onBatchToggle, onRename, exportChoices, onExportChoice }: GalleryProps) {
  const feature = <aside className="ac-feature-card"><span className="ac-feature-label"><Icon name="sparkles" size={13} /> WORKSPACE</span><div className="ac-feature-body"><h2>Give every clip a polished finish</h2><p><Icon name="film" size={15} />Smart vertical framing</p><p><Icon name="scissors" size={15} />Precise trims and captions</p></div><button type="button" className="ac-feature-action" onClick={() => { if (clips[0]) onEdit(clips[0]) }}><Icon name="play" size={15} />{samples ? 'Explore the editor' : 'Edit a clip'}</button></aside>
  return (
    <div className="ac-gallery" aria-label="Clips">
      {clips.map((clip, index) => <Fragment key={clip.id}>{samples && index === 3 && feature}<ClipCard clip={clip} selected={clip.id === selectedId} onSelect={() => onSelect(clip)} onEdit={() => onEdit(clip)} onScore={() => onScore(clip)} onSchedule={() => onSchedule(clip)} onExport={() => onExport(clip)} exporting={exporting?.has(clip.id)} needsRender={dirtyIds?.has(clip.id)} sample={samples?.[clip.id]} batchSelected={batchIds?.includes(clip.id)} onBatchToggle={onBatchToggle?()=>onBatchToggle(clip):undefined} onRename={onRename?()=>onRename(clip):undefined} exportChoice={exportChoices?.[clip.id]} onExportChoice={id=>onExportChoice?.(clip,id)} /></Fragment>)}
      {samples && clips.length > 0 && clips.length < 4 && feature}
    </div>
  )
}
