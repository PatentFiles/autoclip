import { useEffect, useState } from 'react'
import { request } from '../studio'

interface Config { configured: boolean; redirect: string }

export function XAccount({pid}: {pid: string}) {
  const base = '/api/studio/profiles/' + encodeURIComponent(pid) + '/direct/x'
  const [config, setConfig] = useState<Config | null>(null)
  const [id, setId] = useState('')
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [issue, setIssue] = useState('')
  useEffect(() => {
    let current = true
    request<Config>(base + '/config').then(c => { if (current) setConfig(c) })
      .catch(error => { if (current) setIssue(error.message) })
    return () => { current = false }
  }, [base])
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setIssue('')
    try { await action() } catch (error) { setIssue((error as Error).message) }
    finally { setBusy(false) }
  }
  const returned = new URLSearchParams(location.search).get('x')
  return <details id="x" open={location.hash === '#x' || undefined}><summary>X</summary>
    <div className="direct-fields">
      <p>Connect an X account to publish videos through its developer app. X charges usage to that app.</p>
      {config && (!config.configured || editing) && <>
        <p>Create a Native App in the X Developer Console, enable OAuth 2.0 and read/write access, and register <code>{config.redirect}</code> as the callback URL.</p>
        <a href="https://console.x.com/" target="_blank" rel="noreferrer">Open X Developer Console</a>
        <label>Public client ID<input value={id} onChange={e => setId(e.target.value)} autoComplete="off" /></label>
        <button className="btn btn-ghost" disabled={busy || !id.trim()} onClick={() => void run(async () => {
          setConfig(await request<Config>(base + '/config', 'PUT', {client_id:id.trim()}))
          setId(''); setEditing(false)
        })}>Save client ID</button>
      </>}
      {config?.configured && <div className="direct-actions">
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void run(async () => {
          const result = await request<{url:string}>(base + '/connect', 'POST')
          window.location.assign(result.url)
        })}>Connect X account</button>
        <button className="btn btn-ghost" onClick={() => setEditing(!editing)}>{editing ? 'Close setup' : 'Change developer app'}</button>
      </div>}
      {returned === 'connected' && <p role="status">X account connected.</p>}
      {returned === 'cancelled' && <p role="status">X sign-in cancelled.</p>}
      {issue && <p role="alert">{issue}</p>}
    </div>
  </details>
}
