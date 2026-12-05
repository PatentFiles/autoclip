import { useEffect, useRef, useState } from 'react'
import { formatTimecode, type Word } from '../api'

export function CaptionEditor({ words, onChange, onSave, saving, dirty, time, onSeek }: {
  words: Word[]; onChange: (words: Word[]) => void; onSave: () => void
  saving: boolean; dirty: boolean; time?: number; onSeek?: (time: number) => void
}) {
  const [editing, setEditing] = useState<number | null>(null)
  const [follow, setFollow] = useState(true)
  const scroll = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const active = time === undefined ? -1 : words.findIndex(w => time >= w.start && time < w.end)
  useEffect(() => setEditing(null), [words.length])
  useEffect(() => {
    if (!follow || active < 0 || !scroll.current) return
    const el = scroll.current.querySelector<HTMLElement>(`[data-word-index="${active}"]`)
    if (!el) return
    const parent = scroll.current.getBoundingClientRect(), child = el.getBoundingClientRect()
    if (child.top < parent.top || child.bottom > parent.bottom) {
      scroll.current.scrollTop += child.top - parent.top - parent.height / 3
    }
  }, [active, follow])
  const select = (index: number) => {
    setEditing(index)
    onSeek?.(words[index].start)
    requestAnimationFrame(() => { input.current?.focus(); input.current?.select() })
  }
  return <div>
    <div className="flex items-center justify-between border-b border-ink-800 pb-2">
      <span className="eyebrow">Transcript ? {words.length} words</span>
      <label className="ac-follow"><input type="checkbox" checked={follow} onChange={e => setFollow(e.target.checked)} /> Follow playback</label>
    </div>
    <div ref={scroll} className="ac-transcript-scroll">
      {words.map((word,index) => <button type="button" data-word-index={index} key={index} onClick={() => select(index)} title={formatTimecode(word.start)} className={'ac-transcript-word'+(active===index?' is-speaking':'')+(editing===index?' is-editing':'')}>{word.text}</button>)}
      {!words.length && <p>No transcript for this clip yet.</p>}
    </div>
    {editing !== null && words[editing] && <div className="ac-word-edit">
      <label>Correct word ? {formatTimecode(words[editing].start)}
        <input ref={input} aria-label="Correct selected word" value={words[editing].text} onChange={e=>onChange(words.map((w,i)=>i===editing?{...w,text:e.target.value}:w))}
          onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();setEditing(null)} if(e.key==='Tab'){const next=editing+(e.shiftKey?-1:1);if(next>=0&&next<words.length){e.preventDefault();select(next)}}}} />
      </label>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-ghost" disabled={editing===0} onClick={()=>select(editing-1)}>Previous</button>
        <button type="button" className="btn btn-ghost" disabled={editing===words.length-1} onClick={()=>select(editing+1)}>Next</button>
        <button type="button" className="btn btn-ghost" onClick={()=>setEditing(null)}>Done editing</button>
      </div>
    </div>}
    <div className="mt-4 flex items-center gap-4">
      <button type="button" onClick={onSave} disabled={!dirty||saving||words.some(w=>!w.text.trim())} className="btn btn-primary">{saving?'Saving?':'Save edits'}</button>
      <span className="text-xs text-ink-500">{dirty?'Unsaved changes':'Click a word to seek and correct it'}</span>
    </div>
  </div>
}
