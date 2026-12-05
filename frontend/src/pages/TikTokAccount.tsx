import { useEffect, useState } from 'react'
import { request } from '../studio'

export function TikTokAccount({ pid }: { pid: string }) {
  const base = '/api/studio/profiles/' + pid + '/direct/tiktok'
  const [configured, setConfigured] = useState(false),
    [key, setKey] = useState(''),
    [secret, setSecret] = useState('')
  const [url, setUrl] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  useEffect(() => {
    let active = true
    request<{ configured: boolean }>(base + '/config')
      .then((data) => {
        if (active) setConfigured(data.configured)
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
    return () => {
      active = false
    }
  }, [base])
  async function save() {
    setBusy(true)
    setError('')
    try {
      await request(base + '/config', 'PUT', { key, secret })
      setSecret('')
      setKey('')
      setConfigured(true)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  async function connect() {
    setBusy(true)
    setError('')
    setUrl('')
    try {
      const login = await request<{ url: string }>(base + '/connect', 'POST')
      setUrl(login.url)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <details>
      <summary>TikTok inbox</summary>
      <div className="direct-fields">
        <p>
          Send an edited video to your TikTok inbox. Open its notification in
          TikTok, paste the caption from Delivery history, and publish.
        </p>
        <details open={!configured || undefined}>
          <summary>TikTok developer app</summary>
          <div className="direct-fields">
            <p>
              Enable desktop Login Kit and the Content Posting API, request
              user.info.basic and video.upload, and register{' '}
              <code>http://127.0.0.1:8000/connect/tiktok</code>. The app owner
              enters their approved credentials once on this computer.
            </p>
            <a
              href="https://developers.tiktok.com/apps/"
              target="_blank"
              rel="noreferrer"
            >
              Open TikTok for Developers
            </a>
            <label>
              Client key
              <input
                autoComplete="off"
                value={key}
                onChange={(e) => setKey(e.target.value)}
              />
            </label>
            <label>
              Client secret
              <input
                type="password"
                autoComplete="off"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
              />
            </label>
            <button
              className="btn btn-ghost"
              disabled={busy || !key.trim() || !secret.trim()}
              onClick={() => void save()}
            >
              Save on this computer
            </button>
          </div>
        </details>
        <div className="direct-actions">
          <button
            className="btn btn-ghost"
            disabled={busy || !configured}
            onClick={() => void connect()}
          >
            Connect TikTok
          </button>
          {url && (
            <a
              className="btn btn-primary"
              href={url}
              target="_blank"
              rel="noreferrer"
            >
              Continue to TikTok
            </a>
          )}
        </div>
        {error && <p role="alert">{error}</p>}
      </div>
    </details>
  )
}
