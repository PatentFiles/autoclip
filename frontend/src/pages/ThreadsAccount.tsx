import { useEffect, useState } from 'react'
import { request } from '../studio'

export function ThreadsAccount({ pid }: { pid: string }) {
  const [token, setToken] = useState(''),
    [dropbox, setDropbox] = useState(''),
    [accounts, setAccounts] = useState<{ id: string; label: string }[]>([])
  const [busy, setBusy] = useState(false),
    [note, setNote] = useState(''),
    [error, setError] = useState('')
  const path = '/api/studio/profiles/' + pid + '/direct'
  useEffect(() => {
    let active = true
    const load = () =>
      request<{ id: string; label: string; platform: string }[]>(
        path + '/accounts',
      )
        .then((all) => {
          if (active) setAccounts(all.filter((a) => a.platform === 'dropbox'))
        })
        .catch((e) => {
          if (active) setError(e.message)
        })
    void load()
    window.addEventListener('autoclip:direct-updated', load)
    return () => {
      active = false
      window.removeEventListener('autoclip:direct-updated', load)
    }
  }, [path])
  async function connect() {
    setBusy(true)
    setNote('')
    setError('')
    try {
      const user = await request<{ label: string }>(path + '/threads', 'POST', {
        token,
        dropbox_id: dropbox,
      })
      setToken('')
      setNote('Connected ' + user.label + '.')
      window.dispatchEvent(new Event('autoclip:direct-updated'))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <details>
      <summary>Threads</summary>
      <p>
        Use a long-lived Threads user token with threads_basic and
        threads_content_publish. Connect Dropbox first. For each approved
        delivery, AutoClip uploads a temporary copy there, gives Meta a download
        link and removes the copy after processing.
      </p>
      <label>
        Dropbox account for temporary videos
        <select value={dropbox} onChange={(e) => setDropbox(e.target.value)}>
          <option value="">Choose an account</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Threads user token
        <input
          type="password"
          autoComplete="off"
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
      </label>
      <div className="ac-toolbar">
        <button
          className="btn btn-ghost"
          disabled={busy || !token.trim() || !dropbox}
          onClick={() => void connect()}
        >
          Connect Threads
        </button>
        <a
          href="https://developers.facebook.com/docs/threads/get-started"
          target="_blank"
          rel="noreferrer"
        >
          Threads setup guide
        </a>
      </div>
      {error && (
        <p role="alert" className="ac-inline-error">
          {error}
        </p>
      )}
      {note && <p role="status">{note}</p>}
    </details>
  )
}
