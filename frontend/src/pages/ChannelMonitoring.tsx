import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Campaign } from './Rewards'
import {
  channelPath,
  ChannelLookup,
  type SavedChannel,
} from '../components/ChannelBrowser'
import { request, names, useStudio, type Destination } from '../studio'

type Options = Record<string, Record<string, string | boolean | string[]>>
type Policy = {
  enabled: boolean
  highlight_mode: 'speech' | 'visual'
  captions_enabled: boolean | null
  channels: string[]
  history: boolean
  scan_minutes: number
  source_limit: number
  cadence: 'arrivals' | 'hourly' | 'times'
  clip_times: string[]
  clips_per_source: number
  vault_target: number
  timezone: string
  publish: boolean
  release_times: string[]
  destinations: string[]
  options: Options
  archive: string
  hashtags: string
  reward_id: string
}
type Status = {
  policy: Policy
  vault: number
  available: number
  sources: number
  detail: string
  next_scan: number
  failures: {
    video_id: string
    title: string
    detail: string
    error: string
    job_id: string
    state: string
  }[]
  releases: {
    due: string
    state: string
    detail: string
    title: string
    kind: string
  }[]
}
const times = (text: string) =>
  text
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean)
const toggle = (items: string[], key: string) =>
  items.includes(key) ? items.filter((x) => x !== key) : [...items, key]

export function ChannelMonitoring() {
  const { profile } = useStudio()
  return profile ? (
    <Monitor key={profile.id} pid={profile.id} name={profile.name} />
  ) : null
}

function Monitor({ pid, name }: { pid: string; name: string }) {
  const base = channelPath(pid)
  const [policy, setPolicy] = useState<Policy>()
  const [status, setStatus] = useState<Status>()
  const [campaigns, setCampaigns] = useState<Campaign[]>([])
  const [channels, setChannels] = useState<SavedChannel[]>([])
  const [destinations, setDestinations] = useState<Destination[]>([])
  const [clipTimes, setClipTimes] = useState('')
  const [releaseTimes, setReleaseTimes] = useState('')
  const [issue, setIssue] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  function change<K extends keyof Policy>(key: K, value: Policy[K]) {
    setPolicy((prev) => (prev ? { ...prev, [key]: value } : prev))
    setMessage('')
  }
  useEffect(() => {
    let active = true
    void Promise.all([
      request<Status>(base + '/monitor'),
      request<SavedChannel[]>(base + '/saved'),
      request<Destination[]>('/api/studio/profiles/' + pid + '/destinations'),
      request<Campaign[]>('/api/studio/profiles/' + pid + '/rewards/campaigns'),
    ])
      .then(([s, c, d, briefs]) => {
        if (active) {
          setCampaigns(briefs)
          setStatus(s)
          setPolicy(s.policy)
          setChannels(c)
          setDestinations(d)
          setClipTimes(s.policy.clip_times.join(', '))
          setReleaseTimes(s.policy.release_times.join(', '))
        }
      })
      .catch((e) => {
        if (active) setIssue(e.message)
      })
    const timer = window.setInterval(() => {
      void request<Status>(base + '/monitor')
        .then((s) => {
          if (active) setStatus(s)
        })
        .catch((e) => {
          if (active) setIssue(e.message)
        })
    }, 15000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [base, pid])
  async function action(fn: () => Promise<void>) {
    setBusy(true)
    setIssue('')
    setMessage('')
    try {
      await fn()
    } catch (e) {
      setIssue((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  function save() {
    if (!policy) return
    void action(async () => {
      const s = await request<Status>(base + '/monitor', 'PUT', {
        ...policy,
        clip_times: times(clipTimes),
        release_times: times(releaseTimes),
      })
      setPolicy(s.policy)
      setStatus(s)
      setMessage(
        s.policy.enabled
          ? 'Monitoring settings saved.'
          : 'Monitor paused. Previously scheduled deliveries are still in Upload queue.',
      )
    })
  }
  function option(key: string, field: string, value: string | boolean) {
    if (policy)
      change('options', {
        ...policy.options,
        [key]: { ...policy.options[key], [field]: value },
      })
  }
  const cloud = destinations.filter((d) =>
    ['drive', 'dropbox'].includes(d.platform),
  )
  return (
    <div className="ac-page yt-monitor">
      <header>
        <h1>Channel monitoring</h1>
        <p>
          Build a clip vault for {name} while AutoClip is open and this computer
          is awake.
        </p>
      </header>
      {issue && <p role="alert">{issue}</p>}
      {!policy || !status ? (
        <p>Loading monitor…</p>
      ) : (
        <>
          <section className="ac-panel">
            <h2>Source channels</h2>
            {channels.length === 0 && (
              <p>Save a YouTube channel to start choosing sources.</p>
            )}
            {channels.map((c) => (
              <div key={c.id} className="yt-channel-row">
                <label className="yt-check">
                  <input
                    type="checkbox"
                    checked={policy.channels.includes(c.id)}
                    onChange={() =>
                      change('channels', toggle(policy.channels, c.id))
                    }
                  />
                  {c.title}
                </label>
                <button
                  className="btn btn-ghost"
                  disabled={busy || status.policy.channels.includes(c.id)}
                  title={
                    status.policy.channels.includes(c.id)
                      ? 'Deselect and save this source before removing it.'
                      : 'Remove saved channel'
                  }
                  onClick={() =>
                    void action(async () => {
                      await request(base + '/saved/' + c.id, 'DELETE')
                      setChannels((rows) => rows.filter((x) => x.id !== c.id))
                      change(
                        'channels',
                        policy.channels.filter((x) => x !== c.id),
                      )
                    })
                  }
                >
                  Remove
                </button>
              </div>
            ))}
            <button
              className="btn btn-ghost"
              onClick={() => setAdding(!adding)}
            >
              {adding ? 'Close channel lookup' : 'Add a YouTube page'}
            </button>
            {adding && (
              <ChannelLookup
                pid={pid}
                onSaved={(c) => {
                  setChannels((rows) => [
                    ...rows.filter((x) => x.id !== c.id),
                    c,
                  ])
                  change('channels', [...new Set([...policy.channels, c.id])])
                  setAdding(false)
                }}
              />
            )}
            <label className="yt-check">
              <input
                type="checkbox"
                checked={policy.history}
                onChange={(e) => change('history', e.target.checked)}
              />
              Use older uploads to fill the vault
            </label>
          </section>
          <section className="ac-panel">
            <h2>Clip production</h2>
            <div className="yt-monitor-grid">
              <label>
                Find highlights by
                <select className="field" value={policy.highlight_mode} onChange={e => setPolicy({
                  ...policy, highlight_mode: e.target.value as Policy['highlight_mode'],
                  captions_enabled: e.target.value === 'visual' ? false : null,
                })}>
                  <option value="speech">Dialogue and transcript</option>
                  <option value="visual">Visual action and scene changes</option>
                </select>
              </label>
              <label>
                Captions on exports
                <select className="field" value={policy.captions_enabled === null ? 'default' : String(policy.captions_enabled)}
                  onChange={e => change('captions_enabled', e.target.value === 'default' ? null : e.target.value === 'true')}>
                  <option value="default">Use default style</option>
                  <option value="true">On</option><option value="false">Off</option>
                </select>
              </label>
              <label>
                Check channels every (minutes)
                <input
                  className="field"
                  type="number"
                  min="1"
                  max="1440"
                  value={policy.scan_minutes}
                  onChange={(e) =>
                    change('scan_minutes', Number(e.target.value))
                  }
                />
              </label>
              <label>
                Source videos per day
                <input
                  className="field"
                  type="number"
                  min="1"
                  max="200"
                  value={policy.source_limit}
                  onChange={(e) =>
                    change('source_limit', Number(e.target.value))
                  }
                />
              </label>
              <label>
                Maximum clips per video
                <input
                  className="field"
                  type="number"
                  min="1"
                  max="50"
                  value={policy.clips_per_source}
                  onChange={(e) =>
                    change('clips_per_source', Number(e.target.value))
                  }
                />
              </label>
              <label>
                Unpublished clips to keep
                <input
                  className="field"
                  type="number"
                  min="1"
                  max="2000"
                  value={policy.vault_target}
                  onChange={(e) =>
                    change('vault_target', Number(e.target.value))
                  }
                />
              </label>
              <label>
                Start a project
                <select
                  className="field"
                  value={policy.cadence}
                  onChange={(e) =>
                    change('cadence', e.target.value as Policy['cadence'])
                  }
                >
                  <option value="arrivals">When a video is available</option>
                  <option value="hourly">Once an hour</option>
                  <option value="times">At selected times</option>
                </select>
              </label>
              {policy.cadence === 'times' && (
                <label>
                  Clip times, separated by commas
                  <input
                    className="field"
                    value={clipTimes}
                    placeholder="07:00, 13:00"
                    onChange={(e) => setClipTimes(e.target.value)}
                  />
                </label>
              )}
              <label>
                Time zone
                <input
                  className="field"
                  value={policy.timezone}
                  onChange={(e) => change('timezone', e.target.value)}
                />
              </label>
              <label>
                Store finished clips
                <select
                  className="field"
                  value={policy.archive}
                  onChange={(e) => change('archive', e.target.value)}
                >
                  <option value="">This computer</option>
                  {cloud.map((d) => (
                    <option key={d.key} value={d.key}>
                      Computer and {names[d.platform] || d.platform} · {d.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <Link to="/settings">Manage local model or API provider</Link>
          </section>
          <section className="ac-panel">
            <h2>Scheduled releases</h2>
            <label className="yt-check">
              <input
                type="checkbox"
                checked={policy.publish}
                onChange={(e) => change('publish', e.target.checked)}
              />
              Automatically schedule finished clips to selected accounts
            </label>
            {policy.publish && (
              <>
                <div className="yt-monitor-grid">
                  <label>
                    Posting times, separated by commas
                    <input
                      className="field"
                      value={releaseTimes}
                      placeholder="07:00, 10:00, 13:00"
                      onChange={(e) => setReleaseTimes(e.target.value)}
                    />
                  </label>
                  <label>
                    Campaign hashtags
                    <input
                      className="field"
                      value={policy.hashtags}
                      onChange={(e) => change('hashtags', e.target.value)}
                      maxLength={500}
                    />
                  </label>
                </div>
                {destinations
                  .filter((d) => !cloud.includes(d))
                  .map((d) => (
                    <div key={d.key} className="yt-monitor-dest">
                      <label className="yt-check">
                        <input
                          type="checkbox"
                          checked={policy.destinations.includes(d.key)}
                          onChange={() =>
                            change(
                              'destinations',
                              toggle(policy.destinations, d.key),
                            )
                          }
                        />
                        {names[d.platform] || d.platform} · {d.label}
                      </label>
                      {policy.destinations.includes(d.key) &&
                        d.platform === 'youtube' && (
                          <div className="yt-monitor-grid">
                            <label>
                              Visibility
                              <select
                                className="field"
                                value={String(
                                  policy.options[d.key]?.privacy ?? '',
                                )}
                                onChange={(e) =>
                                  option(d.key, 'privacy', e.target.value)
                                }
                              >
                                <option value="">Choose visibility</option>
                                {['private', 'unlisted', 'public'].map((v) => (
                                  <option key={v} value={v}>
                                    {v}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <label>
                              Audience
                              <select
                                className="field"
                                value={String(
                                  policy.options[d.key]?.made_for_kids ?? '',
                                )}
                                onChange={(e) =>
                                  option(
                                    d.key,
                                    'made_for_kids',
                                    e.target.value === ''
                                      ? ''
                                      : e.target.value === 'true',
                                  )
                                }
                              >
                                <option value="">Choose audience</option>
                                <option value="true">Made for kids</option>
                                <option value="false">Not made for kids</option>
                              </select>
                            </label>
                          </div>
                        )}
                      {policy.destinations.includes(d.key) &&
                        d.platform === 'tiktok' && (
                          <label>
                            TikTok delivery
                            <select
                              className="field"
                              value={String(
                                policy.options[d.key]?.tiktok_mode ?? '',
                              )}
                              onChange={(e) =>
                                option(d.key, 'tiktok_mode', e.target.value)
                              }
                            >
                              <option value="">Choose mode</option>
                              <option value="inbox">Creator inbox</option>
                              <option value="review">Draft review</option>
                            </select>
                          </label>
                        )}
                      {policy.destinations.includes(d.key) &&
                        d.platform === 'reddit' && (
                          <label>
                            Subreddit
                            <input
                              className="field"
                              value={String(
                                policy.options[d.key]?.subreddit ?? '',
                              )}
                              onChange={(e) =>
                                option(d.key, 'subreddit', e.target.value)
                              }
                            />
                          </label>
                        )}
                    </div>
                  ))}
                <div className="yt-actions">
                  <button
                    className="btn btn-ghost"
                    disabled={busy}
                    onClick={() =>
                      void action(async () => {
                        const d = await request<
                          Pick<Policy, 'options' | 'hashtags' | 'reward_id'>
                        >(
                          '/api/publishing-draft?profile_id=' +
                            encodeURIComponent(pid),
                        )
                        setPolicy((p) =>
                          p
                            ? {
                                ...p,
                                options: d.options,
                                hashtags: d.hashtags,
                                reward_id: d.reward_id || '',
                              }
                            : p,
                        )
                        setMessage(
                          'Loaded account options, hashtags and campaign from the saved Upload queue draft.',
                        )
                      })
                    }
                  >
                    Use saved upload options
                  </button>
                  <Link to="/profiles">Connect accounts</Link>
                </div>
                <label>
                  Clipping reward campaign
                  <select
                    className="field"
                    value={policy.reward_id}
                    onChange={(e) => change('reward_id', e.target.value)}
                  >
                    <option value="">Independent release</option>
                    {campaigns.map((c) => (
                      <option key={c.id} value={c.id} disabled={c.approval}>
                        {c.name}
                        {c.approval ? ' · Requires individual approval' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <Link to="/rewards">
                  Manage campaigns and submit published links
                </Link>
              </>
            )}
          </section>
          <section className="ac-panel">
            <label className="yt-check">
              <input
                type="checkbox"
                checked={policy.enabled}
                onChange={(e) => change('enabled', e.target.checked)}
              />
              Enable monitoring for {name}
            </label>
            <p>
              Scheduled deliveries can be reviewed or cancelled in{' '}
              <Link to="/upload">Upload queue</Link>.
            </p>
            <div className="yt-actions">
              <button
                className="btn btn-primary"
                disabled={busy}
                onClick={save}
              >
                Save monitor
              </button>
              <button
                className="btn btn-ghost"
                disabled={busy || !status.policy.enabled}
                onClick={() =>
                  void action(async () => {
                    await request(base + '/monitor/scan', 'POST')
                    setMessage('Channel check queued.')
                  })
                }
              >
                Check now
              </button>
            </div>
            {message && <p role="status">{message}</p>}
          </section>
          <section className="ac-panel">
            <h2>Vault and activity</h2>
            <p>
              {status.vault} unpublished clips · {status.available} ready to
              schedule · {status.sources} source videos waiting
            </p>
            {status.detail && <p role="alert">{status.detail}</p>}
            {status.failures.map((f) => (
              <div key={f.video_id}>
                <strong>{f.title}</strong>
                <p>{f.detail || f.error}</p>
                {f.state === 'failed' ? (
                  <button
                    className="btn btn-ghost"
                    disabled={busy}
                    onClick={() =>
                      void action(async () => {
                        setStatus(
                          await request<Status>(
                            base + '/monitor/retry/' + f.video_id,
                            'POST',
                          ),
                        )
                      })
                    }
                  >
                    Retry source import
                  </button>
                ) : (
                  <Link to={'/jobs/' + f.job_id}>Open failed project</Link>
                )}
              </div>
            ))}
            <ul>
              {status.releases.map((r) => (
                <li key={r.due + r.title + r.kind}>
                  <strong>{r.title}</strong> · {r.kind} ·{' '}
                  {new Date(r.due).toLocaleString(undefined, {
                    timeZone: status.policy.timezone,
                  })}{' '}
                  · {r.state}
                  {r.detail && <p>{r.detail}</p>}
                </li>
              ))}
            </ul>
            {status.releases.some((r) => r.state === 'missed') && (
              <div className="ac-form">
                <p>Missed automatic posts stay on hold. Replanning places their unsent destinations into the next available release times.</p>
                <button className="btn btn-ghost" disabled={busy} onClick={() => void action(async () => {
                  const result = await request<Status & {replanned:number}>(base + '/monitor/replan-missed', 'POST')
                  setStatus(result)
                  setMessage(result.replanned ? 'Replanned ' + result.replanned + ' missed releases.' : 'No releases scheduled. Check each release for details.')
                })}>Replan missed releases</button>
              </div>
            )}
            {status.releases.some((r) => r.state === 'blocked') && (
              <button
                className="btn btn-ghost"
                disabled={busy}
                onClick={() =>
                  void action(async () => {
                    setStatus(
                      await request<Status>(base + '/monitor/replan', 'POST'),
                    )
                    setMessage('Blocked clips returned to planning.')
                  })
                }
              >
                Replan blocked clips
              </button>
            )}
          </section>
        </>
      )}
    </div>
  )
}
