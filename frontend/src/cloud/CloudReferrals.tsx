import { useEffect, useState, type FormEvent } from 'react'
import { useCloudSession, cloudDatabase } from './CloudData'
import { call, configured } from './client'

type Counts = { signups: number; qualified: number; bonuses: number }
const referralUrl = (code: string) => new URL('/?ref=' + encodeURIComponent(code) + '#/new', location.origin).toString()

export function CloudReferralsPage() {
  const session = useCloudSession()
  const db = cloudDatabase()
  const [code, setCode] = useState('')
  const [stats, setStats] = useState<Counts>({ signups: 0, qualified: 0, bonuses: 0 })
  const [loading, setLoading] = useState(true)
  const [emails, setEmails] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    async function load() {
      let { data, error } = await db.from('autoclip_referral_codes').select('code')
        .eq('user_id', session.user.id).maybeSingle()
      if (!data && !error) {
        const created = await db.from('autoclip_referral_codes')
          .insert({ user_id: session.user.id }).select('code').single()
        if (created.error) {
          // Two browser tabs can try to create the one allowed code together.
          const again = await db.from('autoclip_referral_codes').select('code')
            .eq('user_id', session.user.id).single()
          data = again.data; error = again.error
        } else data = created.data
      }
      if (!live) return
      if (error) setError(error.message)
      else setCode(data?.code || '')
      const tally = await db.rpc('autoclip_referral_stats')
      if (live && tally.data) setStats(tally.data as Counts)
      if (live) setLoading(false)
    }
    void load().catch(e => { if (live) { setError(String(e)); setLoading(false) } })
    return () => { live = false }
  }, [db, session.user.id])
  const url = code ? referralUrl(code) : ''
  async function copy() {
    setNotice(''); setError('')
    try { await navigator.clipboard.writeText(url); setNotice('Referral link copied.') }
    catch { setNotice('Select and copy your referral link from the field above.') }
  }
  async function send(e: FormEvent) {
    e.preventDefault(); setError(''); setNotice('')
    if (!url) return
    const recipients = Array.from(new Set(emails.split(/[\s,;]+/).map(v => v.trim().toLowerCase()).filter(Boolean)))
    if (!recipients.length || recipients.length > 5 || recipients.some(v => !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v))) {
      setError('Enter 1–5 valid email addresses, separated by commas.'); return
    }
    if (!configured) {
      const draft = 'mailto:?bcc=' + encodeURIComponent(recipients.join(',')) +
        '&subject=' + encodeURIComponent('Try AutoClip with me') +
        '&body=' + encodeURIComponent('I thought you might enjoy AutoClip for creating short clips and managing channels.\n\nJoin with my link:\n' + url)
      window.location.href = draft
      setNotice('An email draft has been opened. Your email app will send it when you choose Send.')
      return
    }
    setBusy(true)
    try {
      const result = await call<{ sent: number }>(session, '/v1/referrals/invite', 'POST', { emails: recipients })
      setNotice('Invitation email' + (result.sent === 1 ? ' was' : 's were') + ' sent (' + result.sent + ').')
      setEmails('')
    } catch (err) {
      setError((err instanceof Error ? err.message : String(err)) + ' You can still copy the referral link and share it directly.')
    } finally { setBusy(false) }
  }
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Refer a friend</h1><p>Invite another creator and earn bonus processing credits when they become a paying member.</p></div></header>
    <div className="ac-summary-grid">
      <div className="ac-metric"><small>Friends signed up</small><strong>{stats.signups}</strong></div>
      <div className="ac-metric"><small>Qualified paid referrals</small><strong>{stats.qualified}</strong></div>
      <div className="ac-metric"><small>Rewards issued</small><strong>{stats.bonuses}</strong></div>
    </div>
    <section className="ac-panel ac-form">
      <h2>Your personal referral link</h2><p>Share this URL. New signups are tracked to your account automatically, without needing to enter a code at checkout.</p>
      <div className="ac-inline-form">
        <input aria-label="Referral URL" readOnly value={loading ? 'Generating your link…' : url} onFocus={e => e.currentTarget.select()}/>
        <button className="btn btn-primary" disabled={!url} onClick={() => void copy()}>Copy link</button>
      </div>
      <p className="ac-muted">Rewards are issued only after a referred account's first verified paid subscription invoice, never for clicks, duplicate signups, or self-referrals. The bonus amount is set by the billing operator.</p>
    </section>
    <section className="ac-panel ac-form">
      <h2>Invite by email</h2>
      <form onSubmit={e => { void send(e) }}>
        <label htmlFor="referral-emails">Friend's email addresses (up to five at a time)</label>
        <div className="ac-inline-form">
          <input id="referral-emails" type="text" autoComplete="off" placeholder="friend@example.com, another@example.com"
            value={emails} onChange={e => setEmails(e.target.value)} maxLength={500}/>
          <button className="btn btn-primary" type="submit" disabled={!code || !emails.trim() || busy}>{busy ? 'Sending…' : configured ? 'Send invitations' : 'Open email draft'}</button>
        </div>
      </form>
      <p className="ac-muted">Automatic delivery requires a verified transactional-email sender. Until then, your own email app opens a prefilled invitation with your link.</p>
      {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
    </section>
  </div>
}
