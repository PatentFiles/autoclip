import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { cloudDatabase, useCloudSession } from './CloudData'
import { call, configured } from './client'

type Channel = {
  id: string; platform: string; handle: string; enabled: boolean; channel_id: string | null;
  last_checked_at: string | null; last_video_id: string | null; last_error: string | null; created_at: string
}
type Upload = { id: string; video_id: string; title: string; published_at: string | null; channel_row_id: string }
function normalizeHandle(input: string) {
  const raw = input.trim()
  if (/^UC[a-zA-Z0-9_-]{22}$/.test(raw)) return raw
  if (/^https?:\/\//i.test(raw)) {
    try {
      const u = new URL(raw)
      if (!['youtube.com', 'www.youtube.com', 'm.youtube.com'].includes(u.hostname)) return ''
      const match = u.pathname.match(/^\/(@[a-zA-Z0-9_.-]{3,100}|channel\/UC[a-zA-Z0-9_-]{22})\/?$/)
      return match ? match[1].replace(/^channel\//, '') : ''
    } catch { return '' }
  }
  const handle = raw.startsWith('@') ? raw : '@' + raw
  return /^@[a-zA-Z0-9_.-]{3,100}$/.test(handle) ? handle : ''
}
export function CloudMonitoringPage() {
  const session = useCloudSession()
  const db = cloudDatabase()
  const [handle, setHandle] = useState('')
  const [rows, setRows] = useState<Channel[]>([])
  const [uploads, setUploads] = useState<Upload[]>([])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState('')
  const [loading, setLoading] = useState(true)
  const refresh = useCallback(async () => {
    const [channels, videos] = await Promise.all([
      db.from('autoclip_channels').select('id,platform,handle,enabled,channel_id,last_checked_at,last_video_id,last_error,created_at')
        .eq('user_id', session.user.id).order('created_at', { ascending: false }),
      db.from('autoclip_monitored_uploads').select('id,video_id,title,published_at,channel_row_id')
        .eq('user_id', session.user.id).order('created_at', { ascending: false }).limit(40),
    ])
    if (channels.error || videos.error) throw channels.error || videos.error
    setRows((channels.data || []) as Channel[])
    setUploads((videos.data || []) as Upload[])
  }, [db, session.user.id])
  useEffect(() => {
    let active = true
    void refresh().catch(e => { if (active) setError(String(e)) }).finally(() => { if (active) setLoading(false) })
    const interval = window.setInterval(() => { void refresh().catch(() => undefined) }, 45000)
    return () => { active = false; window.clearInterval(interval) }
  }, [refresh])
  async function add(e: FormEvent) {
    e.preventDefault(); setError(''); setNotice('')
    const normalized = normalizeHandle(handle)
    if (!normalized) { setError('Use a YouTube @handle or a channel ID (UC…).'); return }
    setBusy('add')
    try {
      const { error: failure } = await db.from('autoclip_channels').insert({
        user_id: session.user.id, platform: 'youtube', handle: normalized,
        enabled: configured,
      })
      if (failure) throw failure
      setHandle('')
      await refresh()
      setNotice(configured ? 'Channel saved. Use Check now to verify it and discover its newest uploads.' : 'Channel saved. Automatic checks will be enabled after the channel API service is deployed.')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy('') }
  }
  async function scan(id: string) {
    if (!configured) return
    setBusy(id); setError(''); setNotice('')
    try {
      const answer = await call<{ checked: boolean; discovered: number }>(session, '/v1/channels/' + id + '/scan', 'POST', {})
      await refresh()
      setNotice(answer.discovered ? 'Found ' + answer.discovered + ' new uploads.' : 'Channel checked. No new uploads found.')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy('') }
  }
  async function toggle(item: Channel) {
    if (!configured && !item.enabled) { setError('Deploy the channel monitoring API before enabling background checks.'); return }
    setBusy(item.id)
    try {
      const { error: failure } = await db.from('autoclip_channels').update({ enabled: !item.enabled })
        .eq('id', item.id).eq('user_id', session.user.id)
      if (failure) throw failure
      await refresh()
    } catch (e) { setError(String(e)) } finally { setBusy('') }
  }
  async function remove(id: string) {
    setBusy(id)
    try {
      const { error: failure } = await db.from('autoclip_channels').delete().eq('id', id).eq('user_id', session.user.id)
      if (failure) throw failure
      await refresh()
    } catch (e) { setError(String(e)) } finally { setBusy('') }
  }
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Channel monitoring</h1><p>Track new uploads from selected YouTube channels and see discoveries in your activity feed.</p></div></header>
    <section className="ac-panel ac-form">
      <h2>Add a channel</h2>
      <form onSubmit={e => { void add(e) }} className="ac-inline-form">
        <input aria-label="YouTube channel" placeholder="@channel, channel URL or UC channel ID" maxLength={200}
          value={handle} onChange={e => setHandle(e.target.value)} required />
        <button className="btn btn-primary" type="submit" disabled={!handle.trim() || !!busy}>{busy === 'add' ? 'Adding…' : 'Monitor channel'}</button>
      </form>
      <p className="ac-muted">The first check establishes a baseline; subsequent checks notify you about newly published videos. Public YouTube channel monitoring requires a YouTube Data API key and a running polling service.</p>
    </section>
    {loading ? <p role="status">Loading channels…</p> : rows.length ? <section className="ac-panel ac-form">
      <h2>Tracked channels ({rows.length})</h2>
      {rows.map(item => <div key={item.id} className="ac-project-row ac-channel-row">
        <div className="ac-project-row-title"><strong>{item.handle}</strong>
          <small>{item.last_checked_at ? 'Last checked ' + new Date(item.last_checked_at).toLocaleString() : 'Never checked'} · {item.enabled ? 'Enabled' : 'Paused'}</small>
          {item.last_error && <small className="ac-error-text">{item.last_error}</small>}
        </div>
        <div className="wc-buttons">
          <button className="btn btn-ghost" disabled={!configured || !!busy} onClick={() => { void scan(item.id) }}>{busy === item.id ? 'Checking…' : 'Check now'}</button>
          <button className="btn btn-ghost" disabled={!!busy} onClick={() => { void toggle(item) }}>{item.enabled ? 'Pause' : 'Enable'}</button>
          <button className="btn btn-ghost" disabled={!!busy} onClick={() => { void remove(item.id) }}>Remove</button>
        </div>
      </div>)}
    </section> : <section className="ac-empty-state"><h2>No monitored channels</h2><p>Add a YouTube channel to start building your monitoring list.</p></section>}
    {uploads.length > 0 && <section className="ac-panel ac-form"><h2>Recently discovered uploads</h2>
      {uploads.map(video => <div className="ac-project-row" key={video.id}><div className="ac-project-row-title">
        <strong>{video.title}</strong><small>{video.published_at ? new Date(video.published_at).toLocaleString() : 'New video'}</small></div>
        <a className="btn btn-ghost" href={'https://www.youtube.com/watch?v=' + encodeURIComponent(video.video_id)} target="_blank" rel="noreferrer">Watch video</a>
      </div>)}
    </section>}
    {!configured && <p className="ac-muted">The public website is saving your channel settings in Supabase, but cannot poll YouTube until the hosted API is connected.</p>}
    {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
  </div>
}
