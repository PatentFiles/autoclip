import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Icon } from '../components/Icon'
import { cloudDatabase, useCloudSession } from './CloudData'

type Activity = {
  id: number
  kind: string
  title: string
  body: string
  href: string
  read_at: string | null
  created_at: string
}
const allowed = new Set(['/projects', '/upload', '/monitoring', '/referrals', '/library', '/billing'])
export function CloudNotifications() {
  const db = cloudDatabase()
  const session = useCloudSession()
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<Activity[]>([])
  const [unread, setUnread] = useState(0)
  const [error, setError] = useState('')
  const refresh = useCallback(async () => {
    const [activity, count] = await Promise.all([
      db.from('autoclip_notifications').select('id,kind,title,body,href,read_at,created_at')
        .eq('user_id', session.user.id).order('created_at', { ascending: false }).limit(30),
      db.from('autoclip_notifications').select('id', { count: 'exact', head: true })
        .eq('user_id', session.user.id).is('read_at', null),
    ])
    if (activity.error || count.error) throw activity.error || count.error
    setItems((activity.data || []) as Activity[])
    setUnread(count.count || 0); setError('')
  }, [db, session.user.id])
  useEffect(() => {
    void refresh().catch(() => undefined)
    const id = window.setInterval(() => { void refresh().catch(() => undefined) }, 30000)
    return () => window.clearInterval(id)
  }, [refresh])
  useEffect(() => {
    if (!open) return
    const onEscape = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onEscape)
    void refresh().catch(e => setError(String(e)))
    return () => window.removeEventListener('keydown', onEscape)
  }, [open, refresh])
  async function markRead(ids: number[]) {
    if (!ids.length) return
    const { error: err } = await db.from('autoclip_notifications').update({ read_at: new Date().toISOString() })
      .eq('user_id', session.user.id).in('id', ids)
    if (err) { setError(err.message); return }
    await refresh().catch(e => setError(String(e)))
  }
  return <>
    <button type="button" className="cloud-action ac-notify-toggle" aria-expanded={open}
      aria-label={'Activity notifications' + (unread ? ', ' + unread + ' unread' : '')}
      onClick={() => setOpen(v => !v)}>
      <Icon name="bell" /><span className="ac-action-text">Activity</span>
      {unread > 0 && <span className="ac-notify-count">{unread > 99 ? '99+' : unread}</span>}
    </button>
    {open && <div className="ac-flyout-backdrop" onMouseDown={() => setOpen(false)}>
      <section className="ac-notification-panel" role="dialog" aria-label="Activity notifications" onMouseDown={e => e.stopPropagation()}>
        <div className="ac-notification-heading"><h2>Activity</h2>
          <div className="wc-buttons">
            <button className="btn btn-ghost" disabled={!unread} onClick={() => { void markRead(items.filter(v => !v.read_at).map(v => v.id)) }}>Mark all read</button>
            <button className="btn btn-ghost" aria-label="Close notifications" onClick={() => setOpen(false)}>Close</button>
          </div>
        </div>
        {error && <p role="alert">{error}</p>}
        {!items.length ? <p className="ac-muted">No activity yet. Job updates, imports, publishing and new channel videos will appear here.</p>
          : <div className="ac-notification-list">{items.map(item => <div key={item.id} className={'ac-notification-item' + (item.read_at ? '' : ' is-unread')}>
              <div><small>{new Date(item.created_at).toLocaleString()}</small>
                <Link to={allowed.has(item.href) ? item.href : '/projects'}
                  onClick={() => { void markRead([item.id]); setOpen(false) }}>{item.title}</Link>
                <p>{item.body}</p></div>
              {!item.read_at && <button className="ac-mark-read" title="Mark as read" aria-label={'Mark ' + item.title + ' as read'}
                onClick={() => { void markRead([item.id]) }}>✓</button>}
            </div>)}</div>}
      </section>
    </div>}
  </>
}
