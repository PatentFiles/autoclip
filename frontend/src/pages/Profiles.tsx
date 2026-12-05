import { useEffect, useState } from 'react'
import { DirectAccounts } from './DirectAccounts'
import { Link, useLocation } from 'react-router-dom'
import {
  artistPlatforms,
  names,
  request,
  useStudio,
  type Profile,
} from '../studio'
import { useWorkspace } from '../workspace'
import connectionGuide from '../../../docs/social-connections.md?raw'

const cloudApi = 'https://api.postiz.com/public/v1'
const guideDownload = 'data:text/markdown;charset=utf-8,' + encodeURIComponent(connectionGuide)

type Channel = {
  id: string
  platform: string
  name: string
  handle: string
  disabled?: boolean
}
type SavedWorkspace = { profile_id: string; name: string; api_url: string }
type Bridge = {
  configured: boolean
  api_url: string
  workspace_url: string
  channels: Channel[]
}
type GoogleAccount = { id: string; service: 'drive' | 'youtube'; label: string }

export function Profiles() {
  const { profile, error } = useStudio()
  const { setProjectTitle } = useWorkspace()
  useEffect(() => setProjectTitle('Profiles & connections'), [setProjectTitle])
  return profile ? (
    <ProfileSettings key={profile.id} profile={profile} />
  ) : (
    <p>{error || 'Loading profiles…'}</p>
  )
}
function ProfileSettings({ profile }: { profile: Profile }) {
  const { refresh, activate } = useStudio()
  const location = useLocation()
  useEffect(() => {
    if (['#drive', '#dropbox'].includes(location.hash))
      document.getElementById(location.hash.slice(1))?.scrollIntoView()
  }, [location.hash, profile.id])
  const [name, setName] = useState(profile.name),
    [handles, setHandles] = useState(profile.handles),
    [hashtags, setHashtags] = useState(profile.hashtags)
  const [newName, setNewName] = useState('')
  const [configured, setConfigured] = useState(false),
    [accounts, setAccounts] = useState<GoogleAccount[]>([])
  const [authUrlSocial, setAuthUrlSocial] = useState('')
  const [attempt, setAttempt] = useState(''),
    [authUrl, setAuthUrl] = useState(''),
    [secret, setSecret] = useState(''),
    [client, setClient] = useState('')
  const [bridge, setBridge] = useState<Bridge | null>(null),
    [base, setBase] = useState('http://localhost:4007/api/public/v1'),
    [key, setKey] = useState('')
  const [workspaces, setWorkspaces] = useState<SavedWorkspace[]>([]),
    [reuse, setReuse] = useState('')
  const [channels, setChannels] = useState<Channel[] | null>(null),
    [selected, setSelected] = useState<string[]>([]),
    [platform, setPlatform] = useState('instagram')
  const [notice, setNotice] = useState(''),
    [issue, setIssue] = useState(''),
    [busy, setBusy] = useState(false)
  const g = '/api/google/profiles/' + profile.id,
    s = '/api/social/profiles/' + profile.id
  const updateBridge = (value: Bridge) => {
    setBridge(value)
    if (value.api_url) setBase(value.api_url)
    setSelected(value.channels.map((c) => c.id))
  }
  useEffect(() => {
    let active = true
    Promise.all([
      request<{ configured: boolean }>('/api/google/config'),
      request<GoogleAccount[]>(g + '/connections'),
      request<Bridge>(s + '/postiz'),
      request<SavedWorkspace[]>(s + '/workspaces'),
    ])
      .then(([c, a, b, w]) => {
        if (active) {
          setConfigured(c.configured)
          setAccounts(a)
          updateBridge(b)
          setWorkspaces(w)
        }
      })
      .catch((e) => {
        if (active) setIssue(e.message)
      })
    return () => {
      active = false
    }
  }, [g, s])
  useEffect(() => {
    if (!attempt) return
    let active = true
    const tick = async () => {
      try {
        const result = await request<{ status: string; detail?: string }>(
          g + '/attempts/' + attempt,
        )
        if (!active || result.status === 'pending') return
        if (result.status !== 'connected')
          throw Error(result.detail || 'Sign-in did not finish')
        const latest = await request<GoogleAccount[]>(g + '/connections')
        if (active) {
          setAccounts(latest)
          setNotice('Google account connected.')
          setAttempt('')
          setAuthUrl('')
        }
      } catch (e) {
        if (active) {
          setIssue(e instanceof Error ? e.message : String(e))
          setAttempt('')
          setAuthUrl('')
        }
      }
    }
    const timer = setInterval(() => void tick(), 1500)
    return () => {
      active = false
      clearInterval(timer)
    }
  }, [attempt, g])
  async function run(fn: () => Promise<void>) {
    setIssue('')
    setNotice('')
    setBusy(true)
    try {
      await fn()
    } catch (e) {
      setIssue(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  async function googleSign(service: string) {
    const r = await request<{ url: string; attempt_id: string }>(
      g + '/connect/' + service,
      'POST',
    )
    setAttempt(r.attempt_id)
    setAuthUrl(r.url)
    window.open(r.url, '_blank', 'noopener,noreferrer')
  }
  async function saveGoogle(clientId: string, clientSecret: string) {
    await request('/api/google/config', 'PUT', {
      client_id: clientId,
      client_secret: clientSecret,
    })
    setConfigured(true)
    setSecret('')
    setClient('')
    setNotice('Google Desktop client saved on this computer.')
  }
  return (
    <div className="studio-page">
      <header>
        <h1>Profiles & connections</h1>
        <p>
          Editing as <strong>{profile.name}</strong>. Switch artists in the top
          bar.
        </p>
        <a href={guideDownload} download="AutoClip-Account-Setup.md">
          Download account setup guide
        </a>
      </header>
      {issue && (
        <p role="alert" className="ac-inline-error">
          {issue}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      <section className="ac-panel ac-form">
        <h2>Artist identity</h2>
        <label>
          Profile name
          <input
            value={name}
            maxLength={100}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label>
          Brand hashtags
          <input
            value={hashtags}
            onChange={(e) => setHashtags(e.target.value)}
            placeholder="#ArtistName #ReleaseName"
          />
        </label>
        <div className="studio-handles">
          {artistPlatforms.map((k) => (
            <label key={k}>
              {names[k]} handle
              <input
                placeholder={k === 'reddit' ? 'u/artist' : '@artist'}
                value={handles[k] || ''}
                onChange={(e) =>
                  setHandles({ ...handles, [k]: e.target.value })
                }
              />
            </label>
          ))}
        </div>
        <div>
          <button
            className="btn btn-primary"
            disabled={busy || !name.trim()}
            onClick={() =>
              void run(async () => {
                await request('/api/studio/profiles/' + profile.id, 'PUT', {
                  name,
                  handles,
                  hashtags,
                })
                await refresh()
                setNotice('Artist details saved.')
              })
            }
          >
            Save artist details
          </button>
        </div>
        <details>
          <summary>Add another profile</summary>
          <div className="ac-form-row">
            <label>
              Artist or brand name
              <input
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
              />
            </label>
            <button
              className="btn btn-ghost"
              disabled={busy || !newName.trim()}
              onClick={() =>
                void run(async () => {
                  const p = await request<Profile>(
                    '/api/studio/profiles',
                    'POST',
                    { name: newName },
                  )
                  await activate(p.id)
                })
              }
            >
              Create and switch
            </button>
          </div>
        </details>
      </section>
      <section
        id="drive"
        style={{ scrollMarginTop: 64 }}
        className="ac-panel ac-form"
      >
        <h2>Google Drive & YouTube</h2>
        <p>
          Choose a Google account for this artist. Drive can archive finished
          clips and import videos you select.
        </p>
        <details open={!configured || undefined}>
          <summary>
            {configured
              ? 'Google Desktop client settings'
              : 'Set up Google sign-in'}
          </summary>
          <p>
            Enable Google Drive API, Google Picker API, and YouTube Data API v3 in{' '}
            <a href="https://console.cloud.google.com/apis/library" target="_blank" rel="noreferrer">
              Google Cloud
            </a>. Then create a Desktop OAuth client and import its JSON here.
          </p>
          <label>
            Import Desktop client JSON
            <input
              type="file"
              accept=".json,application/json"
              disabled={busy}
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f)
                  void run(async () => {
                    const cfg = JSON.parse(await f.text()).installed
                    if (!cfg?.client_id || !cfg?.client_secret)
                      throw Error('Choose a Google Desktop client JSON')
                    await saveGoogle(cfg.client_id, cfg.client_secret)
                  })
              }}
            />
          </label>
          <details>
            <summary>Enter credentials manually</summary>
            <label>
              Desktop client ID
              <input
                autoComplete="off"
                value={client}
                onChange={(e) => setClient(e.target.value)}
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
              disabled={busy || !client || !secret}
              onClick={() => void run(() => saveGoogle(client, secret))}
            >
              Save Google client
            </button>
          </details>
        </details>
        <div className="ac-toolbar">
          {['drive', 'youtube'].map((k) => (
            <button
              key={k}
              className="btn btn-ghost"
              disabled={!configured || busy || !!attempt}
              onClick={() => void run(() => googleSign(k))}
            >
              Connect {names[k]}
            </button>
          ))}
        </div>
        {authUrl && (
          <a href={authUrl} target="_blank" rel="noreferrer">
            Continue Google sign-in in your browser
          </a>
        )}
        {accounts.map((a) => (
          <div key={a.id} className="studio-item">
            <span>
              <b>{names[a.service]}</b> · {a.label}
            </span>
            {a.service === 'drive' && (
              <Link className="btn btn-ghost" to={'/drive?account=' + encodeURIComponent(a.id)}>
                Open video library
              </Link>
            )}
            <button
              className="btn btn-quiet"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await request(g + '/connections/' + a.id, 'DELETE')
                  setAccounts(accounts.filter((x) => x.id !== a.id))
                })
              }
            >
              Disconnect
            </button>
          </div>
        ))}
      </section>
      <DirectAccounts key={profile.id} profile={profile} />
      <section className="ac-panel ac-form">
        <h2>Optional Postiz workspace</h2>
        <p>
          Connect an existing Postiz workspace or run one on your own server.
          Select the workspace channels you want to use for {profile.name}.
        </p>
        <details>
          <summary>Publishing service setup</summary>
          <p>For your own publishing service, download this Docker starter. It includes Mac and Windows launch commands and a setup guide for your developer apps.</p>
          <a className="btn btn-ghost" download href={'/api/studio/profiles/' + profile.id + '/direct/postiz-kit'}>Download self-hosted setup</a>
          <p>
            <a
              href="https://docs.postiz.com/self-host/installation/docker-compose"
              target="_blank"
              rel="noreferrer"
            >
              Self-host Postiz
            </a>{' '}
            or open{' '}
            <a href="https://platform.postiz.com" target="_blank" rel="noreferrer">Postiz Cloud</a>.
            Connect your accounts in its calendar, then copy the workspace key
            from the Access section of Settings under Developers.
          </p>
          {!bridge?.configured && workspaces.length > 0 && (
            <div className="ac-form-row">
              <label>
                Use a saved workspace
                <select
                  value={reuse}
                  onChange={(e) => setReuse(e.target.value)}
                >
                  <option value="">Choose an artist’s workspace</option>
                  {workspaces.map((w) => (
                    <option key={w.profile_id} value={w.profile_id}>
                      {w.name} · {w.api_url}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="btn btn-ghost"
                disabled={busy || !reuse}
                onClick={() =>
                  void run(async () => {
                    updateBridge(
                      await request<Bridge>(
                        s + '/reuse/' + encodeURIComponent(reuse),
                        'POST',
                      ),
                    )
                    setChannels(null)
                    setNotice(
                      'Workspace connected. Load channels and select the accounts for this artist.',
                    )
                  })
                }
              >
                Use workspace
              </button>
            </div>
          )}
          <button
            className="btn btn-ghost"
            type="button"
            disabled={busy || base === cloudApi}
            onClick={() => { setBase(cloudApi); setKey('') }}
          >
            Use Postiz Cloud address
          </button>
          <label>
            Postiz API address
            <input value={base} onChange={(e) => setBase(e.target.value)} />
          </label>
          <label>
            Workspace API key
            <input
              type="password"
              autoComplete="off"
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <button
            className="btn btn-ghost"
            disabled={busy || !key.trim()}
            onClick={() =>
              void run(async () => {
                const b = await request<Bridge>(s + '/postiz', 'PUT', {
                  api_url: base,
                  api_key: key,
                })
                updateBridge(b)
                setKey('')
                setChannels(null)
                setNotice('Publishing service connected.')
              })
            }
          >
            Connect publishing service
          </button>
        </details>
        {bridge?.configured && (
          <>
            <div className="ac-form-row">
              <label>
                Platform
                <select
                  value={platform}
                  onChange={(e) => setPlatform(e.target.value)}
                >
                  {[
                    'instagram',
                    'instagram-standalone',
                    'facebook',
                    'tiktok',
                    'x',
                    'reddit',
                    'threads',
                    'bluesky',
                  ].map((k) => (
                    <option key={k} value={k}>
                      {k === 'instagram-standalone'
                        ? 'Instagram (standalone sign-in)'
                        : names[k]}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="btn btn-ghost"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const r = await request<{ url: string }>(
                      s + '/connect/' + platform,
                      'POST',
                    )
                    setAuthUrlSocial(r.url)
                    window.open(r.url, '_blank', 'noopener,noreferrer')
                  })
                }
              >
                Authorize platform
              </button>
            </div>
            {authUrlSocial && (
              <a href={authUrlSocial} target="_blank" rel="noreferrer">
                Continue account authorization
              </a>
            )}
            <button
              className="btn btn-ghost"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  const r = await request<{ channels: Channel[] }>(
                    s + '/channels',
                  )
                  setChannels(r.channels)
                  setSelected((old) =>
                    old.filter((id) =>
                      r.channels.some((c) => c.id === id && !c.disabled),
                    ),
                  )
                })
              }
            >
              Load channels from Postiz
            </button>
            {channels && (
              <>
                <div className="studio-choices">
                  {channels.map((c) => (
                    <label key={c.id}>
                      <input
                        type="checkbox"
                        disabled={c.disabled}
                        checked={selected.includes(c.id)}
                        onChange={(e) =>
                          setSelected(
                            e.target.checked
                              ? [...selected, c.id]
                              : selected.filter((i) => i !== c.id),
                          )
                        }
                      />
                      {names[c.platform]} · {c.name}
                    </label>
                  ))}
                </div>
                <button
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      updateBridge(
                        await request<Bridge>(s + '/channels', 'PUT', {
                          channel_ids: selected,
                        }),
                      )
                      setChannels(null)
                      setNotice('Channels saved for this artist.')
                    })
                  }
                >
                  Save channels to profile
                </button>
              </>
            )}
            {bridge.channels.map((c) => (
              <p key={c.id}>
                {names[c.platform]} · {c.name}
              </p>
            ))}
            <button
              className="btn btn-quiet"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await request(s + '/postiz', 'DELETE')
                  updateBridge(await request<Bridge>(s + '/postiz'))
                  setChannels(null)
                  setAuthUrlSocial('')
                })
              }
            >
              Disconnect publishing service from this profile
            </button>
          </>
        )}
      </section>
    </div>
  )
}

