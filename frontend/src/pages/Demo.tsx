import { useEffect, useState } from 'react'

import { type Clip } from '../api'
import { ClipGallery, type SampleMedia } from '../components/ClipGallery'
import { Modal } from '../components/Modal'
import { useWorkspace } from '../workspace'

const TITLES = ['The turn that changes everything', 'Finding the perfect line', 'Commit to the corner', 'One run, no second take', 'The moment it all clicks', 'Smooth is fast']
const SCORES = [98, 96, 92, 90, 88, 78]
const POSITIONS = ['57%', '32%', '41%', '34%', '73%', '68%']
const STARTS = [0, 2, 4, 6, 9, 12]

/** Deliberate demo data: never a fallback for a failed live API request.
 * The supplied footage is licensed real video; titles and scores are examples. */
const SAMPLE_CLIPS: Clip[] = TITLES.map((title, index) => ({
  id: 'sample-' + (index + 1), job_id: 'sample', rank: index + 1,
  start_s: STARTS[index], end_s: 15.98, duration_s: 15.98 - STARTS[index],
  start_word: 0, end_word: 0, title, hook: 'An example opening hook for the clip workspace.',
  score: SCORES[index], reason: 'This is an illustrative score used to demonstrate the layout. It is not an AI evaluation of this sample footage.',
  status: 'candidate', user_trimmed: false, caption_style: 'bold_pop', ratio: '9:16', exports: [],
}))
const SAMPLE_MEDIA: Record<string, SampleMedia> = Object.fromEntries(SAMPLE_CLIPS.map((clip, index) => [clip.id, {
  src: '/demo/sample.mp4', poster: '/demo/poster-' + (index + 1) + '.jpg', start: STARTS[index], position: POSITIONS[index],
  grades: index < 2 ? ['A+', 'A', 'A+', 'A'] : index < 5 ? ['A', 'A', 'A', 'A−'] : ['B+', 'B', 'A−', 'B'],
}]))

export function Demo() {
  const { search, setProjectTitle, openPanel } = useWorkspace()
  const [clips, setClips] = useState(SAMPLE_CLIPS)
  const [selectedId, setSelectedId] = useState(SAMPLE_CLIPS[0].id)
  const [editing, setEditing] = useState<Clip | null>(null)
  const [scoreClip, setScoreClip] = useState<Clip | null>(null)
  const [sort, setSort] = useState('score')
  const [draftTitle, setDraftTitle] = useState('')
  const [draftCaption, setDraftCaption] = useState('FIND YOUR LINE')
  const [draftRatio, setDraftRatio] = useState('9:16')

  useEffect(() => { setProjectTitle('How your videos become vertical clips') }, [setProjectTitle])
  const visible = clips.filter((clip) => (clip.title + ' ' + clip.hook + ' ' + clip.reason).toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => sort === 'duration' ? b.duration_s - a.duration_s : b.score - a.score)
  const edit = (clip: Clip) => { setSelectedId(clip.id); setEditing(clip); setDraftTitle(clip.title); setDraftRatio(clip.ratio) }

  return <>
    <div className="ac-page-heading"><h1>Sample clips ({visible.length})</h1><div className="ac-toolbar"><select aria-label="Sort clips" className="ac-filter-select" value={sort} onChange={(event) => setSort(event.target.value)}><option value="score">Highest score</option><option value="duration">Longest first</option></select></div></div>
    {visible.length ? <ClipGallery clips={visible} selectedId={selectedId} onSelect={(clip) => setSelectedId(clip.id)} onEdit={edit} onScore={setScoreClip} onSchedule={() => openPanel('calendar')} onExport={() => {}} samples={SAMPLE_MEDIA} /> : <div className="ac-empty-state"><h2>No matching clips</h2><p>Try another title or hook in the search field.</p></div>}
    <p className="ac-demo-note">Sample workspace · Titles and scores are illustrative · Silent, licensed footage. <a href="/demo/CREDITS.txt" target="_blank" rel="noreferrer">Sample footage credits</a></p>
    {scoreClip && <Modal title={'Sample score · ' + scoreClip.score} subtitle={scoreClip.title} onClose={() => setScoreClip(null)}><p>{scoreClip.reason}</p><p className="mt-4 text-sm text-ink-400">Live projects use the ranking returned by your selected AI provider. Separate Hook, Flow, Value, and Trend grades remain unscored until supported by real analysis.</p></Modal>}
    {editing && <Modal title="Explore the clip editor" subtitle="Sample preview · These controls do not upload or publish footage." className="ac-editor-modal" onClose={() => setEditing(null)}>
      <div className="ac-editor-grid">
        <section className="ac-editor-player">
          <div className="ac-demo-editor-video" style={{ aspectRatio: draftRatio.replace(':', '/') }}>
            <video src="/demo/sample.mp4" poster={SAMPLE_MEDIA[editing.id].poster} controls playsInline muted style={{ objectPosition: SAMPLE_MEDIA[editing.id].position }} />
            {draftCaption && <span className="ac-demo-caption">{draftCaption}</span>}
          </div>
          <p className="ac-demo-note">The preview uses the same licensed sample file. Caption and ratio changes here are visual previews.</p>
        </section>
        <section className="ac-editor-details">
          <label className="ac-form-label">Clip title<input className="field" value={draftTitle} onChange={(event) => setDraftTitle(event.target.value)} maxLength={200} /></label>
          <label className="ac-form-label">Caption preview<input className="field" value={draftCaption} onChange={(event) => setDraftCaption(event.target.value)} maxLength={70} /></label>
          <fieldset className="ac-demo-ratios"><legend>Aspect ratio</legend>{['9:16', '1:1', '16:9'].map((ratio) => <button key={ratio} className={'btn ' + (ratio === draftRatio ? 'btn-primary' : 'btn-ghost')} onClick={() => setDraftRatio(ratio)}>{ratio}</button>)}</fieldset>
          <p className="text-sm text-ink-400">In a live project, this editor also loads the source transcript, trim controls, caption presets, and real export actions from your clipping engine.</p>
          <button className="btn btn-primary" onClick={() => { setClips((current) => current.map((clip) => clip.id === editing.id ? { ...clip, title: draftTitle.trim() || clip.title } : clip)); setEditing(null) }}>Save sample title</button>
          <a className="btn btn-ghost" href="/demo/sample.mp4" download="sample-skateboarding.mp4">Download sample footage</a>
        </section>
      </div>
    </Modal>}
  </>
}
