import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Session } from '@supabase/supabase-js'
import { Icon } from '../components/Icon'
import { auth } from './client'
import { useCloudSession } from './CloudData'

export type CreditBalance = {
  tier: string
  credits_available: number
  credits_reserved: number
  paid_until: string | null
}

/** Read-only account balance. The browser cannot issue or adjust credits. */
export function useCloudBalance(session: Session) {
  const [balance, setBalance] = useState<CreditBalance | null>(null)
  const refresh = useCallback(async () => {
    if (!auth) return
    const { data, error } = await auth.from('autoclip_accounts')
      .select('tier,credits_available,credits_reserved,paid_until')
      .eq('user_id', session.user.id).maybeSingle()
    if (error) throw error
    setBalance(data || {
      tier: 'free', credits_available: 0, credits_reserved: 0, paid_until: null,
    })
  }, [session.user.id])
  useEffect(() => {
    void refresh().catch(() => setBalance(null))
    const interval = window.setInterval(() => {
      void refresh().catch(() => undefined)
    }, 45000)
    const onFocus = () => { void refresh().catch(() => undefined) }
    window.addEventListener('focus', onFocus)
    return () => {
      window.clearInterval(interval)
      window.removeEventListener('focus', onFocus)
    }
  }, [refresh])
  return { balance, refresh }
}

export function HeaderCredits() {
  const session = useCloudSession()
  const { balance } = useCloudBalance(session)
  return <Link to="/billing" className="cloud-action ac-credit-nav"
    title="View account credits, plans and top-up packs">
    <Icon name="bolt" />
    <span>{balance
      ? balance.credits_available.toLocaleString('en-US') + ' credits'
      : 'Credits'}</span>
  </Link>
}
