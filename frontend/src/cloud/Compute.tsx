import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { Session } from '@supabase/supabase-js'
import { auth, call, configured } from './client'
import { Icon } from '../components/Icon'
import './compute.css'

export type Hardware = 'auto' | 'cpu' | 'gpu'
export type ComputeSelection = {
  compute_target: 'cloud' | 'local'
  device_id?: string
  hardware: Hardware
}
type HardwareInfo = { gpu_available?: boolean; gpu_name?: string; [key: string]: unknown }
type Device = { id: string; name: string; platform: string; online: boolean; hardware: HardwareInfo; last_seen_at?: string }
type Overview = { cloud: { available: boolean; backend: string }; generation_enabled: boolean; devices: Device[] }
type Companion = { connected: boolean; user_id?: string; device_id?: string; name?: string; hardware?: HardwareInfo; error?: string }
type ComputeState = {
  userId: string
  selection: ComputeSelection
  select: (next: Partial<ComputeSelection>) => void
  overview: Overview | null
  companion: Companion | null
  busy: boolean
  error: string
  ready: boolean
  refresh: () => Promise<void>
  connect: () => Promise<void>
  disconnect: () => Promise<void>
}
const Context = createContext<ComputeState | null>(null)
const initial: ComputeSelection = { compute_target: 'cloud', hardware: 'auto' }
// The hosted website never probes loopback or receives a local control token.
// Native controls are served only by the same-origin desktop application.
export const connectedDesktop = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
  && /^\/online(?:\/|$)/.test(location.pathname)
export const generationEnabled = import.meta.env.VITE_ENABLE_GENERATION === 'true'
export const websiteUrl = import.meta.env.VITE_WEBSITE_URL || 'https://autoclip.bolt.host'
const releases = 'https://github.com/PatentFiles/autoclip/releases'

function savedSelection(uid: string): ComputeSelection {
  try {
    const saved = JSON.parse(localStorage.getItem('autoclip_compute_' + uid) || 'null')
    if (saved && ['cloud', 'local'].includes(saved.compute_target)
      && ['auto', 'cpu', 'gpu'].includes(saved.hardware)) return {
      compute_target: saved.compute_target, hardware: saved.hardware,
      ...(typeof saved.device_id === 'string' ? { device_id: saved.device_id } : {}),
    }
  } catch { /* Storage can be disabled in private browsing. */ }
  return initial
}
async function companionCall<T>(path: string, body?: unknown): Promise<T> {
  if (!connectedDesktop) throw Error('Open the AutoClip desktop app to connect this computer.')
  const response = await fetch('/api/companion/' + path, {
    method: body === undefined ? 'GET' : 'POST', cache: 'no-store',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const value = await response.json().catch(() => ({}))
  if (!response.ok) throw Error(typeof value.detail === 'string' ? value.detail : 'The desktop connection could not be updated.')
  return value as T
}
export function computeQuery(selection: ComputeSelection): string {
  const query = new URLSearchParams({ compute_target: selection.compute_target, hardware: selection.hardware })
  if (selection.compute_target === 'local' && selection.device_id) query.set('device_id', selection.device_id)
  return query.toString()
}
export function computeBody(selection: ComputeSelection): ComputeSelection {
  return { compute_target: selection.compute_target, hardware: selection.hardware,
    ...(selection.compute_target === 'local' && selection.device_id ? { device_id: selection.device_id } : {}) }
}

export function ComputeProvider({ session, children }: { session: Session; children: ReactNode }) {
  const [selection, setSelection] = useState<ComputeSelection>(() => savedSelection(session.user.id))
  const [overview, setOverview] = useState<Overview | null>(null)
  const [companion, setCompanion] = useState<Companion | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const currentUser = useRef(session.user.id)
  currentUser.current = session.user.id
  useEffect(() => {
    setSelection(savedSelection(session.user.id)); setOverview(null); setCompanion(null); setError('')
  }, [session.user.id])
  const select = useCallback((next: Partial<ComputeSelection>) => {
    setSelection(old => {
      const value = { ...old, ...next }
      try { localStorage.setItem('autoclip_compute_' + session.user.id, JSON.stringify(value)) } catch { /* Optional preference only. */ }
      return value
    })
  }, [session.user.id])
  const refresh = useCallback(async () => {
    if (!configured) return
    const owner = session.user.id
    const result = await call<Overview>(session, '/v1/compute')
    if (currentUser.current !== owner) return
    setOverview(result)
    if (connectedDesktop) {
      const native = await companionCall<Companion>('status')
      if (currentUser.current === owner) setCompanion(native)
    }
  }, [session])
  useEffect(() => {
    let active = true
    const load = () => { void refresh().catch(() => {
      // Availability is checked again when a quote is requested. Keep saved work
      // usable during a temporary status outage; never switch compute silently.
      if (active) setOverview(null)
    }) }
    load()
    const timer = window.setInterval(load, 30000)
    window.addEventListener('focus', load)
    return () => { active = false; clearInterval(timer); window.removeEventListener('focus', load) }
  }, [refresh])
  const connect = async () => {
    setBusy(true); setError('')
    try {
      const { data, error: failure } = await auth!.auth.getSession()
      if (failure || !data.session || data.session.user.id !== session.user.id) throw Error('Sign in again before connecting this computer.')
      const result = await companionCall<Companion>('connect', {
        // The native app exchanges this access token for a device-scoped worker
        // credential. Browser refresh tokens never leave the Supabase SDK.
        access_token: data.session.access_token,
        hardware: selection.hardware,
      })
      setCompanion(result)
      await refresh()
      if (result.device_id) select({ compute_target: 'local', device_id: result.device_id })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  const disconnect = async () => {
    setBusy(true); setError('')
    try {
      await companionCall('disconnect', {})
      setCompanion({ connected: false })
      await refresh()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  const device = overview?.devices.find(item => item.id === selection.device_id)
  const ready = selection.compute_target === 'cloud' ? configured : Boolean(device?.online
    && (selection.hardware !== 'gpu' || device.hardware?.gpu_available))
  const state = useMemo(() => ({ userId: session.user.id, selection, select, overview, companion, busy, error, ready, refresh, connect, disconnect }),
    [selection, select, overview, companion, busy, error, ready, refresh])
  return <Context.Provider value={state}>{children}</Context.Provider>
}
export function useCompute() {
  const context = useContext(Context)
  if (!context) throw Error('Processing preferences require a signed-in workspace.')
  return context
}

export function ProcessingPanel({ disabled = false }: { disabled?: boolean }) {
  const { userId, selection, select, overview, companion, busy, error, refresh, connect, disconnect } = useCompute()
  const local = selection.compute_target === 'local'
  const device = overview?.devices.find(item => item.id === selection.device_id)
  return <section className="ac-compute" aria-label="Processing options">
    <div className="ac-compute-heading"><strong><Icon name="bolt" /> Processing</strong>
      <button className="btn btn-ghost" type="button" disabled={disabled || busy}
        onClick={() => void refresh().catch(() => undefined)} aria-label="Refresh connected computers"><Icon name="refresh" size={15} /></button></div>
    <fieldset disabled={disabled || busy}>
      <legend className="sr-only">Choose where this job runs</legend>
      <div className="ac-compute-modes">
        <button type="button" aria-pressed={!local} onClick={() => select({ compute_target: 'cloud' })}>
          <Icon name="cloud" /><span><strong>Online cloud</strong><small>Use processing credits</small></span></button>
        <button type="button" aria-pressed={local} onClick={() => select({ compute_target: 'local' })}>
          <Icon name="panel" /><span><strong>My computer</strong><small>Use local CPU or GPU</small></span></button>
      </div>
      {local && <div className="ac-compute-fields">
        <label>Computer<select aria-label="Computer" value={selection.device_id || ''} onChange={e => select({ device_id: e.target.value || undefined, hardware: 'auto' })}>
          <option value="">Choose a connected computer</option>
          {overview?.devices.map(item => <option key={item.id} value={item.id}>{item.name} · {item.online ? 'Online' : 'Offline'}</option>)}
        </select></label>
        <label>Acceleration<select aria-label="Acceleration" value={selection.hardware} onChange={e => select({ hardware: e.target.value as Hardware })}>
          <option value="auto">Automatic</option><option value="cpu">CPU only</option>
          <option value="gpu" disabled={!device?.hardware?.gpu_available}>GPU{device?.hardware?.gpu_name ? ' · ' + device.hardware.gpu_name : ''}</option>
        </select></label>
      </div>}
    </fieldset>
    {local ? <>
      <p>Local processing uses no cloud processing credits; plan features and storage limits still apply. This connected workspace uploads source media and finished exports to your private account so projects stay available on the website.</p>
      <p className="ac-compute-status">{device?.online ? 'Keep ' + device.name + ' running and awake until the job finishes.' : 'Open AutoClip on your Windows PC or Mac, sign in, and connect the computer.'}</p>
    </> : <p>Clipping, podcast editing and music video arrangement run on cloud CPU workers. Your computer can be closed after the upload and job submission finish.</p>}
    {!local && overview && !overview.cloud.available && <p className="ac-compute-status">Cloud processing is currently unavailable. Choose a connected computer or check again later.</p>}
    {connectedDesktop && <div className="ac-compute-connect">
      <span>{companion?.connected ? companion.user_id === userId ? 'This computer is connected to your account.' : 'This computer is connected to another account. Disconnect it before connecting your account.' : 'Connect this computer to run jobs from your account.'}</span>
      <button className="btn btn-ghost" type="button" disabled={disabled || busy || !configured}
        onClick={() => void (companion?.connected ? disconnect() : connect())}>
        {busy ? 'Updating…' : companion?.connected ? 'Disconnect computer' : 'Connect this computer'}
      </button>
    </div>}
    {error && <p role="alert">{error}</p>}
  </section>
}

function safeDownload(value: string | undefined): string | null {
  if (!value) return null
  try { const url = new URL(value); return url.protocol === 'https:' && !url.username && !url.password ? url.href : null }
  catch { return null }
}
export function ProcessingSettings() {
  const windows = safeDownload(import.meta.env.VITE_WINDOWS_DOWNLOAD_URL)
  const mac = safeDownload(import.meta.env.VITE_MACOS_DOWNLOAD_URL)
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Processing & desktop apps</h1><p>Use the same account for podcast edits, clips and music video arrangements on the website, Windows and Mac.</p></div></header>
    <ProcessingPanel />
    <section className="ac-panel ac-form"><h2>Windows & macOS</h2>
      <p>Install AutoClip, open its connected workspace and sign in with your website account. Connect the computer above, then choose it when submitting a job. CPU processing is available without a dedicated graphics card.</p>
      <div className="wc-buttons">
        <a className="btn btn-primary" href={windows || releases} target="_blank" rel="noreferrer">{windows ? 'Download for Windows' : 'Windows releases'}</a>
        <a className="btn btn-ghost" href={mac || releases} target="_blank" rel="noreferrer">{mac ? 'Download for macOS' : 'macOS releases'}</a>
        {connectedDesktop && <a className="btn btn-ghost" href="/">Open offline workspace</a>}
        <a className="btn btn-ghost" href={websiteUrl} target="_blank" rel="noreferrer">Open website</a>
      </div>
      <p className="ac-muted">GPU acceleration depends on the computer and export format. Automatic mode uses supported hardware and falls back to the CPU when needed. Keep your computer awake during local processing. Synchronized media still uses your account storage.</p>
    </section>
  </div>
}
