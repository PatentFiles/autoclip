import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { cloudDatabase, useCloudSession } from './CloudData'
import { call, configured } from './client'

type Provider = 'drive' | 'dropbox' | 'youtube'
type Connection = { id: string; provider: string; account_label: string; connection_status: string; created_at: string }
type Status = { providers: Record<string, { configured: boolean; reason?: string }> }
type RemoteFile = { id: string; name: string; mime_type: string; modified_at?: string; is_folder?: boolean }
const storage: Array<{ id: Provider; label: string; description: string }> = [
  { id: 'drive', label: 'Google Drive', description: 'Browse footage stored in Drive and import it into your projects.' },
  { id: 'dropbox', label: 'Dropbox', description: 'Access cloud media and source files from your Dropbox account.' },
]
const socials: Array<{ id: string; label: string; description: string; supported: boolean }> = [
  { id: 'youtube', label: 'YouTube', description: 'Connect a channel for monitoring and authorized video uploads.', supported: true },
  { id: 'instagram', label: 'Instagram', description: 'Reels and professional accounts', supported: false },
  { id: 'tiktok', label: 'TikTok', description: 'Short-form video publishing', supported: false },
  { id: 'facebook', label: 'Facebook', description: 'Pages and video publishing', supported: false },
  { id: 'threads', label: 'Threads', description: 'Social publishing', supported: false },
  { id: 'x', label: 'X', description: 'Video and posts', supported: false },
  { id: 'linkedin', label: 'LinkedIn', description: 'Personal and company pages', supported: false },
  { id: 'pinterest', label: 'Pinterest', description: 'Video pins', supported: false },
  { id: 'snapchat', label: 'Snapchat', description: 'Public profile publishing', supported: false },
]
export function CloudIntegrationsPage({ initialTab = 'storage' }: { initialTab?: 'storage' | 'social' }) {
  const session = useCloudSession()
  const db = cloudDatabase()
  const [params, setParams] = useSearchParams()
  const selected = params.get('tab') === 'social' ? 'social' : params.get('tab') === 'storage' ? 'storage' : initialTab
  const [connections, setConnections] = useState<Connection[]>([])
  const [readiness, setReadiness] = useState<Status>({ providers: {} })
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [files, setFiles] = useState<RemoteFile[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [browsing, setBrowsing] = useState<Provider | null>(null)
  const refresh = useCallback(async () => {
    const records = await db.from('autoclip_connections')
      .select('id,provider,account_label,connection_status,created_at')
      .eq('user_id', session.user.id).order('created_at', { ascending: false })
    if (records.error) throw records.error
    setConnections((records.data || []) as Connection[])
    if (configured) {
      try { setReadiness(await call<Status>(session, '/v1/integrations/status')) }
      catch { setReadiness({ providers: {} }) }
    }
  }, [db, session])
  useEffect(() => { void refresh().catch(e => setError(String(e))) }, [refresh])
  useEffect(() => {
    const state = params.get('connected')
    if (state) {
      setNotice(state === 'error' ? 'The provider declined connection. Please try again.' : 'Provider authorization completed. Refreshing connections…')
      void refresh().catch(e => setError(String(e)))
    }
  }, [params, refresh])
  function choose(tab: 'social' | 'storage') {
    const next = new URLSearchParams()
    next.set('tab', tab)
    setParams(next)
    setBrowsing(null)
  }
  async function connect(provider: Provider) {
    if (!configured) return
    setBusy(provider); setError(''); setNotice('')
    try {
      const response = await call<{ url: string }>(session, '/v1/integrations/' + provider + '/authorize', 'POST', {})
      const url = new URL(response.url)
      const expectedHost = provider === 'dropbox' ? 'www.dropbox.com' : 'accounts.google.com'
      if (url.protocol !== 'https:' || url.hostname !== expectedHost || url.port || url.username || url.password)
        throw Error('Unexpected authorization destination.')
      window.location.assign(response.url)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); setBusy('') }
  }
  async function disconnect(provider: Provider) {
    if (!configured || !window.confirm('Disconnect ' + provider + '? Scheduled uploads to this account will no longer be possible.')) return
    setBusy(provider); setError('')
    try {
      await call(session, '/v1/integrations/' + provider, 'DELETE')
      setBrowsing(null); setFiles([])
      await refresh()
      setNotice('Account disconnected.')
    } catch (e) { setError(String(e)) } finally { setBusy('') }
  }
  async function browse(provider: Provider, next?: string) {
    if (!configured) return
    setBusy(provider); setError('')
    try {
      const page = await call<{ files: RemoteFile[]; next_cursor?: string | null }>(session,
        '/v1/integrations/' + provider + '/files' + (next ? '?cursor=' + encodeURIComponent(next) : ''))
      setFiles(previous => next ? [...previous, ...page.files] : page.files)
      setCursor(page.next_cursor || null)
      setBrowsing(provider)
    } catch (e) { setError(String(e)) } finally { setBusy('') }
  }
  async function importFile(file: RemoteFile) {
    if (!browsing || file.is_folder) return
    setBusy(file.id); setError(''); setNotice('')
    try {
      const { data: project, error: projectError } = await db.from('autoclip_projects')
        .insert({ user_id: session.user.id, title: file.name.slice(0, 250), kind: 'clips', status: 'draft' })
        .select('id').single()
      if (projectError) throw projectError
      const { error: sourceError } = await db.from('autoclip_sources').insert({
        user_id: session.user.id, project_id: project.id, source_type: browsing, title: file.name.slice(0, 200),
        metadata: { provider: browsing, file_id: file.id, mime_type: file.mime_type },
      })
      if (sourceError) throw sourceError
      setNotice('Project draft created with ' + file.name + '. Media transfer and rendering require the hosted worker.')
    } catch (e) { setError(String(e)) } finally { setBusy('') }
  }
  const entries = selected === 'storage' ? storage : socials
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Integrations</h1><p>Connect cloud storage and social channels securely to your AutoClip account.</p></div></header>
    <div className="ac-tabbar" role="tablist" aria-label="Integration categories">
      <button role="tab" aria-selected={selected === 'storage'} className={selected === 'storage' ? 'is-selected' : ''} onClick={() => choose('storage')}>Cloud storage</button>
      <button role="tab" aria-selected={selected === 'social'} className={selected === 'social' ? 'is-selected' : ''} onClick={() => choose('social')}>Social accounts</button>
    </div>
    <div className="ac-integration-grid">
      {entries.map(info => {
        const provider = info.id
        const connection = connections.find(c => c.provider === provider && c.connection_status === 'connected')
        const ready = !!readiness.providers[provider]?.configured
        const supported = !('supported' in info) || info.supported
        return <section key={provider} className="ac-integration-card">
          <div className="ac-integration-title"><h2>{info.label}</h2><span className={'ac-state-tag' + (connection ? ' is-connected' : '')}>{connection ? 'Connected' : supported && ready ? 'Ready to connect' : 'Setup required'}</span></div>
          <p>{info.description}</p>
          {connection && <p className="ac-connected-account">{connection.account_label || info.label}</p>}
          <div className="wc-buttons">
            {connection && supported && provider !== 'youtube' && <button type="button" className="btn btn-ghost" onClick={() => { void browse(provider as Provider) }} disabled={!!busy}>Browse files</button>}
            {connection && <button type="button" className="btn btn-ghost" onClick={() => { void disconnect(provider as Provider) }} disabled={!!busy}>Disconnect</button>}
            {!connection && <button type="button" className="btn btn-primary"
              disabled={!configured || !ready || !supported || !!busy}
              onClick={() => { void connect(provider as Provider) }}>
              {busy === provider ? 'Connecting…' : ready && supported ? 'Connect ' + info.label : 'Not available yet'}
            </button>}
          </div>
          {!ready && <small className="ac-muted">{!supported ? 'Publishing requires the platform API and app approval. No account is connected until real OAuth is enabled.' : 'Requires hosted API and OAuth client credentials.'}</small>}
        </section>
      })}
    </div>
    {browsing && <section className="ac-panel ac-form">
      <header className="ac-page-heading"><h2>{browsing === 'drive' ? 'Google Drive' : 'Dropbox'} files</h2><button className="btn btn-ghost" onClick={() => setBrowsing(null)}>Close browser</button></header>
      {files.length ? <div className="ac-remote-files">{files.map(file => <div key={file.id} className="ac-project-row">
        <div className="ac-project-row-title"><strong>{file.name}</strong><small>{file.is_folder ? 'Folder' : file.mime_type || 'File'}</small></div>
        <button className="btn btn-ghost" disabled={!!busy || !!file.is_folder} onClick={() => { void importFile(file) }}>Use in project</button>
      </div>)}</div> : <p className="ac-muted">No compatible files were returned.</p>}
      {cursor && <button className="btn btn-ghost" disabled={!!busy} onClick={() => { void browse(browsing, cursor) }}>Load more files</button>}
    </section>}
    {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
    <p className="ac-muted">Connected accounts are authorized through the provider's consent screen. Access and refresh tokens stay encrypted on the hosted server, not in the browser or artist profile settings. <Link to="/monitoring">Manage channel monitoring</Link>.</p>
  </div>
}
