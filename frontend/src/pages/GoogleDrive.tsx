import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import type { Source } from '../api'
import { DriveVideoThumbnail } from '../components/DriveVideoThumbnail'
import { Modal } from '../components/Modal'
import { Icon } from '../components/Icon'
import { request, useStudio, type Profile } from '../studio'
import './google-drive.css'

type Connection = { id: string; label: string; service: string }
type DriveFile = {
  id: string
  name: string
  size?: string
  mimeType?: string
  modifiedTime?: string
  videoMediaMetadata?: { durationMillis?: string }
}
type FilePage = { files: DriveFile[]; next_page_token?: string }
type PickerStatus = { status: string; detail?: string; connection_id?: string; picked_count?: number }

const connectionSettings = '/profiles#drive'
const message = (error: unknown) => error instanceof Error ? error.message : String(error)

function fileDetails(file: DriveFile) {
  const ext = file.name.includes('.') ? file.name.split('.').pop()?.toUpperCase() : ''
  const labels = [ext || file.mimeType?.split('/').pop()?.toUpperCase() || 'Video']
  const seconds = Math.round(Number(file.videoMediaMetadata?.durationMillis) / 1000)
  if (seconds > 0) {
    const hh = Math.floor(seconds / 3600)
    const mm = Math.floor(seconds / 60) % 60
    const ss = String(seconds % 60).padStart(2, '0')
    labels.push(hh ? hh + ':' + String(mm).padStart(2, '0') + ':' + ss : mm + ':' + ss)
  }
  const bytes = Number(file.size)
  if (bytes > 0) {
    const unit = Math.min(3, Math.floor(Math.log10(bytes) / 3))
    labels.push(Number((bytes / (1000 ** unit)).toFixed(1)) + ' ' + ['B', 'KB', 'MB', 'GB'][unit])
  }
  return labels.join(' · ')
}

export function GoogleDrive() {
  const { profile, error } = useStudio()
  const location = useLocation()
  return (
    <div className="studio-page drive-library">
      <header>
        <h1>Google Drive</h1>
        {profile && <p>Videos shared with {profile.name}.</p>}
        {location.state?.projectOptions && <Link to="/new" state={location.state}>Back to New Project</Link>}
      </header>
      {profile ? <ArtistDrives key={profile.id} profile={profile} /> : <p role="status">{error || 'Loading profile…'}</p>}
    </div>
  )
}

function ArtistDrives({ profile }: { profile: Profile }) {
  const base = '/api/google/profiles/' + encodeURIComponent(profile.id)
  const [accounts, setAccounts] = useState<Connection[] | null>(null)
  const [issue, setIssue] = useState('')
  const [retry, setRetry] = useState(0)
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const active = accounts?.find(a => a.id === params.get('account')) ?? accounts?.[0]

  useEffect(() => {
    let live = true
    setIssue('')
    request<Connection[]>(base + '/connections')
      .then(data => { if (live) setAccounts(data.filter(a => a.service === 'drive')) })
      .catch(e => { if (live) setIssue(message(e)) })
    return () => { live = false }
  }, [base, retry])

  if (issue) return <div role="alert" className="ac-panel"><p>{issue}</p><button className="btn btn-ghost" onClick={() => setRetry(n => n + 1)}>Try again</button></div>
  if (!accounts) return <p role="status">Loading Drive accounts…</p>
  if (!active) return (
    <section className="ac-panel drive-empty">
      <Icon name="drive" size={28} />
      <h2>Connect Google Drive</h2>
      <p>Connect a Drive account to {profile.name} to choose videos for a project.</p>
      <Link className="btn btn-primary" to={connectionSettings}>Set up Google Drive</Link>
    </section>
  )
  return (
    <section className="ac-panel drive-panel">
      <div className="drive-account">
        <label>
          <span>Drive account</span>
          <select aria-label="Drive account" value={active.id} onChange={e => setParams({ account: e.target.value }, { replace: true, state: location.state })}>
            {accounts.map(a => <option key={a.id} value={a.id}>{a.label}</option>)}
          </select>
        </label>
        <Link to={connectionSettings}>Manage connections</Link>
      </div>
      <AccountVideos key={active.id} base={base} profile={profile} account={active} />
    </section>
  )
}

function AccountVideos({ base, profile, account }: { base: string; profile: Profile; account: Connection }) {
  const path = base + '/connections/' + encodeURIComponent(account.id)
  const navigate = useNavigate()
  const location = useLocation()
  const [files, setFiles] = useState<DriveFile[]>([])
  const [nextPage, setNextPage] = useState('')
  const [previewRetry, setPreviewRetry] = useState(0)
  const [previewFile, setPreviewFile] = useState<DriveFile | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [listIssue, setListIssue] = useState('')
  const [actionIssue, setActionIssue] = useState('')
  const [notice, setNotice] = useState('')
  const [importing, setImporting] = useState('')
  const [openingPicker, setOpeningPicker] = useState(false)
  const attemptKey = 'autoclip-drive-picker/' + profile.id + '/' + account.id
  // Remember the opaque attempt id so that a refresh while Google is open resumes polling.
  const [attempt, setAttempt] = useState(() => sessionStorage.getItem(attemptKey) || '')
  const [pickerUrl, setPickerUrl] = useState('')
  const live = useRef(false)
  const sequence = useRef(0)
  const acting = useRef(false)
  const busy = Boolean(importing || openingPicker || attempt)

  const load = useCallback(async (token = '') => {
    const seq = ++sequence.current
    setLoading(true)
    setListIssue('')
    try {
      const page = await request<FilePage>(path + '/files' + (token ? '?page_token=' + encodeURIComponent(token) : ''))
      if (!live.current || seq !== sequence.current) return
      setFiles(old => {
        if (!token) return page.files
        const unique = new Map(old.map(f => [f.id, f]))
        for (const f of page.files) unique.set(f.id, f)
        return Array.from(unique.values())
      })
      setNextPage(page.next_page_token || '')
      setLoaded(true)
    } catch (e) {
      if (live.current && seq === sequence.current) setListIssue(message(e))
    } finally {
      if (live.current && seq === sequence.current) setLoading(false)
    }
  }, [path])

  useEffect(() => {
    live.current = true
    void load()
    return () => { live.current = false; sequence.current++ }
  }, [load])

  useEffect(() => {
    if (!attempt) return
    let running = true
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const result = await request<PickerStatus>(base + '/attempts/' + encodeURIComponent(attempt))
        if (!running) return
        if (result.status === 'pending') {
          timer = setTimeout(() => void poll(), 1300)
          return
        }
        if (result.status !== 'connected') throw Error(result.detail || 'Google Drive selection did not finish.')
        if (result.connection_id && result.connection_id !== account.id) throw Error('The selected videos belong to a different Drive account.')
        const count = result.picked_count
        setNotice(typeof count === 'number' ? (count ? count + (count === 1 ? ' video selected.' : ' videos selected.') : 'No videos selected.') : 'Selection complete.')
        void load()
      } catch (e) {
        if (!running) return
        setActionIssue(message(e))
      }
      if (running) {
        sessionStorage.removeItem(attemptKey)
        setPickerUrl('')
        setAttempt('')
      }
    }
    void poll()
    return () => { running = false; clearTimeout(timer) }
  }, [attempt, attemptKey, account.id, base, load])

  async function chooseVideos() {
    if (acting.current || busy) return
    acting.current = true
    setActionIssue('')
    setNotice('')
    setOpeningPicker(true)
    // Reserve the tab during the click so browser popup protection allows the picker.
    const popup = window.open('about:blank', '_blank')
    if (popup) popup.opener = null
    try {
      const result = await request<{ attempt_id: string; url: string }>(
        base + '/connect/drive?pick=true&account_id=' + encodeURIComponent(account.id), 'POST',
      )
      sessionStorage.setItem(attemptKey, result.attempt_id)
      if (popup && !popup.closed) popup.location.replace(result.url)
      if (live.current) { setPickerUrl(result.url); setAttempt(result.attempt_id) }
    } catch (e) {
      popup?.close()
      if (live.current) setActionIssue(message(e))
    } finally {
      acting.current = false
      if (live.current) setOpeningPicker(false)
    }
  }

  async function importVideo(file: DriveFile) {
    if (acting.current || busy) return
    acting.current = true
    setActionIssue('')
    setNotice('')
    setImporting(file.id)
    try {
      const src = await request<Source>(path + '/import/' + encodeURIComponent(file.id), 'POST')
      if (live.current) navigate('/new?driveSource=' + encodeURIComponent(src.id), {
        state: {
          ...location.state,
          driveProfileId: profile.id,
          drivePreview: { accountId: account.id, fileId: file.id, modifiedTime: file.modifiedTime },
        },
      })
    } catch (e) {
      if (live.current) setActionIssue(message(e))
    } finally {
      acting.current = false
      if (live.current) setImporting('')
    }
  }

  return (
    <>
      <div className="drive-list-heading">
        <h2>Videos</h2>
        <div className="ac-toolbar">
          <button className="btn btn-ghost" disabled={loading || busy} onClick={() => { setPreviewRetry(n => n + 1); void load() }}><Icon name="refresh" size={15} /> Refresh</button>
          <button className="btn btn-primary" disabled={busy} onClick={() => void chooseVideos()}><Icon name="plus" size={16} /> Choose videos in Google Drive</button>
        </div>
      </div>
      {attempt && (
        <div className="drive-status" role="status">
          Finish selecting videos in Google Drive.
          {pickerUrl && <a href={pickerUrl} target="_blank" rel="noreferrer">Open Google Picker</a>}
          <button className="btn btn-quiet" onClick={() => {
            sessionStorage.removeItem(attemptKey); setAttempt(''); setPickerUrl(''); void load()
          }}>Stop waiting</button>
        </div>
      )}
      {notice && <p role="status">{notice}</p>}
      {actionIssue && <p role="alert" className="ac-inline-error">{actionIssue}</p>}
      {listIssue && <p role="alert" className="ac-inline-error">{listIssue}</p>}
      {!loaded && loading && <p role="status">Loading videos…</p>}
      {loaded && !listIssue && !files.length && <div className="drive-empty">
        <Icon name="fileVideo" size={28} /><h3>No videos shared yet</h3>
        <p>Choose videos in Google Drive to see them here.</p>
      </div>}
      {files.length > 0 && <ul className="drive-files" aria-label="Google Drive videos">
        {files.map(file => (
          <li key={file.id} className="drive-file-row">
            <button type="button" className="drive-preview-button" aria-label={'Preview ' + file.name}
              title="Enlarge thumbnail" onClick={() => setPreviewFile(file)}>
              <DriveVideoThumbnail profileId={profile.id} accountId={account.id} fileId={file.id}
                modifiedTime={file.modifiedTime} retry={previewRetry} />
            </button>
            <button type="button" className="drive-file" disabled={busy} onClick={() => void importVideo(file)}>
              <span className="drive-file-text"><strong>{file.name}</strong><span>{fileDetails(file)}</span></span>
              <span className="drive-file-action">{importing === file.id ? 'Importing…' : 'Use video'} <Icon name="arrowRight" size={15} /></span>
            </button>
          </li>
        ))}
      </ul>}
      {previewFile && (
        <Modal title={previewFile.name} subtitle={fileDetails(previewFile)}
          className="drive-preview-modal" onClose={() => setPreviewFile(null)}>
          <DriveVideoThumbnail profileId={profile.id} accountId={account.id} fileId={previewFile.id}
            modifiedTime={previewFile.modifiedTime} retry={previewRetry} />
        </Modal>
      )}
      {importing && <p role="status">Importing {files.find(f => f.id === importing)?.name} for New Project…</p>}
      {nextPage && <button className="btn btn-ghost" disabled={loading || busy} onClick={() => void load(nextPage)}>{loading ? 'Loading…' : 'Load more videos'}</button>}
    </>
  )
}
