import type { Campaign } from './Rewards'
import { RedditOptions } from '../components/RedditOptions'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Job, type Clip } from '../api'
import { currentVersions, preferredExport } from '../exportVersions'
import {
  artistPlatforms,
  names,
  request,
  useStudio,
  type Destination,
  type Profile,
} from '../studio'
import { useWorkspace } from '../workspace'

type Meta = {
  title: string
  description: string
  hashtags: string
  tags: string[]
}
type Options = {
  privacy?: string
  made_for_kids?: boolean
  tiktok_mode?: string
  subreddit?: string
  flair_id?: string
  flair_name?: string
  collaborators?: string[]
}
type Guest = { name: string; handles: Record<string, string>; hashtags: string }
type Draft = {
  reward_id?: string
  reward_approvals?: string[]
  immediate?: boolean
  guests: Record<string, Guest[]>
  ids: string[]
  exports: Record<string, string>
  collaborators: string[]
  artists: Record<string, string[]>
  assignments: Record<string, string[]>
  options: Record<string, Options>
  metadata: Record<string, Meta>
  hashtags: string
  campaign: string
  first: string
  interval: number
  timezone: string
}
type Delivery = {
  caption?: string
  connector: string
  id: string
  platform: string
  label: string
  title: string
  status: string
  due: string
  detail: string
  url?: string
  remote_id?: string
  export_id: string
  destination_profile: string
  channel: string
}
type Plan = {
  duplicates?: { key:string; evidence:string; a:{title:string}; b:{title:string} }[]
  digest: string
  deliveries: {
    clip_id: string
    platform: string
    label: string
    due: string
    metadata: Meta
  }[]
}
const fresh: Draft = {
  guests: {},
  ids: [],
  exports: {},
  collaborators: [],
  artists: {},
  assignments: {},
  options: {},
  metadata: {},
  hashtags: '',
  campaign: '',
  first: '',
  interval: 180,
  timezone: 'America/Phoenix',
}

function toggle<T>(set: T[], value: T) {
  return set.includes(value) ? set.filter((x) => x !== value) : [...set, value]
}
function dirty(id: string) {
  try {
    return JSON.parse(
      localStorage.getItem('autoclip:pending-export-edits') || '[]',
    ).includes(id)
  } catch {
    return false
  }
}
function localTime(time: string, zone: string) {
  try {
    return (
      new Intl.DateTimeFormat(undefined, {
        dateStyle: 'medium',
        timeStyle: 'short',
        timeZone: zone,
      }).format(new Date(time)) +
      ' · ' +
      zone
    )
  } catch {
    return time
  }
}
export function UploadQueue() {
  const { profile, error } = useStudio()
  const { setProjectTitle } = useWorkspace()
  useEffect(() => setProjectTitle('Upload queue'), [setProjectTitle])
  return profile ? (
    <Queue key={profile.id} profile={profile} />
  ) : (
    <p>{error || 'Loading profile…'}</p>
  )
}
function Queue({ profile }: { profile: Profile }) {
  const { profiles } = useStudio()
  const [draft, setDraft] = useState<Draft>(fresh),
    [ready, setReady] = useState(false)
  const [projects, setProjects] = useState<Job[]>([]),
    [project, setProject] = useState('')
  const [available, setAvailable] = useState<Clip[]>([]),
    [clips, setClips] = useState<Record<string, Clip>>({})
  const [destinations, setDestinations] = useState<Destination[]>([]),
    [history, setHistory] = useState<Delivery[]>([])
  const [preview, setPreview] = useState<Plan | null>(null),
    [issue, setIssue] = useState(''),
    [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(false)
  const [copyProvider, setCopyProvider] = useState('ollama')
  const [campaigns, setCampaigns] = useState<Campaign[]>([])
  const reviewSnapshot = useRef<Draft | null>(null)
  const [saveState, setSaveState] = useState('')
  const path = '/api/studio/profiles/' + profile.id
  useEffect(() => {
    let active = true
    request<Campaign[]>(path + '/rewards/campaigns')
      .then((items) => {
        if (active) setCampaigns(items)
      })
      .catch((e) => {
        if (active) setIssue(e.message)
      })
    return () => {
      active = false
    }
  }, [path])
  const brief = campaigns.find((c) => c.id === draft.reward_id)
  const draftUrl = '/api/publishing-draft?profile_id=' + profile.id
  const pending = useRef<Draft | null>(null),
    timer = useRef<ReturnType<typeof setTimeout>>(),
    chain = useRef(Promise.resolve()),
    live = useRef(true)
  function save() {
    const value = pending.current
    if (!value) return chain.current
    pending.current = null
    chain.current = chain.current
      .catch(() => {})
      .then(async () => {
        try {
          await request(draftUrl, 'PUT', value)
          if (live.current && !pending.current) setSaveState('Saved locally')
        } catch (e) {
          if (current.current === value && !pending.current)
            pending.current = value
          if (live.current) {
            setIssue(String(e))
            setSaveState('Changes waiting to save')
          }
          throw e
        }
      })
    return chain.current
  }
  const current = useRef(draft)
  function update(fn: (d: Draft) => Draft) {
    const next = fn(current.current)
    current.current = next
    setDraft(next)
    pending.current = next
    setSaveState('Saving…')
    setPreview(null)
    clearTimeout(timer.current)
    timer.current = setTimeout(() => void save().catch(() => {}), 450)
  }
  const field = <K extends keyof Draft>(k: K, v: Draft[K]) =>
    update((d) => ({ ...d, [k]: v }))
  useEffect(() => {
    live.current = true
    Promise.all([request<Draft>(draftUrl), api.listJobs(200)])
      .then(([d, j]) => {
        if (!live.current) return
        current.current = d
        setDraft(d)
        setReady(true)
        setProjects(j.filter((x) => x.status === 'done'))
      })
      .catch((e) => {
        if (live.current) setIssue(e.message)
      })
    return () => {
      live.current = false
      clearTimeout(timer.current)
      void save().catch(() => {})
    }
  }, [draftUrl])
  useEffect(() => {
    let active = true
    async function read() {
      const items = await request<Delivery[]>(path + '/deliveries')
      if (active) setHistory(items)
    }
    const load = () =>
      void read().catch((e) => {
        if (active) setIssue(e.message)
      })
    load()
    const t = setInterval(load, 10000)
    return () => {
      active = false
      clearInterval(t)
    }
  }, [path])
  useEffect(() => {
    let active = true
    setAvailable([])
    if (project)
      api
        .listClips(project)
        .then((list) => {
          if (active)
            setAvailable(
              list.filter(
                (c) =>
                  currentVersions(c).length &&
                  c.status !== 'discarded' &&
                  !dirty(c.id),
              ),
            )
        })
        .catch((e) => {
          if (active) setIssue(e.message)
        })
    return () => {
      active = false
    }
  }, [project])
  const ids = draft.ids.join(','),
    links = draft.collaborators.join(',')
  useEffect(() => {
    let active = true
    Promise.allSettled(draft.ids.map((id) => api.getClip(id))).then(
      (results) => {
        if (active)
          setClips(
            Object.fromEntries(
              results.flatMap((r) =>
                r.status === 'fulfilled' ? [[r.value.id, r.value]] : [],
              ),
            ),
          )
      },
    )
    return () => {
      active = false
    }
  }, [ids])
  useEffect(() => {
    let active = true
    setDestinations([])
    Promise.all(
      [profile.id, ...draft.collaborators].map((p) =>
        request<Destination[]>('/api/studio/profiles/' + p + '/destinations'),
      ),
    )
      .then((groups) => {
        if (active) setDestinations(groups.flat())
      })
      .catch((e) => {
        if (active) setIssue(e.message)
      })
    return () => {
      active = false
    }
  }, [profile.id, links])
  async function run(job: () => Promise<void>) {
    setBusy(true)
    setIssue('')
    setNotice('')
    try {
      await job()
    } catch (e) {
      setIssue(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  const team = [
    profile,
    ...profiles.filter((p) => draft.collaborators.includes(p.id)),
  ]
  const meta = (c: Clip, d = draft): Meta =>
    d.metadata[c.id] || {
      title: c.title,
      description: c.title,
      hashtags: d.hashtags,
      tags: [],
    }
  const editMeta = (c: Clip, part: Partial<Meta>) =>
    update((d) => ({
      ...d,
      metadata: { ...d.metadata, [c.id]: { ...meta(c, d), ...part } },
    }))
  function opt(key: string, patch: Partial<Options>) {
    update((d) => ({
      ...d,
      options: { ...d.options, [key]: { ...d.options[key], ...patch } },
    }))
  }
  function partner(pid: string) {
    update((d) => {
      const partners = toggle(d.collaborators, pid)
      if (partners.includes(pid)) return { ...d, collaborators: partners }
      return {
        ...d,
        collaborators: partners,
        artists: Object.fromEntries(
          Object.entries(d.artists).map(([k, v]) => [
            k,
            v.filter((x) => x !== pid),
          ]),
        ),
        assignments: Object.fromEntries(
          Object.entries(d.assignments).map(([k, v]) => [
            k,
            v.filter((x) => !x.startsWith(pid + ':')),
          ]),
        ),
      }
    })
  }
  function move(i: number, j: number) {
    update((d) => {
      const order = [...d.ids]
      ;[order[i], order[j]] = [order[j], order[i]]
      return { ...d, ids: order }
    })
  }
  async function generate(items: string[]) {
    for (const id of items) {
      const c = clips[id]
      if (!c) continue
      const active = current.current
      const who = [
        ...team
          .filter((p) =>
            (active.artists[id] || team.map((p) => p.id)).includes(p.id),
          )
          .map((p) => p.name),
        ...(active.guests?.[id] || []).map((g) => g.name),
      ].join(', ')
      const data = await request<Meta>(
        '/api/clips/' + id + '/metadata',
        'POST',
        {
          provider: copyProvider,
          campaign: [active.campaign, who]
            .filter(Boolean)
            .join(' · ')
            .slice(0, 250),
          hashtags: active.hashtags,
        },
      )
      if (live.current)
        editMeta(c, {
          title: data.title,
          description: data.description,
          tags: data.tags,
        })
    }
  }
  async function reviewRelease(immediate: boolean) {
    await save()
    const initial = current.current
    const snapshot = { ...initial, immediate }
    if (immediate) {
      // Preserve the same instant on confirmation so a slow review cannot change the plan digest.
      snapshot.first = new Date().toISOString().slice(0, 19)
      snapshot.timezone = 'UTC'
    }
    const plan = await request<Plan>(path + '/preview', 'POST', snapshot)
    if (current.current === initial) {
      reviewSnapshot.current = snapshot
      setPreview(plan)
    }
  }
  async function refreshHistory() {
    setHistory(await request<Delivery[]>(path + '/deliveries'))
  }
  const invalid = draft.ids.some(
    (id) =>
      !clips[id] ||
      dirty(id) ||
      !currentVersions(clips[id]).some((e) => e.id === draft.exports[id]),
  )
  if (!ready) return <p role="status">{issue || 'Loading queue…'}</p>
  return (
    <div className="studio-page">
      <header>
        <h1>Upload queue</h1>
        <p>
          Prepare releases for {profile.name}. Scheduled deliveries run while
          AutoClip is open and the computer is awake.
        </p>
      </header>
      {issue && (
        <p className="ac-inline-error" role="alert">
          {issue}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      <section className="ac-panel ac-form">
        <h2>Edited clips</h2>
        <label>
          Project
          <select value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">Choose a finished project</option>
            {projects.map((j) => (
              <option key={j.id} value={j.id}>
                {j.source?.title || 'Untitled project'}
              </option>
            ))}
          </select>
        </label>
        {available.map((c) => (
          <div className="studio-item" key={c.id}>
            <span>{c.title}</span>
            <button
              className="btn btn-ghost"
              disabled={draft.ids.includes(c.id)}
              onClick={() =>
                update((d) => ({
                  ...d,
                  ids: [...d.ids, c.id],
                  exports: { ...d.exports, [c.id]: preferredExport(c)!.id },
                }))
              }
            >
              {draft.ids.includes(c.id) ? 'Added' : 'Add clip'}
            </button>
          </div>
        ))}
      </section>
      <section className="ac-panel ac-form">
        <h2>Campaign & collaborators</h2>
        <label>
          Model for titles and descriptions
          <select
            value={copyProvider}
            onChange={(e) => setCopyProvider(e.target.value)}
          >
            <option value="ollama">Ollama · On this computer</option>
            <option value="openai">OpenAI-compatible API</option>
            <option value="anthropic">Anthropic API</option>
            <option value="gemini">Gemini API</option>
          </select>
        </label>
        {copyProvider !== 'ollama' && (
          <p>
            Generating copy sends the selected clip transcript and campaign
            details to your configured provider. Its usage pricing applies.
          </p>
        )}
        <label>
          Clipping reward campaign
          <select
            value={draft.reward_id || ''}
            onChange={(e) =>
              update((d) => ({
                ...d,
                reward_id: e.target.value,
                reward_approvals: [],
              }))
            }
          >
            <option value="">Independent release</option>
            {campaigns.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} · {c.market}
              </option>
            ))}
          </select>
        </label>
        <Link to="/rewards">
          Manage campaign briefs and submission receipts
        </Link>
        <label>
          Release or campaign
          <input
            value={draft.campaign}
            maxLength={250}
            onChange={(e) => field('campaign', e.target.value)}
          />
        </label>
        <label>
          Campaign hashtags
          <input
            value={draft.hashtags}
            maxLength={500}
            onChange={(e) => field('hashtags', e.target.value)}
          />
        </label>
        <div className="studio-choices">
          {profiles
            .filter((p) => p.id !== profile.id)
            .map((p) => (
              <label key={p.id}>
                <input
                  type="checkbox"
                  checked={draft.collaborators.includes(p.id)}
                  onChange={() => partner(p.id)}
                />
                {p.name}
              </label>
            ))}
        </div>
        <Link to="/profiles">
          Manage artist profiles and connected accounts
        </Link>
        <div className="ac-form-row">
          <label>
            First release
            <input
              type="datetime-local"
              value={draft.first}
              onChange={(e) => field('first', e.target.value)}
            />
          </label>
          <label>
            Time zone
            <input
              value={draft.timezone}
              onChange={(e) => field('timezone', e.target.value)}
            />
          </label>
          <label>
            Minutes between clips
            <input
              type="number"
              min={1}
              max={1440}
              value={draft.interval}
              onChange={(e) =>
                field(
                  'interval',
                  Math.min(1440, Math.max(1, Number(e.target.value))),
                )
              }
            />
          </label>
        </div>
      </section>
      <section className="ac-panel ac-form">
        <h2>Destination settings</h2>
        {!destinations.length && (
          <p>Connect an account in Profiles to schedule your first delivery.</p>
        )}
        {destinations.map((d) => {
          const o = draft.options[d.key] || {}
          return (
            <div key={d.key} className="studio-destination queue-destination">
              <div className="queue-identity">
                <strong>
                  {names[d.platform]} · {d.label}
                </strong>
                <small>{team.find((p) => p.id === d.profile_id)?.name}</small>
              </div>
              <div className="queue-fields">
                {d.platform === 'youtube' && (
                  <div className="ac-form-row">
                    <label>
                      Visibility
                      <select
                        value={o.privacy || ''}
                        onChange={(e) =>
                          opt(d.key, { privacy: e.target.value })
                        }
                      >
                        <option value="">Choose visibility</option>
                        {['private', 'unlisted', 'public'].map((v) => (
                          <option key={v}>{v}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Audience
                      <select
                        value={
                          o.made_for_kids === undefined
                            ? ''
                            : String(o.made_for_kids)
                        }
                        onChange={(e) =>
                          opt(d.key, {
                            made_for_kids:
                              e.target.value === ''
                                ? undefined
                                : e.target.value === 'true',
                          })
                        }
                      >
                        <option value="">Choose audience</option>
                        <option value="true">Made for kids</option>
                        <option value="false">Not made for kids</option>
                      </select>
                    </label>
                  </div>
                )}
                {d.platform === 'reddit' && (
                  <RedditOptions
                    destination={d}
                    value={o}
                    onChange={(v) => opt(d.key, v)}
                  />
                )}
                {d.platform === 'tiktok' && (
                  <label>
                    Delivery mode
                    <select
                      value={o.tiktok_mode || ''}
                      onChange={(e) =>
                        opt(d.key, { tiktok_mode: e.target.value })
                      }
                    >
                      <option value="">Choose a mode</option>
                      <option value="inbox">
                        Send to TikTok inbox to finish
                      </option>
                      {d.connector === 'postiz' && (
                        <option value="review">
                          Create draft for review in Postiz
                        </option>
                      )}
                    </select>
                  </label>
                )}
                {d.platform.startsWith('instagram') && (
                  <label>
                    Invite Instagram collaborators (optional, comma separated)
                    <input
                      value={(o.collaborators || []).join(',')}
                      onChange={(e) =>
                        opt(d.key, { collaborators: e.target.value.split(',') })
                      }
                    />
                  </label>
                )}
              </div>
              <button
                className="btn btn-ghost"
                disabled={!draft.ids.length}
                onClick={() =>
                  update((v) => ({
                    ...v,
                    assignments: {
                      ...v.assignments,
                      ...Object.fromEntries(
                        v.ids.map((id) => [
                          id,
                          [...new Set([...(v.assignments[id] || []), d.key])],
                        ]),
                      ),
                    },
                  }))
                }
              >
                Select for all clips
              </button>
            </div>
          )
        })}
      </section>
      {draft.ids.map((id, i) => {
        const c = clips[id],
          picked = draft.assignments[id] || [],
          credits = draft.artists[id] ?? team.map((a) => a.id)
        return (
          <section className="ac-panel ac-form" key={id}>
            <div className="studio-item">
              <h2>
                {i + 1}. {c?.title || 'Missing clip'}
              </h2>
              <div className="ac-toolbar">
                <button
                  className="btn btn-ghost"
                  disabled={!i}
                  onClick={() => move(i, i - 1)}
                >
                  Move up
                </button>
                <button
                  className="btn btn-ghost"
                  disabled={i === draft.ids.length - 1}
                  onClick={() => move(i, i + 1)}
                >
                  Move down
                </button>
                <button
                  className="btn btn-quiet"
                  onClick={() =>
                    field(
                      'ids',
                      draft.ids.filter((x) => x !== id),
                    )
                  }
                >
                  Remove
                </button>
              </div>
            </div>
            {c && (
              <>
                <label>
                  Video version
                  <select
                    value={draft.exports[id]}
                    onChange={(e) =>
                      field('exports', {
                        ...draft.exports,
                        [id]: e.target.value,
                      })
                    }
                  >
                    {!currentVersions(c).some(
                      (v) => v.id === draft.exports[id],
                    ) && (
                      <option value={draft.exports[id]}>
                        Choose a current export
                      </option>
                    )}
                    {currentVersions(c).map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.intro_name || 'Master'}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Title
                  <input
                    value={meta(c).title}
                    maxLength={100}
                    onChange={(e) => editMeta(c, { title: e.target.value })}
                  />
                </label>
                <label>
                  Description
                  <textarea
                    value={meta(c).description}
                    onChange={(e) =>
                      editMeta(c, { description: e.target.value })
                    }
                  />
                </label>
                <label>
                  Clip hashtags
                  <input
                    value={meta(c).hashtags}
                    onChange={(e) => editMeta(c, { hashtags: e.target.value })}
                  />
                </label>
                <label>
                  YouTube search tags
                  <input
                    value={meta(c).tags.join(',')}
                    onChange={(e) =>
                      editMeta(c, { tags: e.target.value.split(',') })
                    }
                  />
                </label>
                <fieldset>
                  <legend>Artist credits</legend>
                  <div className="studio-choices">
                    {team.map((p) => (
                      <label key={p.id}>
                        <input
                          type="checkbox"
                          checked={credits.includes(p.id)}
                          onChange={() =>
                            field('artists', {
                              ...draft.artists,
                              [id]: toggle(credits, p.id),
                            })
                          }
                        />
                        {p.name}
                      </label>
                    ))}
                  </div>
                </fieldset>
                {brief?.approval && picked.length > 0 && (
                  <fieldset>
                    <legend>Marketplace draft approvals</legend>
                    <p>
                      Open the campaign and obtain approval for this export on
                      each selected publishing account.
                    </p>
                    <div className="studio-choices">
                      {destinations
                        .filter(
                          (d) =>
                            picked.includes(d.key) &&
                            !['drive', 'dropbox'].includes(d.platform),
                        )
                        .map((d) => {
                          const key = [brief.id, draft.exports[id], d.key].join(
                            '/',
                          )
                          return (
                            <label key={d.key}>
                              <input
                                type="checkbox"
                                checked={(
                                  draft.reward_approvals || []
                                ).includes(key)}
                                onChange={() =>
                                  field(
                                    'reward_approvals',
                                    toggle(draft.reward_approvals || [], key),
                                  )
                                }
                              />
                              Approved for {names[d.platform]} · {d.label}
                            </label>
                          )
                        })}
                    </div>
                  </fieldset>
                )}
                <GuestCredits
                  guests={draft.guests?.[id] || []}
                  onChange={(value) =>
                    field('guests', { ...draft.guests, [id]: value })
                  }
                />
                <fieldset>
                  <legend>Publish or archive to</legend>
                  <div className="studio-choices">
                    {destinations.map((d) => (
                      <label key={d.key}>
                        <input
                          type="checkbox"
                          checked={picked.includes(d.key)}
                          onChange={() =>
                            field('assignments', {
                              ...draft.assignments,
                              [id]: toggle(picked, d.key),
                            })
                          }
                        />
                        {names[d.platform]} · {d.label}
                      </label>
                    ))}
                  </div>
                </fieldset>
                <button
                  className="btn btn-ghost"
                  disabled={busy}
                  onClick={() => void run(() => generate([id]))}
                >
                  {copyProvider === 'ollama'
                    ? 'Generate copy locally'
                    : 'Generate copy with API'}
                </button>
              </>
            )}
          </section>
        )
      })}
      <div className="ac-toolbar">
        <button
          className="btn btn-ghost"
          disabled={busy || !draft.ids.length}
          onClick={() => void run(() => generate(draft.ids))}
        >
          Generate copy for all
        </button>
        <button
          className="btn btn-ghost"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              await save()
              setNotice('Draft saved for ' + profile.name)
            })
          }
        >
          Save draft
        </button>
        <small role="status">{saveState}</small>
      </div>
      {invalid && (
        <p className="ac-inline-error">
          Choose an up-to-date export for every clip.
        </p>
      )}
      <div className="release-actions">
        <div className="ac-toolbar">
          <button
            className="btn btn-primary"
            disabled={busy || !draft.ids.length || invalid}
            onClick={() => void run(() => reviewRelease(true))}
          >
            Post now…
          </button>
          <button
            className="btn btn-ghost"
            disabled={busy || !draft.ids.length || invalid || !draft.first}
            onClick={() => void run(() => reviewRelease(false))}
          >
            Preview schedule
          </button>
        </div>
      </div>
      {preview && (
        <section className="ac-panel ac-form">
          <h2>Review {preview.deliveries.length} deliveries</h2>
          {!!preview.duplicates?.length && <div className="receipt-card"><strong>Possible duplicates in this release</strong>{preview.duplicates.map(p=><p key={p.key}>{p.a.title} · {p.b.title} · {p.evidence}</p>)}<Link to="/library?view=duplicates">Review matches in the clip library</Link></div>}
          {preview.deliveries.map((r, i) => (
            <article className="delivery-review" key={i}>
              <strong>
                {names[r.platform]} · {r.label}
              </strong>
              <small>{localTime(r.due, draft.timezone)}</small>
              <b>{r.metadata.title}</b>
              <p style={{ whiteSpace: 'pre-line' }}>{r.metadata.description}</p>
              {r.metadata.tags.length > 0 && (
                <small>Tags · {r.metadata.tags.join(', ')}</small>
              )}
            </article>
          ))}
          <div className="ac-toolbar">
            <button
              className="btn btn-primary"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  const r = await request<{ added: number }>(
                    path + '/schedule',
                    'POST',
                    { draft: reviewSnapshot.current, digest: preview.digest },
                  )
                  setPreview(null)
                  setNotice(r.added + ' new deliveries scheduled')
                  await refreshHistory()
                })
              }
            >
              {reviewSnapshot.current?.immediate
                ? 'Confirm post now'
                : 'Confirm schedule'}
            </button>
            <button
              className="btn btn-ghost"
              onClick={() => {
                const url = URL.createObjectURL(
                  new Blob([JSON.stringify(preview, null, 2)], {
                    type: 'application/json',
                  }),
                )
                const a = document.createElement('a')
                a.href = url
                a.download = 'autoclip-release-plan.json'
                a.click()
                setTimeout(() => URL.revokeObjectURL(url), 1000)
              }}
            >
              Download plan
            </button>
          </div>
        </section>
      )}
      <section className="ac-panel ac-form">
        <h2>Delivery history</h2>
        {!history.length && <p>No deliveries scheduled for this profile.</p>}
        {history.map((h) => (
          <div key={h.id} className="studio-destination">
            <b>{h.title}</b>
            <span>
              {names[h.platform]} · {h.label} ·{' '}
              {localTime(h.due, draft.timezone)}
            </span>
            <strong>{h.status.replaceAll('_', ' ')}</strong>
            {h.detail && <p>{h.detail}</p>}
            {h.platform === 'tiktok' && h.caption && (
              <button
                className="btn btn-ghost"
                onClick={() =>
                  void run(async () => {
                    await navigator.clipboard.writeText(h.caption || '')
                    setNotice('TikTok caption copied')
                  })
                }
              >
                Copy prepared caption
              </button>
            )}
            {h.url?.startsWith('https://') && (
              <a href={h.url} target="_blank" rel="noreferrer">
                Open on platform
              </a>
            )}
            {h.status === 'approval_hold' && <div className="ac-toolbar"><Link to="/rewards">Review campaign approval</Link><button className="btn btn-ghost" disabled={busy} onClick={()=>void run(async()=>{await request(path+'/deliveries/'+h.id+'/release','POST');await refreshHistory()})}>Release approved delivery</button></div>}
            {['queued','approval_hold'].includes(h.status) && (
              <button
                className="btn btn-quiet"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await request(
                      path + '/deliveries/' + h.id + '/cancel',
                      'POST',
                    )
                    await refreshHistory()
                  })
                }
              >
                Cancel delivery
              </button>
            )}
            {h.remote_id &&
              (h.connector === 'postiz' ||
                (h.connector === 'direct' &&
                  ['facebook', 'tiktok'].includes(h.platform))) && (
                <button
                  className="btn btn-ghost"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await request(
                        path + '/deliveries/' + h.id + '/refresh',
                        'POST',
                      )
                      await refreshHistory()
                    })
                  }
                >
                  Check receipt
                </button>
              )}
            {h.platform === 'youtube' &&
              h.remote_id &&
              h.detail &&
              /cover|thumbnail/i.test(h.detail) &&
              !h.detail.includes('applied') && (
                <button
                  className="btn btn-ghost"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await request(
                        path + '/deliveries/' + h.id + '/cover',
                        'POST',
                      )
                      await refreshHistory()
                    })
                  }
                >
                  Retry cover only
                </button>
              )}
          </div>
        ))}
      </section>
    </div>
  )
}

function GuestCredits({
  guests,
  onChange,
}: {
  guests: Guest[]
  onChange: (value: Guest[]) => void
}) {
  const [name, setName] = useState('')
  const [handles, setHandles] = useState<Record<string, string>>({})
  const add = () => {
    if (!name.trim()) return
    onChange([...guests, { name: name.trim(), handles, hashtags: '' }])
    setName('')
    setHandles({})
  }
  return (
    <details>
      <summary>
        Guest credits for this clip
        {guests.length ? ' (' + guests.length + ')' : ''}
      </summary>
      {guests.map((g, i) => (
        <div className="studio-item" key={i}>
          <span>{g.name}</span>
          <button
            className="btn btn-quiet"
            onClick={() => onChange(guests.filter((_, j) => j !== i))}
          >
            Remove guest
          </button>
        </div>
      ))}
      <label>
        Guest artist
        <input
          value={name}
          maxLength={100}
          onChange={(e) => setName(e.target.value)}
          placeholder="Artist name"
        />
      </label>
      <div className="studio-handles">
        {artistPlatforms.map((k) => (
          <label key={k}>
            {names[k]} handle
            <input
              value={handles[k] || ''}
              onChange={(e) => setHandles({ ...handles, [k]: e.target.value })}
            />
          </label>
        ))}
      </div>
      <button className="btn btn-ghost" disabled={!name.trim()} onClick={add}>
        Add guest credit
      </button>
    </details>
  )
}
