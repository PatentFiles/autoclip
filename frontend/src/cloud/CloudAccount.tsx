import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Session } from '@supabase/supabase-js'
import { Icon } from '../components/Icon'
import { auth, call, configured, stripeRedirect, type Account } from './client'
import { useCloudSession } from './CloudData'
import './feature-pages.css'

export type CreditBalance = {
  tier: string
  credits_available: number
  credits_reserved: number
  paid_until: string | null
}

export function useCloudBalance(session: Session) {
  const [balance, setBalance] = useState<CreditBalance | null>(null)
  const refresh = useCallback(async () => {
    if (!auth) return
    const { data, error } = await auth.from('autoclip_accounts')
      .select('tier,credits_available,credits_reserved,paid_until')
      .eq('user_id', session.user.id).maybeSingle()
    if (error) throw error
    setBalance(data || { tier: 'free', credits_available: 0, credits_reserved: 0, paid_until: null })
  }, [session.user.id])
  useEffect(() => {
    void refresh().catch(() => setBalance(null))
    const handle = window.setInterval(() => { void refresh().catch(() => undefined) }, 45000)
    const onFocus = () => { void refresh().catch(() => undefined) }
    window.addEventListener('focus', onFocus)
    return () => { window.clearInterval(handle); window.removeEventListener('focus', onFocus) }
  }, [refresh])
  return { balance, refresh }
}

export function HeaderCredits() {
  const session = useCloudSession()
  const { balance } = useCloudBalance(session)
  return <Link to="/billing" className="cloud-action ac-credit-nav" title="View your credit balance and plans">
    <Icon name="bolt" />
    <span>{balance ? balance.credits_available.toLocaleString() + ' credits' : 'Credits'}</span>
  </Link>
}

type Offer = NonNullable<Account['offers']>[number]
const plans: Array<{ id: 'free'|'regular'|'pro'; name: string; suggested: string; summary: string; features: string[] }> = [
  { id: 'free', name: 'Free', suggested: '$0', summary: 'Explore the workspace and manage projects.', features: ['Project workspace', 'Manual review and editing', 'Connect supported accounts', 'No included GPU processing'] },
  { id: 'regular', name: 'Regular', suggested: '$12 / month', summary: 'For creators publishing consistently.', features: ['Company-funded processing credits', 'Personal AI provider keys', 'Storage and parallel renders', 'Channel tracking and notifications'] },
  { id: 'pro', name: 'Pro', suggested: '$25 / month', summary: 'For growing channels and production teams.', features: ['Larger monthly credit allowance', 'Higher storage and job limits', 'All Regular integrations', 'More room to scale'] },
]

export function CloudBillingPage() {
  const session = useCloudSession()
  const { balance, refresh: refreshBalance } = useCloudBalance(session)
  const [account, setAccount] = useState<Account | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(configured)
  const requests = useRef<Record<string, string>>({})
  const refresh = useCallback(async () => {
    if (!configured) return
    const data = await call<Account>(session, '/v1/account')
    setAccount(data)
    await refreshBalance()
  }, [session, refreshBalance])
  useEffect(() => {
    let active = true
    if (configured) {
      void call<Account>(session, '/v1/account')
        .then(result => { if (active) setAccount(result) })
        .catch(e => { if (active) setError(e instanceof Error ? e.message : 'Account service unavailable') })
        .finally(() => { if (active) setLoading(false) })
    }
    return () => { active = false }
  }, [session])
  async function purchase(product: string) {
    if (!configured || !account || busy) return
    setBusy(product); setError('')
    try {
      const data = await call<{ url: string }>(session,
        product === 'portal' ? '/v1/billing/portal' : '/v1/checkout', 'POST',
        product === 'portal' ? {} : { product, request_id: (requests.current[product] ??= crypto.randomUUID()) })
      stripeRedirect(data.url)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Checkout could not start')
      requests.current[product] = crypto.randomUUID()
    } finally { setBusy('') }
  }
  const currentTier = (account?.tier || balance?.tier || 'free')
  const available = account?.credits_available ?? balance?.credits_available
  const reserved = account?.credits_reserved ?? balance?.credits_reserved
  return <div className="studio-page ac-feature-page">
    <header className="ac-page-heading"><div><h1>Plans &amp; credits</h1><p>Choose a plan, monitor your processing balance, and manage billing.</p></div></header>
    <section className="ac-summary-grid" aria-label="Account balance">
      <div className="ac-metric"><small>Current plan</small><strong>{currentTier.charAt(0).toUpperCase() + currentTier.slice(1)}</strong></div>
      <div className="ac-metric"><small>Available credits</small><strong>{available == null ? '—' : available.toLocaleString()}</strong></div>
      <div className="ac-metric"><small>Reserved for active jobs</small><strong>{reserved == null ? '—' : reserved.toLocaleString()}</strong></div>
    </section>
    {account?.credit_debt ? <p role="alert">Reversed payments left {account.credit_debt} outstanding credits.</p> : null}
    <div className="ac-plan-grid">
      {plans.map(plan => {
        const offer: Offer | undefined = account?.offers?.find(o => o.id === plan.id)
        const isCurrent = currentTier === plan.id
        const buyable = !!account?.checkout_options.includes(plan.id) && !isCurrent
        return <article className={'ac-plan-card' + (plan.id === 'regular' ? ' ac-plan-featured' : '')} key={plan.id}>
          <div className="ac-plan-top"><h2>{plan.name}</h2>{isCurrent && <span className="ac-state-tag">Current plan</span>}</div>
          <strong className="ac-plan-price">{plan.suggested}</strong>
          <small className="ac-price-note">{plan.id === 'free' ? 'Always free' : 'Proposed launch price · final price shown in Stripe checkout'}</small>
          <p>{plan.summary}</p>
          {offer ? <p className="ac-plan-allowance">{offer.credits.toLocaleString()} credits per billing period · {offer.storage_gib ?? '—'} GiB storage · {offer.parallel ?? '—'} jobs at once</p> : <p className="ac-plan-allowance">{plan.id === 'free' ? 'No chargeable processing included' : 'Credit allowance finalized after provider-cost testing'}</p>}
          <ul>{plan.features.map(item => <li key={item}>{item}</li>)}</ul>
          <button className="btn btn-primary" type="button" disabled={isCurrent || !buyable || !!busy}
            onClick={() => void purchase(plan.id)}>
            {isCurrent ? 'Your plan' : buyable ? busy === plan.id ? 'Opening checkout…' : 'Choose ' + plan.name : 'Checkout not enabled'}
          </button>
        </article>
      })}
    </div>
    <section className="ac-panel ac-form">
      <h2>Manage billing and extra credits</h2>
      <p>Credits are charged only for company-funded processing. A provider key you add yourself is billed by that provider. We quote each charge before a processing job begins.</p>
      <div className="wc-buttons">
        <button className="btn btn-ghost" disabled={!account?.checkout_options.includes('topup') || !!busy}
          onClick={() => void purchase('topup')}>Buy a credit pack</button>
        <button className="btn btn-ghost" disabled={!account?.has_billing_account || !!busy}
          onClick={() => void purchase('portal')}>Manage subscription</button>
        <button className="btn btn-ghost" disabled={!configured || loading} onClick={() => { void refresh().catch(e => setError(String(e))) }}>Refresh balance</button>
      </div>
      {!configured && <p className="ac-muted">The secure billing and rendering API is not deployed to this website yet. No payment or charge will be initiated until it is connected.</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  </div>
}
