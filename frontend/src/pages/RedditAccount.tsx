import { useEffect, useState } from 'react'
import { request } from '../studio'

type Config = { configured: boolean; developer: string; callback: string }

export function RedditAccount({ pid }: { pid: string }) {
  const base =
    '/api/studio/profiles/' + encodeURIComponent(pid) + '/direct/reddit'
  const [settings, setSettings] = useState<Config>()
  const [client, setClient] = useState('')
  const [developer, setDeveloper] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  useEffect(() => {
    let mounted = true
    request<Config>(base + '/config')
      .then((c) => {
        if (mounted) {
          setSettings(c)
          setDeveloper(c.developer)
        }
      })
      .catch((e) => {
        if (mounted) setError(e.message)
      })
    return () => {
      mounted = false
    }
  }, [base])
  async function save() {
    setBusy(true)
    setError('')
    setNote('')
    try {
      setSettings(
        await request<Config>(base + '/config', 'PUT', {
          client_id: client.trim(),
          developer: developer.trim().replace(/^u\//, ''),
        }),
      )
      setNote('Reddit app saved for this computer.')
      setClient('')
      window.dispatchEvent(new Event('autoclip:direct-updated'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function connect() {
    setBusy(true)
    setError('')
    try {
      const data = await request<{ url: string }>(base + '/connect', 'POST')
      window.location.assign(data.url)
    } catch (e) {
      setError((e as Error).message)
      setBusy(false)
    }
  }
  return (
    <details>
      <summary>Reddit</summary>
      <p>
        Connect an account through your approved Reddit installed app. Register{' '}
        {settings?.callback || 'http://localhost:8000/connect/reddit'} as its
        redirect URI.
      </p>
      <details>
        <summary>
          {settings?.configured ? 'Change Reddit app' : 'Configure Reddit app'}
        </summary>
        <label>
          Public client ID
          <input value={client} onChange={(e) => setClient(e.target.value)} />
        </label>
        <label>
          Developer’s Reddit username
          <input
            value={developer}
            onChange={(e) => setDeveloper(e.target.value)}
            placeholder="u/username"
          />
        </label>
        <div className="ac-toolbar">
          <button
            className="btn btn-ghost"
            disabled={busy || !client.trim() || !developer.trim()}
            onClick={() => void save()}
          >
            Save app
          </button>
          <a
            href="https://support.reddithelp.com/hc/en-us/articles/14945211791892-Developer-Platform-Accessing-Reddit-Data"
            target="_blank"
            rel="noreferrer"
          >
            Request Reddit API access
          </a>
        </div>
      </details>
      <button
        className="btn btn-ghost"
        disabled={busy || !settings?.configured}
        onClick={() => void connect()}
      >
        Connect Reddit
      </button>
      {error && (
        <p role="alert" className="ac-inline-error">
          {error}
        </p>
      )}
      {note && <p role="status">{note}</p>}
    </details>
  )
}
