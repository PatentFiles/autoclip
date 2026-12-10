import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Session } from '@supabase/supabase-js'
import { Icon } from '../components/Icon'
import { auth, call, configured } from './client'
import { useCloudSession } from './CloudData'
import catalog from '../../../catalog/pricing.json'

export type CreditBalance = {
  tier: string
  credits_available: number
  credits_reserved: number
  paid_until: string | null
  /** The secured account API sums actual billing grants (less reversals). */
  credits_granted_total?: number
}

/**
 * Read-only credit data. The browser cannot mint or modify credits.
 * Supabase provides a reliable fallback when the hosted billing API is offline.
 */
export function useCloudBalance(session: Session) {
  const [balance, setBalance] = useState<CreditBalance | null>(null)
  const refresh = useCallback(async () => {
    if (!auth) return
    const { data, error } = await auth.from('autoclip_accounts')
      .select('tier,credits_available,credits_reserved,paid_until')
      .eq('user_id', session.user.id).maybeSingle()
    if (error) throw error
    const fallback: CreditBalance = data || {
      tier: 'free', credits_available: 0, credits_reserved: 0, paid_until: null,
    }
    setBalance(fallback)
    if (!configured) return
    // A grant total cannot be inferred from the plan amount: top-ups and
    // rollover mean real customers can have substantially more than one cycle.
    try {
      const overview = await call<CreditBalance>(session, '/v1/account')
      setBalance({
        tier: overview.tier,
        paid_until: overview.paid_until,
        credits_available: overview.credits_available,
        credits_reserved: overview.credits_reserved,
        credits_granted_total: overview.credits_granted_total,
      })
    } catch {
      // Keep the actual Supabase balance even if the API has not been deployed.
    }
  }, [session])
  useEffect(() => {
    void refresh().catch(() => setBalance(null))
    const interval = window.setInterval(() => { void refresh().catch(() => undefined) }, 45000)
    const onFocus = () => { void refresh().catch(() => undefined) }
    window.addEventListener('focus', onFocus)
    return () => {
      window.clearInterval(interval)
      window.removeEventListener('focus', onFocus)
    }
  }, [refresh])
  return { balance, refresh }
}

const fmt = (value: number) => Math.max(0, value).toLocaleString('en-US')

export function CreditUsageMeter({ balance, compact = false }: {
  balance: CreditBalance | null
  compact?: boolean
}) {
  const available = Math.max(0, balance?.credits_available ?? 0)
  const reserved = Math.max(0, balance?.credits_reserved ?? 0)
  const tier = balance?.paid_until && new Date(balance.paid_until).getTime() > Date.now()
    ? balance.tier : 'free'
  const monthly = catalog.monthly.find(plan => plan.id === tier)?.credits ?? 0
  const granted = balance?.credits_granted_total
  const hasVerifiedTotal = typeof granted === 'number' && Number.isFinite(granted) && granted > 0
  // Keep the bar within bounds even if refunded credits or an external
  // adjustment changes the available balance after a grant was issued.
  const total = Math.max(available + reserved, hasVerifiedTotal ? granted : monthly, 0)
  const percentage = total ? Math.min(100, 100 * available / total) : 0
  return <div className={'ac-credit-meter' + (compact ? ' is-compact' : '')}>
    <div className="ac-credit-meter-row">
      <strong>{fmt(available)} <small>credits remaining</small></strong>
      <span>{hasVerifiedTotal ? 'of ' + fmt(total) + ' granted' :
        monthly ? fmt(monthly) + ' included / month' : 'No included credits'}</span>
    </div>
    <div className="ac-credit-meter-track" role="progressbar"
      aria-label="Available credits" aria-valuemin={0}
      aria-valuemax={total || 1} aria-valuenow={Math.min(available, total || 1)}>
      <span style={{ width: percentage + '%' }} />
    </div>
    <div className="ac-credit-meter-foot">
      <small>{fmt(reserved)} reserved for processing</small>
      {hasVerifiedTotal ? <small>{fmt(Math.max(0, total - available - reserved))} spent / no longer available</small> :
        <small>{monthly ? 'Bar compares balance with your monthly plan amount' : 'Upgrade for monthly credits'}</small>}
    </div>
  </div>
}

/** The header opens a real balance dropdown; Upgrade remains a separate route. */
export function HeaderCredits() {
  const session = useCloudSession()
  const { balance, refresh } = useCloudBalance(session)
  const [open, setOpen] = useState(false)
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const outside = (event: PointerEvent) => {
      if (!container.current?.contains(event.target as Node)) setOpen(false)
    }
    const key = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', key)
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('keydown', key)
    }
  }, [open])
  return <div className="ac-credit-dropdown" ref={container}>
    <button type="button" className="cloud-action ac-credit-nav"
      aria-expanded={open} aria-controls="ac-credit-balance-panel"
      aria-label={(balance ? fmt(balance.credits_available) + " credits" : "Credits") + " — show balance"} onClick={() => {
        setOpen(current => !current)
        if (!open) void refresh().catch(() => undefined)
      }}>
      <Icon name="bolt" />
      <span>{balance ? fmt(balance.credits_available) + ' credits' : 'Credits'}</span>
      <span aria-hidden="true" className="ac-credit-chevron">⌄</span>
    </button>
    {open && <div id="ac-credit-balance-panel" className="ac-credit-popover">
      <div className="ac-credit-popover-head">
        <strong>Your processing credits</strong>
        <button type="button" className="ac-credit-close"
          aria-label="Close credits" onClick={() => setOpen(false)}>×</button>
      </div>
      <CreditUsageMeter balance={balance} compact />
      <p>Credits pay for online processing. Using your connected computer does not spend cloud processing credits. Creating or editing a draft is free.</p>
      <Link to="/billing" className="btn btn-primary"
        onClick={() => setOpen(false)}>View plans, credits &amp; top-ups</Link>
    </div>}
  </div>
}
