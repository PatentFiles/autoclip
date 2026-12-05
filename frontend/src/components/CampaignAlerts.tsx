import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { request, useStudio } from '../studio'
export type Deadline = {
  id: string
  name: string
  label: string
  basis: string
  deadline: string
}
const notifyKey = 'autoclip-campaign-notifications'
export function NotificationControl() {
  const [enabled, setEnabled] = useState(
      localStorage.getItem(notifyKey) === 'yes' &&
        window.Notification?.permission === 'granted',
    ),
    [notice, setNotice] = useState('')
  if (!('Notification' in window)) return null
  return (
    <>
      <button
        className="btn btn-ghost"
        onClick={async () => {
          if (enabled) {
            localStorage.removeItem(notifyKey)
            setEnabled(false)
            return
          }
          const ok = (await Notification.requestPermission()) === 'granted'
          if (ok) localStorage.setItem(notifyKey, 'yes')
          setEnabled(ok)
          setNotice(
            ok
              ? 'Reminders enabled while AutoClip is open.'
              : 'Browser notification permission is off. Deadlines still appear here.',
          )
        }}
      >
        {enabled ? 'Turn off desktop reminders' : 'Enable desktop reminders'}
      </button>
      {notice && <small role="status">{notice}</small>}
    </>
  )
}
export function CampaignAlerts() {
  const { profile } = useStudio(),
    { pathname } = useLocation()
  const [count, setCount] = useState(0)
  useEffect(() => {
    let live = true
    setCount(0)
    if (!profile) return
    async function poll() {
      try {
        const list = await request<Deadline[]>(
          '/api/studio/profiles/' + profile!.id + '/rewards/deadlines',
        )
        if (!live) return
        const soon = list.filter((d) => {
          const left = Date.parse(d.deadline) - Date.now()
          return left > 0 && left <= 30 * 60000
        })
        setCount(soon.length)
        if (
          localStorage.getItem(notifyKey) !== 'yes' ||
          window.Notification?.permission !== 'granted'
        )
          return
        for (const d of soon) {
          const key =
            'ac-reminder:' + profile!.id + ':' + d.id + ':' + d.deadline
          if (localStorage.getItem(key)) continue
          const n = new Notification('Campaign submission due', {
            body:
              d.name +
              ' · ' +
              d.label +
              ' · ' +
              new Date(d.deadline).toLocaleTimeString(),
            tag: key,
          })
          localStorage.setItem(key, '1')
          n.onclick = () => {
            window.focus()
            window.location.hash = ''
            window.location.assign('/rewards')
          }
        }
      } catch {
        /* A temporarily unavailable queue is retried on the next poll. */
      }
    }
    void poll()
    const t = setInterval(poll, 30000)
    return () => {
      live = false
      clearInterval(t)
    }
  }, [profile?.id])
  return count > 0 && pathname !== '/rewards' ? (
    <Link className="v6-alert" to="/rewards">
      {count} campaign submission{count === 1 ? '' : 's'} due within 30 minutes
      →
    </Link>
  ) : null
}
export function PublicationClock({
  path,
  link,
  deadline,
  reload,
}: {
  path: string
  link: string
  deadline?: Deadline
  reload: () => Promise<void>
}) {
  const [at, setAt] = useState(''),
    [issue, setIssue] = useState(''),
    [busy, setBusy] = useState(false)
  return (
    <div className="ac-form">
      {deadline && (
        <strong>
          {deadline.basis === 'observed'
            ? 'Estimated submission deadline'
            : 'Submission deadline'}{' '}
          · {new Date(deadline.deadline).toLocaleString()}
          {Date.now() > Date.parse(deadline.deadline) ? ' · elapsed' : ''}
        </strong>
      )}
      <details>
        <summary>
          {deadline ? 'Correct publication time' : 'Record public posting time'}
        </summary>
        <div className="ac-form">
          <label>
            Published at (local time)
            <input
              type="datetime-local"
              value={at}
              onChange={(e) => setAt(e.target.value)}
            />
          </label>
          <button
            className="btn btn-ghost"
            disabled={!at || !link || busy}
            onClick={async () => {
              setBusy(true)
              setIssue('')
              try {
                await request(path, 'PUT', {
                  url: link,
                  at: new Date(at).toISOString(),
                })
                await reload()
              } catch (e) {
                setIssue(String(e))
              } finally {
                setBusy(false)
              }
            }}
          >
            Save publication time
          </button>
          {issue && <small role="alert">{issue}</small>}
        </div>
      </details>
    </div>
  )
}
