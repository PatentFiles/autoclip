import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { CampaignApplication } from '../components/CampaignApplication'
import { PublicationClock, NotificationControl, type Deadline } from '../components/CampaignAlerts'
import { names, request, useStudio } from '../studio'

export type Campaign = {
  id: string
  name: string
  url: string
  market: string
  platforms: string[]
  approval: boolean
}
type Receipt = {
  id: string
  title: string
  name: string
  market: string
  platform: string
  label: string
  campaign_url: string
  post_url: string
  recorded_at: string | null
  status: string
}
const markets = {
  'Content Rewards': {
    url: 'https://contentrewards.com/c/discover',
    platforms: ['youtube', 'instagram', 'tiktok', 'x', 'facebook'],
  },
  Clipster: {
    url: 'https://app.clipster.gg',
    platforms: ['youtube', 'instagram', 'tiktok', 'x'],
  },
}
export function Rewards() {
  const { profile, error } = useStudio()
  return profile ? (
    <Campaigns key={profile.id} pid={profile.id} name={profile.name} />
  ) : (
    <p>{error || 'Loading profile…'}</p>
  )
}
function Campaigns({ pid, name }: { pid: string; name: string }) {
  const path = '/api/studio/profiles/' + pid + '/rewards'
  const [campaigns, setCampaigns] = useState<Campaign[]>([]),
    [posts, setPosts] = useState<Receipt[]>([])
  const [required,setRequired]=useState(false), [deadlines,setDeadlines]=useState<Deadline[]>([])
  const [market, setMarket] = useState<keyof typeof markets>('Content Rewards'),
    [title, setTitle] = useState(''),
    [url, setUrl] = useState('')
  const [platforms, setPlatforms] = useState<string[]>([]),
    [approval, setApproval] = useState(false),
    [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(''),
    [issue, setIssue] = useState(''),
    [links, setLinks] = useState<Record<string, string>>({})
  async function reload() {
    const [d, c, r] = await Promise.all([
      request<Deadline[]>(path+'/deadlines'),
      request<Campaign[]>(path + '/campaigns'),
      request<Receipt[]>(path + '/posts'),
    ])
    setCampaigns(c)
    setPosts(r)
    setDeadlines(d)
  }
  useEffect(() => {
    let active = true
    const poll = () =>
      Promise.all([
        request<Deadline[]>(path+'/deadlines'),
        request<Campaign[]>(path + '/campaigns'),
        request<Receipt[]>(path + '/posts'),
      ])
        .then(([d, c, r]) => {
          if (active) {
            setDeadlines(d)
            setCampaigns(c)
            setPosts(r)
          }
        })
        .catch((e) => {
          if (active) setIssue(e.message)
        })
    void poll()
    const timer = setInterval(poll, 15000)
    return () => {
      active = false
      clearInterval(timer)
    }
  }, [path])
  async function act(fn: () => Promise<void>) {
    setBusy(true)
    setIssue('')
    setMessage('')
    try {
      await fn()
    } catch (e) {
      setIssue(String(e instanceof Error ? e.message : e))
    } finally {
      setBusy(false)
    }
  }
  function pendingLinks(c: Campaign) {
    return [
      ...new Set(
        posts
          .filter(
            (p) => p.campaign_url === c.url && !p.recorded_at && p.post_url,
          )
          .map((p) => p.post_url),
      ),
    ]
  }
  function save(e: FormEvent) {
    e.preventDefault()
    void act(async () => {
      await request(path + '/campaigns', 'POST', {
        name: title,
        url,
        platforms,
        approval,
        application_required:required,
        market,
      })
      setTitle('')
      setUrl('')
      setPlatforms([])
      setRequired(false)
      setApproval(false)
      await reload()
      setMessage('Campaign saved.')
    })
  }
  return (
    <div className="studio-page">
      <header>
        <h1>Clipping campaigns</h1>
        <p>Keep briefs and submission receipts for {name}.</p>
      </header>
      {issue && (
        <p role="alert" className="ac-inline-error">
          {issue}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      <section className="ac-panel ac-form">
        <h2>Saved campaigns</h2>
        {campaigns.map((c) => (
          <article key={c.id} className="studio-item">
            <div>
              <strong>{c.name}</strong>
              <p>
                {c.market} · {c.platforms.map((p) => names[p]).join(', ')}
                {c.approval ? ' · Draft approval required' : ''}
              </p>
            </div>
            <a href={c.url} target="_blank" rel="noreferrer">
              Open brief
            </a>
            {c.market === 'Content Rewards' && pendingLinks(c).length > 0 && (
              <button
                className="btn btn-ghost"
                onClick={() =>
                  void act(async () => {
                    const group = pendingLinks(c)
                    await navigator.clipboard.writeText(group.join('\n'))
                    setMessage(
                      group.length + ' post links copied for this campaign.',
                    )
                  })
                }
              >
                Copy unrecorded post links ({pendingLinks(c).length})
              </button>
            )}
            <CampaignApplication path={path+'/campaigns/'+c.id} url={c.url}/>
          </article>
        ))}
        <p>
          {campaigns.length
            ? 'Choose a saved campaign when preparing a release.'
            : 'Save a campaign below, then choose it in the upload queue.'}{' '}
          <Link to="/upload">Open upload queue</Link>
        </p>
      </section>
      <form className="ac-panel ac-form" onSubmit={save}>
        <h2>Add a campaign</h2>
        <div className="ac-form-row">
          <label>
            Marketplace
            <select
              value={market}
              onChange={(e) => {
                setMarket(e.target.value as keyof typeof markets)
                setPlatforms([])
                setUrl('')
              }}
            >
              {Object.keys(markets).map((m) => (
                <option key={m}>{m}</option>
              ))}
            </select>
          </label>
          <label>
            Campaign name
            <input
              maxLength={140}
              required
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
        </div>
        <label>
          Campaign URL
          <input
            type="url"
            required
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder={
              market === 'Clipster'
                ? 'https://app.clipster.gg/…'
                : 'https://contentrewards.com/…'
            }
          />
        </label>
        <fieldset>
          <legend>Platforms the brief allows</legend>
          <div className="studio-choices">
            {markets[market].platforms.map((p) => (
              <label key={p}>
                <input
                  type="checkbox"
                  checked={platforms.includes(p)}
                  onChange={() =>
                    setPlatforms(
                      platforms.includes(p)
                        ? platforms.filter((x) => x !== p)
                        : [...platforms, p],
                    )
                  }
                />
                {names[p]}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="studio-check"><input type="checkbox" checked={required} onChange={e=>setRequired(e.target.checked)}/>This campaign requires an approved application for each publishing account</label>
        <label className="studio-check">
          <input
            type="checkbox"
            checked={approval}
            onChange={(e) => setApproval(e.target.checked)}
          />
          This campaign requires draft approval before posting
        </label>
        <div className="ac-toolbar">
          <button
            className="btn btn-primary"
            disabled={busy || !platforms.length}
          >
            Save campaign
          </button>
          <a href={markets[market].url} target="_blank" rel="noreferrer">
            Browse {market}
          </a>
        </div>
      </form>
      <section className="ac-panel ac-form">
        <h2>Submission receipts</h2>
        <div className="ac-toolbar"><NotificationControl/></div>
        <p>
          Connect the publishing account on the marketplace. Submit the public
          post there, then record it here. Content Rewards asks for links within
          30 minutes of publication. Clipster allows 24 hours.
        </p>
        {!posts.length && (
          <p>Deliveries linked to a campaign will appear here.</p>
        )}
        {posts.map((p) => {
          const link = links[p.id] ?? p.post_url
          return (
            <article key={p.id} className="receipt-card">
              <strong>{p.title}</strong>
              <p>
                {p.name} · {names[p.platform]} · {p.label} ·{' '}
                {p.status.replaceAll('_', ' ')}
              </p>
              {p.recorded_at ? (
                <p>
                  Submission recorded locally on{' '}
                  {new Date(p.recorded_at).toLocaleString()}.
                </p>
              ) : (
                !['queued', 'sending', 'cancelled', 'archived', 'approval_hold', 'missed_slot'].includes(
                  p.status,
                ) && (
                  <>
                    <label>
                      Public post URL
                      <input
                        type="url"
                        value={link}
                        onChange={(e) =>
                          setLinks({ ...links, [p.id]: e.target.value })
                        }
                      />
                    </label>
                    <PublicationClock path={path+'/posts/'+p.id+'/publication'} link={link} deadline={deadlines.find(d=>d.id===p.id)} reload={reload}/>
                    <div className="ac-toolbar">
                      <button
                        className="btn btn-ghost"
                        disabled={!link}
                        onClick={() =>
                          void act(async () => {
                            await navigator.clipboard.writeText(link)
                            setMessage('Post link copied.')
                          })
                        }
                      >
                        Copy link
                      </button>
                      <a href={p.campaign_url} target="_blank" rel="noreferrer">
                        Open campaign to submit
                      </a>
                      <button
                        className="btn btn-ghost"
                        disabled={busy || !link}
                        onClick={() =>
                          void act(async () => {
                            await request(
                              path + '/posts/' + p.id + '/submitted',
                              'POST',
                              { url: link },
                            )
                            await reload()
                            setMessage('Submission recorded locally.')
                          })
                        }
                      >
                        I submitted this post
                      </button>
                    </div>
                  </>
                )
              )}
            </article>
          )
        })}
      </section>
    </div>
  )
}
