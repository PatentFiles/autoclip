import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { Icon } from '../components/Icon'
import { names, request, useStudio, type Profile } from '../studio'
import { useWorkspace } from '../workspace'
import { RedditAccount } from './RedditAccount'
import { TikTokAccount } from './TikTokAccount'
import { XAccount } from './XAccount'
import { ThreadsAccount } from './ThreadsAccount'
import './direct-accounts.css'

type Account = { id: string; platform: string; label: string }
type Config = { dropbox: boolean; callback: string }
type Entry = { id: string; name: string; size: number; folder: boolean }
type Listing = { entries: Entry[]; next: string | null }
const endpoint = (pid: string) =>
  '/api/studio/profiles/' + encodeURIComponent(pid) + '/direct'

export function DirectAccounts({ profile }: { profile: Profile }) {
  const base = endpoint(profile.id)
  const [accounts, setAccounts] = useState<Account[]>([])
  const [config, setConfig] = useState<Config | null>(null)
  const [handle, setHandle] = useState(''),
    [password, setPassword] = useState('')
  const [platform, setPlatform] = useState('facebook'),
    [token, setToken] = useState('')
  const [key, setKey] = useState(''),
    [auth, setAuth] = useState('')
  const [issue, setIssue] = useState(''),
    [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    let active = true
    const reload = () =>
      Promise.all([
        request<Account[]>(base + '/accounts'),
        request<Config>(base + '/config'),
      ])
        .then(([a, c]) => {
          if (active) {
            setAccounts(a)
            setConfig(c)
          }
        })
        .catch((e) => {
          if (active) setIssue(e.message)
        })
    void reload()
    window.addEventListener('focus', reload)
    window.addEventListener('autoclip:direct-updated', reload)
    return () => {
      active = false
      window.removeEventListener('focus', reload)
      window.removeEventListener('autoclip:direct-updated', reload)
    }
  }, [base])
  const run = async (action: () => Promise<void>) => {
    setBusy(true)
    setIssue('')
    setNotice('')
    try {
      await action()
      setAccounts(await request<Account[]>(base + '/accounts'))
    } catch (e) {
      setIssue((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section id="dropbox" className="ac-panel ac-form direct-accounts">
      <header>
        <h2>Direct connections</h2>
        <p>
          Publish or archive clips from {profile.name} using an account on this
          computer.
        </p>
      </header>
      {accounts.length > 0 && (
        <div className="direct-list">
          {accounts.map((a) => (
            <div key={a.id} className="direct-account-row">
              <span>
                <Icon name="check" size={15} aria-hidden />{' '}
                <strong>{names[a.platform] || a.platform}</strong> {a.label}
              </span>
              <button
                className="btn btn-ghost"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await request(base + '/accounts/' + a.id, 'DELETE')
                    setNotice('Disconnected ' + a.label)
                  })
                }
              >
                Disconnect
              </button>
            </div>
          ))}
        </div>
      )}
      <details open={window.location.hash === '#dropbox' || undefined}>
        <summary>Dropbox</summary>
        <div className="direct-fields">
          <p>
            Browse videos and save finished clips to Dropbox. Choose the
            connected account as an archive destination in Upload queue.
          </p>
          {!config?.dropbox && (
            <>
              <p>
                Create a scoped Dropbox app, choose Full Dropbox to browse your
                existing folders, and enable account_info.read,
                files.metadata.read, files.content.read, and
                files.content.write. Add{' '}
                <code>
                  {config?.callback || 'http://localhost:8000/connect/dropbox'}
                </code>{' '}
                as a redirect URI. An App Folder app can browse only its own
                folder.
              </p>
              <a
                href="https://www.dropbox.com/developers/apps"
                target="_blank"
                rel="noreferrer"
              >
                Open Dropbox App Console
              </a>
              <label>
                Public Dropbox app key
                <input
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  autoComplete="off"
                />
              </label>
              <button
                className="btn btn-ghost"
                disabled={busy || !key.trim()}
                onClick={() =>
                  void run(async () => {
                    setConfig(
                      await request<Config>(base + '/dropbox/key', 'PUT', {
                        key: key.trim(),
                      }),
                    )
                    setKey('')
                  })
                }
              >
                Save app key
              </button>
            </>
          )}
          <div className="direct-actions">
            <button
              className="btn btn-ghost"
              disabled={busy || !config?.dropbox}
              onClick={() =>
                void run(async () => {
                  const result = await request<{ url: string }>(
                    base + '/dropbox/connect',
                    'POST',
                  )
                  setAuth(result.url)
                })
              }
            >
              Connect Dropbox
            </button>
            {auth && (
              <a
                className="btn btn-primary"
                href={auth}
                target="_blank"
                rel="noreferrer"
              >
                Sign in to Dropbox
              </a>
            )}
            {accounts.some((a) => a.platform === 'dropbox') && (
              <Link className="btn btn-ghost" to="/dropbox">
                <Icon name="folder" size={15} /> Open Dropbox videos
              </Link>
            )}
          </div>
        </div>
      </details>
      <details>
        <summary>Bluesky</summary>
        <div className="direct-fields">
          <p>
            Connect a Bluesky-hosted account. Verify its email for video uploads
            and create a dedicated app password.
          </p>
          <a
            href="https://bsky.app/settings/app-passwords"
            target="_blank"
            rel="noreferrer"
          >
            Create a Bluesky app password
          </a>
          <label>
            Bluesky handle
            <input
              value={handle}
              placeholder="artist.bsky.social"
              onChange={(e) => setHandle(e.target.value)}
            />
          </label>
          <label>
            App password
            <input
              type="password"
              autoComplete="off"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <button
            className="btn btn-ghost"
            disabled={busy || !handle.trim() || !password}
            onClick={() =>
              void run(async () => {
                await request(base + '/bluesky', 'POST', { handle, password })
                setPassword('')
                setNotice('Bluesky connected')
              })
            }
          >
            Connect Bluesky
          </button>
        </div>
      </details>
      <details>
        <summary>Facebook Pages and Instagram Reels</summary>
        <div className="direct-fields">
          <p>
            Use a Page access token from your publishing app. Facebook needs
            pages_show_list, pages_read_engagement and pages_manage_posts. For a
            professional Instagram account linked to that Page, request
            instagram_basic and instagram_content_publish. Renew an expired or
            revoked token here.
          </p>
          <a
            href="https://developers.facebook.com/docs/pages-api/getting-started/"
            target="_blank"
            rel="noreferrer"
          >
            Meta Page access setup
          </a>
          <label>
            Destination
            <select
              value={platform}
              onChange={(e) => setPlatform(e.target.value)}
            >
              <option value="facebook">Facebook Page</option>
              <option value="instagram">Instagram professional account</option>
            </select>
          </label>
          <label>
            Page access token
            <input
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
          </label>
          <button
            className="btn btn-ghost"
            disabled={busy || !token.trim()}
            onClick={() =>
              void run(async () => {
                await request(base + '/meta', 'POST', { platform, token })
                setToken('')
                setNotice('Connected ' + names[platform])
              })
            }
          >
            Verify and connect
          </button>
        </div>
      </details>
      <ThreadsAccount pid={profile.id} />
      <XAccount pid={profile.id} />
      <TikTokAccount pid={profile.id} />
      <RedditAccount pid={profile.id} />
      {issue && <p role="alert">{issue}</p>}
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}

export function DropboxLibrary() {
  const { profile, error } = useStudio()
  const { setProjectTitle } = useWorkspace()
  useEffect(() => setProjectTitle('Dropbox'), [setProjectTitle])
  return profile ? (
    <DropboxBrowser key={profile.id} profile={profile} />
  ) : (
    <p>{error || 'Loading profile…'}</p>
  )
}

function DropboxBrowser({ profile }: { profile: Profile }) {
  const base = endpoint(profile.id),
    navigate = useNavigate(),
    location = useLocation()
  const current = useRef(true)
  useEffect(() => {
    current.current = true
    return () => {
      current.current = false
    }
  }, [])
  const [accounts, setAccounts] = useState<Account[] | null>(null),
    [account, setAccount] = useState('')
  const [trail, setTrail] = useState<{ id: string; name: string }[]>([])
  const [entries, setEntries] = useState<Entry[]>([]),
    [next, setNext] = useState<string | null>(null)
  const [loading, setLoading] = useState(false),
    [busy, setBusy] = useState(''),
    [issue, setIssue] = useState('')
  const [generation, refresh] = useState(0)
  const folder = trail.at(-1)?.id || ''
  useEffect(() => {
    let active = true
    request<Account[]>(base + '/accounts')
      .then((all) => {
        if (!active) return
        const dropbox = all.filter((a) => a.platform === 'dropbox')
        setAccounts(dropbox)
        setAccount(dropbox[0]?.id || '')
      })
      .catch((e) => {
        if (active) {
          setIssue(e.message)
          setAccounts([])
        }
      })
    return () => {
      active = false
    }
  }, [base])
  useEffect(() => {
    let active = true
    setEntries([])
    setNext(null)
    if (!account) return
    setIssue('')
    setLoading(true)
    request<Listing>(
      base +
        '/accounts/' +
        account +
        '/files?folder=' +
        encodeURIComponent(folder),
    )
      .then((data) => {
        if (active) {
          setEntries(data.entries)
          setNext(data.next)
        }
      })
      .catch((e) => {
        if (active) setIssue(e.message)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [base, account, folder, generation])
  async function open(entry: Entry) {
    if (entry.folder) {
      setTrail([...trail, { id: entry.id, name: entry.name }])
      return
    }
    setBusy(entry.id)
    setIssue('')
    try {
      const source = await request<{ id: string }>(
        base + '/accounts/' + account + '/import',
        'POST',
        { file_id: entry.id },
      )
      if (current.current)
        navigate('/new?driveSource=' + encodeURIComponent(source.id), {
          state: {
            ...location.state,
            driveProfileId: profile.id,
            storagePlatform: 'Dropbox',
          },
        })
    } catch (e) {
      setIssue((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  async function more() {
    setBusy('more')
    setIssue('')
    try {
      const data = await request<Listing>(
        base +
          '/accounts/' +
          account +
          '/files?cursor=' +
          encodeURIComponent(next || ''),
      )
      setEntries([...entries, ...data.entries])
      setNext(data.next)
    } catch (e) {
      setIssue((e as Error).message)
    } finally {
      setBusy('')
    }
  }
  return (
    <main className="ac-form direct-browser">
      <header>
        <h1>Dropbox</h1>
        <p>Choose a video for a new project in {profile.name}.</p>
      </header>
      <div className="direct-actions">
        <Link to="/new" state={location.state} className="btn btn-ghost">
          Back to New Project
        </Link>
        <Link to="/profiles#dropbox" className="btn btn-ghost">
          Manage connections
        </Link>
      </div>
      {issue && <p role="alert">{issue}</p>}
      {accounts === null ? (
        <p>Loading accounts…</p>
      ) : !accounts.length ? (
        <section className="ac-panel">
          <p>Connect a Dropbox account to browse your folders.</p>
        </section>
      ) : (
        <section className="ac-panel ac-form">
          <label>
            Dropbox account
            <select
              value={account}
              disabled={!!busy}
              onChange={(e) => {
                setTrail([])
                setAccount(e.target.value)
              }}
            >
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.label}
                </option>
              ))}
            </select>
          </label>
          <nav aria-label="Dropbox folder" className="direct-actions">
            <button
              className="btn btn-ghost"
              disabled={!!busy || !trail.length}
              onClick={() => setTrail([])}
            >
              All files
            </button>
            {trail.map((t, i) => (
              <button
                className="btn btn-ghost"
                disabled={!!busy || i === trail.length - 1}
                key={t.id}
                onClick={() => setTrail(trail.slice(0, i + 1))}
              >
                <Icon name="chevron" size={12} />
                {t.name}
              </button>
            ))}
            <button
              className="btn btn-ghost"
              disabled={loading || !!busy}
              onClick={() => refresh((x) => x + 1)}
            >
              Refresh
            </button>
          </nav>
          {loading ? (
            <p>Loading videos and folders…</p>
          ) : (
            <div className="direct-list">
              {entries.length === 0 && !issue && (
                <p>This folder has no videos on this page.</p>
              )}
              {entries.map((e) => (
                <button
                  className="direct-file"
                  key={e.id}
                  disabled={!!busy}
                  onClick={() => void open(e)}
                >
                  {e.folder ? (
                    <Icon name="folder" size={28} />
                  ) : (
                    <DropboxThumb
                      url={
                        base +
                        '/accounts/' +
                        account +
                        '/thumbnail?file_id=' +
                        encodeURIComponent(e.id)
                      }
                    />
                  )}
                  <span>
                    <strong>{e.name}</strong>
                    <small>
                      {e.folder
                        ? 'Folder'
                        : (e.size / 1048576).toFixed(1) + ' MB'}
                    </small>
                  </span>
                  <span>
                    {busy === e.id
                      ? 'Importing…'
                      : e.folder
                        ? 'Open folder'
                        : 'Use video'}{' '}
                    {e.folder ? (
                      <Icon name="chevron" size={14} />
                    ) : (
                      <Icon name="play" size={14} />
                    )}
                  </span>
                </button>
              ))}
            </div>
          )}
          {next && (
            <button
              className="btn btn-ghost"
              disabled={loading || !!busy}
              onClick={() => void more()}
            >
              Load more
            </button>
          )}
        </section>
      )}
    </main>
  )
}
function DropboxThumb({ url }: { url: string }) {
  const [failed, setFailed] = useState(false)
  return failed ? (
    <Icon name="fileVideo" size={28} />
  ) : (
    <img
      src={url}
      alt=""
      loading="lazy"
      onError={() => setFailed(true)}
      className="direct-thumb"
    />
  )
}
