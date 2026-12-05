import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { request, useStudio } from '../studio'
import { Modal } from './Modal'
import './channel-browser.css'

export interface SavedChannel {
  id: string
  title: string
  url: string
}
type Video = { id: string; title: string; thumbnail: string; published: string }
export const channelPath = (pid: string) =>
  '/api/channels/profiles/' + encodeURIComponent(pid)

export function ChannelLookup({
  pid,
  onSaved,
}: {
  pid: string
  onSaved: (channel: SavedChannel) => void
}) {
  const [query, setQuery] = useState('')
  const [choices, setChoices] = useState<SavedChannel[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  async function find() {
    setLoading(true)
    setError('')
    setChoices([])
    try {
      const result = await request<SavedChannel[]>(
        channelPath(pid) + '/lookup',
        'POST',
        { query },
      )
      setChoices(result)
      if (!result.length)
        setError('No matching channels. Try the channel’s @handle or URL.')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }
  async function add(c: SavedChannel) {
    setLoading(true)
    setError('')
    try {
      const row = await request<SavedChannel>(
        channelPath(pid) + '/saved',
        'POST',
        { id: c.id },
      )
      onSaved(row)
      setChoices([])
      setQuery('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }
  return (
    <div className="yt-lookup">
      <label>
        Channel name, @handle or URL
        <input
          className="field"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              if (query.trim() && !loading) void find()
            }
          }}
        />
      </label>
      <button
        type="button"
        className="btn btn-ghost"
        disabled={loading || !query.trim()}
        onClick={() => void find()}
      >
        {loading ? 'Loading…' : 'Find channel'}
      </button>
      {error && <p role="alert">{error}</p>}
      {choices.map((c) => (
        <div key={c.id} className="yt-choice">
          <span>
            {c.title}
            <small>{c.id}</small>
          </span>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={loading}
            onClick={() => void add(c)}
          >
            Save channel
          </button>
        </div>
      ))}
    </div>
  )
}

export function ChannelBrowser({
  disabled,
  onSource,
}: {
  disabled: boolean
  onSource: (source: () => Promise<{ id: string }>) => Promise<void>
}) {
  const { profile } = useStudio()
  if (!profile) return null
  return (
    <ChannelPicker
      key={profile.id}
      pid={profile.id}
      disabled={disabled}
      onSource={onSource}
    />
  )
}

function ChannelPicker({
  pid,
  disabled,
  onSource,
}: {
  pid: string
  disabled: boolean
  onSource: (source: () => Promise<{ id: string }>) => Promise<void>
}) {
  const base = channelPath(pid)
  const [channels, setChannels] = useState<SavedChannel[]>([])
  const [selectedPage, setSelectedPage] = useState('')
  const [open, setOpen] = useState(false)
  const [adding, setAdding] = useState(false)
  const [videos, setVideos] = useState<Video[]>([])
  const [selected, setSelected] = useState<Video[]>([])
  const [next, setNext] = useState('')
  const [title, setTitle] = useState('')
  const [loading, setLoading] = useState(false)
  const [importing, setImporting] = useState(false)
  const [error, setError] = useState('')
  const sequence = useRef(0)
  useEffect(() => {
    let live = true
    request<SavedChannel[]>(base + '/saved')
      .then((rows) => {
        if (live) setChannels(rows)
      })
      .catch((e) => {
        if (live) setError(e.message)
      })
    return () => {
      live = false
      sequence.current++
    }
  }, [base])
  async function load(cid: string, token = '') {
    const seq = ++sequence.current
    setLoading(true)
    setError('')
    if (!token) {
      setVideos([])
      setNext('')
    }
    try {
      const page = await request<{ items: Video[]; next_page_token: string }>(
        base +
          '/saved/' +
          cid +
          '/videos' +
          (token ? '?page_token=' + encodeURIComponent(token) : ''),
      )
      if (seq !== sequence.current) return
      setVideos((prev) => [
        ...new Map(
          [...(token ? prev : []), ...page.items].map((v) => [v.id, v]),
        ).values(),
      ])
      setNext(page.next_page_token)
    } catch (e) {
      if (seq === sequence.current) setError((e as Error).message)
    } finally {
      if (seq === sequence.current) setLoading(false)
    }
  }
  function browse(id: string) {
    setSelectedPage(id)
    setOpen(true)
    setAdding(id === 'add')
    if (id !== 'add') void load(id)
    else {
      sequence.current++
      setVideos([])
      setNext('')
      setLoading(false)
      setError('')
    }
  }
  function move(index: number, by: number) {
    setSelected((list) => {
      const order = [...list]
      ;[order[index], order[index + by]] = [order[index + by], order[index]]
      return order
    })
  }
  function close() {
    if (importing) return
    setOpen(false)
    setSelected([])
    setTitle('')
    setSelectedPage('')
    sequence.current++
  }
  async function create() {
    if (importing || !selected.length) return
    setImporting(true)
    try {
      await onSource(() =>
        request<{ id: string }>(base + '/import', 'POST', {
          video_ids: selected.map((v) => v.id),
          title,
        }),
      )
      setOpen(false)
    } finally {
      setImporting(false)
    }
  }
  const select = (
    <label>
      Saved YouTube page
      <select
        className="field"
        value={selectedPage}
        disabled={disabled || importing}
        onChange={(e) => {
          if (e.target.value) browse(e.target.value)
        }}
      >
        <option value="">Choose a page</option>
        {channels.map((c) => (
          <option key={c.id} value={c.id}>
            {c.title}
          </option>
        ))}
        <option value="add">Add a YouTube page…</option>
      </select>
    </label>
  )
  return (
    <div className="yt-channel-entry">
      {select}
      {error && !open && <p role="alert">{error}</p>}
      {open && (
        <Modal
          title="YouTube channel videos"
          onClose={close}
          className="yt-channel-modal"
        >
          <div className="yt-picker">
            {select}
            {adding && (
              <ChannelLookup
                pid={pid}
                onSaved={(c) => {
                  setChannels((rows) => [
                    ...rows.filter((r) => r.id !== c.id),
                    c,
                  ])
                  browse(c.id)
                }}
              />
            )}
            {error && <p role="alert">{error}</p>}
            {videos.length > 0 && (
              <div className="yt-videos">
                {videos.map((v) => {
                  const at = selected.findIndex((s) => s.id === v.id)
                  return (
                    <label key={v.id} className="yt-video">
                      <input
                        type="checkbox"
                        disabled={importing}
                        checked={at >= 0}
                        onChange={() =>
                          setSelected((rows) =>
                            at >= 0
                              ? rows.filter((s) => s.id !== v.id)
                              : [...rows, v],
                          )
                        }
                      />
                      <img src={v.thumbnail} alt="" loading="lazy" />
                      <span>{v.title}</span>
                    </label>
                  )
                })}
              </div>
            )}
            {loading && <p role="status">Loading videos…</p>}
            {!loading && !adding && !error && videos.length === 0 && (
              <p>No public videos on this page.</p>
            )}
            {next && (
              <button
                className="btn btn-ghost"
                disabled={loading || importing}
                onClick={() => void load(selectedPage, next)}
              >
                Load more videos
              </button>
            )}
            {selected.length > 0 && (
              <section className="yt-order">
                <h3>Playback order ({selected.length})</h3>
                <ol>
                  {selected.map((v, i) => (
                    <li key={v.id}>
                      <span>{v.title}</span>
                      <button
                        aria-label={'Move ' + v.title + ' up'}
                        disabled={!i || importing}
                        onClick={() => move(i, -1)}
                      >
                        ↑
                      </button>
                      <button
                        aria-label={'Move ' + v.title + ' down'}
                        disabled={i === selected.length - 1 || importing}
                        onClick={() => move(i, 1)}
                      >
                        ↓
                      </button>
                      <button
                        disabled={importing}
                        onClick={() =>
                          setSelected((rows) =>
                            rows.filter((x) => x.id !== v.id),
                          )
                        }
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ol>
                {selected.length > 1 && (
                  <label>
                    Mashup title
                    <input
                      className="field"
                      value={title}
                      onChange={(e) => setTitle(e.target.value)}
                      maxLength={180}
                    />
                  </label>
                )}
                <button
                  className="btn btn-primary"
                  disabled={importing || selected.length > 100}
                  onClick={() => void create()}
                >
                  {importing
                    ? 'Importing sources…'
                    : selected.length === 1
                      ? 'Create clip project'
                      : 'Join videos and create project'}
                </button>
                {selected.length > 100 && (
                  <p>Select up to 100 sources per project.</p>
                )}
              </section>
            )}
            <Link to="/monitoring">
              Channel monitoring and release schedules
            </Link>
          </div>
        </Modal>
      )}
    </div>
  )
}
