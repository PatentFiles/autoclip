import './production.css'
import { useEffect, useRef, useState } from 'react'
import type { Session } from '@supabase/supabase-js'
import { auth, call } from './client'

type Kind = 'intro' | 'outro' | 'music'
type Asset = { id: string; name: string; kind: Kind; shared: boolean }
type Mix = {
  intro: string | null
  outro: string | null
  music: string | null
  gain_db: number
}
type Preset = { id: string; mix: Mix }
type Library = { assets: Asset[]; default: Preset | null; can_share: boolean }
type Props = {
  session: Session
  disabled: boolean
  onChange: (id: string | null) => void
  onBusy: (busy: boolean) => void
}
const blank: Mix = { intro: null, music: null, outro: null, gain_db: -24 }
const labels: Record<Kind, string> = {
  intro: 'Channel intro',
  music: 'Background music',
  outro: 'Channel outro',
}
const kinds: Kind[] = ['intro', 'music', 'outro']
const message = (e: unknown) =>
  e instanceof Error ? e.message : 'Could not update production settings.'

export function Production({ session, disabled, onChange, onBusy }: Props) {
  const [assets, setAssets] = useState<Asset[]>([]),
    [saved, setSaved] = useState<Mix>(blank)
  const [draft, setDraft] = useState<Mix>(blank),
    [canShare, setCanShare] = useState(false)
  const [working, setWorking] = useState(''),
    [error, setError] = useState(''),
    [shared, setShared] = useState(false)
  const [loaded, setLoaded] = useState(false),
    [notice, setNotice] = useState('')
  const [preview, setPreview] = useState<{ url: string; asset: Asset } | null>(
    null,
  )
  const [attempt, setAttempt] = useState(0),
    [skipped, setSkipped] = useState(false)
  const alive = useRef(true),
    callback = useRef({ onChange, onBusy }),
    token = useRef(session)
  const file = useRef<Partial<Record<Kind, HTMLInputElement | null>>>({})
  callback.current = { onChange, onBusy }
  token.current = session
  const dirty =
    kinds.some((k) => draft[k] !== saved[k]) || draft.gain_db !== saved.gain_db
  useEffect(() => {
    let live = true
    alive.current = true
    setWorking('')
    setLoaded(false)
    setError('')
    setSkipped(false)
    setPreview(null)
    call<Library>(token.current, '/v1/production')
      .then((data) => {
        if (!live) return
        const mix = data.default?.mix ?? blank
        setAssets(data.assets)
        setCanShare(data.can_share)
        setDraft(mix)
        setSaved(mix)
        callback.current.onChange(data.default?.id ?? null)
        setLoaded(true)
      })
      .catch((e) => {
        if (live) setError(message(e))
      })
    return () => {
      live = false
      alive.current = false
      callback.current.onBusy(false)
    }
  }, [session.user.id, attempt])
  useEffect(() => {
    callback.current.onBusy(!skipped && (!loaded || !!working || dirty))
  }, [loaded, working, dirty, skipped])
  function stillHere(id: string) {
    return alive.current && token.current.user.id === id
  }
  const locked = disabled || !!working || !loaded
  function update(kind: Kind, v: string | null) {
    setDraft((old) => ({ ...old, [kind]: v }))
    setNotice('')
    setPreview(null)
  }
  async function save(makeDefault: boolean) {
    const owner = session.user.id
    setWorking('Saving mix…')
    setError('')
    try {
      const p = await call<Preset>(session, '/v1/production/presets', 'POST', {
        mix: draft,
        make_default: makeDefault,
      })
      if (!stillHere(owner)) return
      setSaved(p.mix)
      setDraft(p.mix)
      callback.current.onChange(p.id)
      setNotice(
        makeDefault
          ? 'Saved as your default production mix.'
          : 'Applied to this job.',
      )
    } catch (e) {
      if (stillHere(owner)) setError(message(e))
    } finally {
      if (stillHere(owner)) setWorking('')
    }
  }
  async function upload(kind: Kind, media: File | undefined) {
    if (!media) return
    const owner = session.user.id
    setError('')
    setNotice('')
    const maximum = (kind === 'music' ? 256 : 128) * 1024 ** 2
    if (media.size > maximum || !media.size) {
      setError('Choose a file within the size limit.')
      return
    }
    setWorking('Uploading ' + media.name + '…')
    try {
      const ticket = await call<{
        bucket: string
        path: string
        token: string
      }>(session, '/v1/uploads', 'POST', { name: media.name })
      if (!stillHere(owner)) return
      const pushed = await auth!.storage
        .from(ticket.bucket)
        .uploadToSignedUrl(ticket.path, ticket.token, media, {
          contentType: media.type || 'application/octet-stream',
        })
      if (pushed.error) throw pushed.error
      if (!stillHere(owner)) return
      const entry = await call<Asset>(
        session,
        '/v1/production/assets',
        'POST',
        {
          kind,
          name: media.name.replace(/\.[^.]+$/, '').slice(0, 140) || media.name,
          path: ticket.path,
          shared: kind === 'music' && canShare && shared,
        },
      )
      if (!stillHere(owner)) return
      setAssets((old) =>
        [...old.filter((a) => a.id !== entry.id), entry].sort((a, b) =>
          a.name.localeCompare(b.name),
        ),
      )
      update(kind, entry.id)
    } catch (e) {
      if (stillHere(owner)) setError(message(e))
    } finally {
      if (stillHere(owner)) setWorking('')
    }
  }
  async function listen(asset: Asset) {
    const owner = session.user.id
    setWorking('Opening preview…')
    setError('')
    try {
      const ticket = await call<{ url: string }>(
        session,
        '/v1/production/assets/' + asset.id + '/preview',
      )
      if (stillHere(owner)) setPreview({ url: ticket.url, asset })
    } catch (e) {
      if (stillHere(owner)) setError(message(e))
    } finally {
      if (stillHere(owner)) setWorking('')
    }
  }
  return (
    <details className="cloud-production">
      <summary>Music, intro &amp; outro</summary>
      {!loaded && !error && (
        <p role="status">Loading your production library…</p>
      )}
      {loaded && (
        <>
          {kinds.map((kind) => {
            const entry = assets.find((a) => a.id === draft[kind])
            return (
              <div className="cloud-production-row" key={kind}>
                <label>
                  {labels[kind]}
                  <select
                    disabled={locked}
                    value={draft[kind] || ''}
                    onChange={(e) => update(kind, e.target.value || null)}
                  >
                    <option value="">None</option>
                    {assets
                      .filter((a) => a.kind === kind)
                      .map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.name}
                          {a.shared ? ' · Catalog' : ''}
                        </option>
                      ))}
                  </select>
                </label>
                <input
                  type="file"
                  hidden
                  ref={(el) => {
                    file.current[kind] = el
                  }}
                  accept=".mp4,.mov,.mkv,.webm,.m4a,.mp3,.wav,.aac,.flac,.aiff"
                  onChange={(e) => {
                    const media = e.currentTarget.files?.[0]
                    e.currentTarget.value = ''
                    void upload(kind, media)
                  }}
                />
                <button
                  className="btn btn-ghost"
                  type="button"
                  disabled={locked}
                  onClick={() => file.current[kind]?.click()}
                >
                  Upload {kind === 'music' ? 'track' : kind}
                </button>
                {entry && (
                  <button
                    className="btn btn-ghost"
                    type="button"
                    disabled={locked}
                    onClick={() => void listen(entry)}
                  >
                    Preview {kind}
                  </button>
                )}
              </div>
            )
          })}
          {canShare && (
            <label className="cloud-production-check">
              <input
                type="checkbox"
                disabled={locked}
                checked={shared}
                onChange={(e) => setShared(e.target.checked)}
              />{' '}
              Publish newly uploaded music to the customer catalog
            </label>
          )}
          {draft.music && (
            <label>
              Music level · {draft.gain_db} dB
              <input
                type="range"
                disabled={locked}
                min="-45"
                max="-12"
                step="1"
                value={draft.gain_db}
                onChange={(e) => {
                  setDraft({ ...draft, gain_db: Number(e.target.value) })
                  setNotice('')
                }}
              />
            </label>
          )}
          {preview &&
            (preview.asset.kind === 'music' ? (
              <audio src={preview.url} controls preload="metadata" />
            ) : (
              <video src={preview.url} controls preload="metadata" />
            ))}
          <small>
            Backing tracks loop under speech and duck when someone speaks. Music
            supports up to 30 minutes and 256 MiB. Intros and outros support 60
            seconds and 128 MiB each.
          </small>
          <div className="cloud-production-actions">
            <button
              type="button"
              className="btn btn-ghost"
              disabled={locked || !dirty}
              onClick={() => void save(false)}
            >
              Apply to this job
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={locked}
              onClick={() => void save(true)}
            >
              Save as account default
            </button>
            {dirty && (
              <button
                className="btn btn-ghost"
                type="button"
                disabled={locked}
                onClick={() => setDraft(saved)}
              >
                Discard changes
              </button>
            )}
          </div>
          {dirty && (
            <small>
              Apply or discard these changes before requesting a quote.
            </small>
          )}
        </>
      )}
      {(working || notice) && <p role="status">{working || notice}</p>}
      {error && <p role="alert">{error}</p>}
      {!loaded && error && (
        <div className="cloud-production-actions">
          <button
            type="button"
            className="btn btn-ghost"
            disabled={disabled}
            onClick={() => setAttempt((a) => a + 1)}
          >
            Reload library
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={disabled || skipped}
            onClick={() => {
              setSkipped(true)
              callback.current.onChange(null)
              setNotice('This job will use clean audio and video.')
            }}
          >
            Continue without extras
          </button>
        </div>
      )}
    </details>
  )
}
