import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { Session } from '@supabase/supabase-js'
import { Icon } from '../components/Icon'
import { Upcoming } from '../components/Upcoming'
import {
  auth,
  authConfigured,
  call,
  configured,
  providers,
  stripeRedirect,
  type Account,
} from './client'
import { CloudCreate, CloudJobs } from './CloudJobs'
import { CloudWorkspace } from './CloudWorkspace'
import './navigation.css'
import './cloud.css'

// Preserve a referral across email verification and Google OAuth redirects.
const incomingReferral = new URLSearchParams(location.search).get('ref')
if (incomingReferral && /^[a-f0-9]{16}$/.test(incomingReferral)) {
  sessionStorage.setItem('autoclip_pending_referral', incomingReferral)
}
type Page = 'create' | 'jobs' | 'billing' | 'keys'
const pages: Record<Page, [string, string]> = {
  create: ['createFilm', 'Create'],
  jobs: ['libraryFilm', 'My jobs'],
  billing: ['plans', 'Plan & credits'],
  keys: ['link', 'API keys'],
}
const selectedPage = (): Page => {
  const p = location.hash.slice(1)
  return Object.hasOwn(pages, p) ? (p as Page) : 'create'
}
const message = (err: unknown) =>
  err instanceof Error ? err.message : String(err)

function SignIn() {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [notice, setNotice] = useState('')
  const [sending, setSending] = useState(false)
  const [signup, setSignup] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!auth || sending) return
    setNotice('')
    if (signup && password !== confirmPassword) {
      setNotice('Passwords do not match.')
      return
    }
    setSending(true)
    try {
      if (signup) {
        const { data, error } = await auth.auth.signUp({
          email: email.trim(),
          password,
        })
        if (error) throw error
        if (!data.session) {
          setNotice('Account created. This Supabase project still requires email confirmation. Disable Confirm email under Authentication > Providers > Email to allow immediate sign-in for new registrations.')
        } else {
          setNotice('Your account has been created. Opening your workspace…')
        }
      } else {
        const { error } = await auth.auth.signInWithPassword({
          email: email.trim(),
          password,
        })
        if (error) throw error
      }
    } catch (err) {
      setNotice(message(err))
    } finally {
      setSending(false)
    }
  }

  async function google() {
    if (!auth || sending) return
    setSending(true)
    setNotice('')
    try {
      const { error } = await auth.auth.signInWithOAuth({
        provider: 'google',
        options: { redirectTo: location.origin + location.pathname },
      })
      if (error) throw error
    } catch (err) {
      setNotice(message(err))
      setSending(false)
    }
  }

  return (
    <section className="wc-form">
      <h1>{signup ? 'Create your account' : 'Sign in'}</h1>
      <p>{signup ? 'Create your AutoClip account using your email and a password.' : 'Sign in using your existing AutoClip email and password.'}</p>
      <form onSubmit={submit}>
        <label>
          Email address
          <input
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label>
          Password
          <input
            type="password"
            autoComplete={signup ? 'new-password' : 'current-password'}
            minLength={6}
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {signup && (
          <label>
            Confirm password
            <input
              type="password"
              autoComplete="new-password"
              minLength={6}
              required
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </label>
        )}
        <button className="wc-primary" type="submit" disabled={sending}>
          {sending ? 'Working…' : signup ? 'Create account' : 'Sign in'}
        </button>
        <button
          type="button"
          disabled={sending}
          onClick={() => {
            setSignup(!signup)
            setPassword('')
            setConfirmPassword('')
            setNotice('')
          }}
        >
          {signup ? 'Already have an account? Sign in' : 'Create an account'}
        </button>
      </form>
      {import.meta.env.VITE_GOOGLE_SIGN_IN === 'true' && (
        <button type="button" disabled={sending} onClick={() => void google()}>
          Continue with Google
        </button>
      )}
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}

function Billing({ session, account }: { session: Session; account: Account }) {
  const [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const requestIds = useRef<Record<string, string>>({})
  async function checkout(product: string) {
    if (busy) return
    setBusy(product)
    setError('')
    try {
      const portal = product === 'portal'
      const answer = await call<{ url: string }>(
        session,
        portal ? '/v1/billing/portal' : '/v1/checkout',
        'POST',
        portal
          ? {}
          : {
              product,
              request_id: (requestIds.current[product] ??= crypto.randomUUID()),
            },
      )
      stripeRedirect(answer.url)
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy('')
    }
  }
  return (
    <>
      <h1>Plan &amp; credits</h1>
      <div className="wc-stats">
        <div>
          <small>Current plan</small>
          <strong>{account.tier}</strong>
        </div>
        <div>
          <small>Available credits</small>
          <strong>{account.credits_available.toLocaleString()}</strong>
        </div>
        <div>
          <small>Reserved for jobs</small>
          <strong>{account.credits_reserved.toLocaleString()}</strong>
        </div>
      </div>
      {!!account.credit_debt && (
        <p role="status">
          A reversed payment left {account.credit_debt.toLocaleString()} credits
          outstanding.
        </p>
      )}
      <section className="wc-form">
        <h2>Billing</h2>
        <p>
          Company-funded jobs show a credit quote before submission. With your
          own key, the provider bills your account directly.
        </p>
        {!!account.offers?.length && (
          <div className="wc-offers">
            {account.offers.map((o) => (
              <div key={o.id}>
                <strong>{o.id === 'topup' ? 'Credit pack' : o.id}</strong>
                <span>
                  {o.credits > 0
                    ? o.credits.toLocaleString() +
                      ' ' +
                      (o.id === 'topup'
                        ? 'extra credits'
                        : 'credits per billing period')
                    : 'Purchases unavailable'}
                </span>
                {o.storage_gib != null && (
                  <small>
                    {o.storage_gib} GiB storage · {o.parallel} simultaneous jobs
                  </small>
                )}
              </div>
            ))}
          </div>
        )}
        <div className="wc-buttons">
          {account.checkout_options
            .filter((p) =>
              account.tier === 'free'
                ? ['regular', 'pro'].includes(p)
                : p === 'topup',
            )
            .map((p) => (
              <button
                key={p}
                disabled={!!busy}
                onClick={() => void checkout(p)}
              >
                {p === 'topup'
                  ? 'Buy more credits'
                  : (account.tier === 'free' ? 'Choose ' : 'View ') +
                    p.charAt(0).toUpperCase() +
                    p.slice(1)}
              </button>
            ))}
          {account.has_billing_account && (
            <button disabled={!!busy} onClick={() => void checkout('portal')}>
              Manage subscription
            </button>
          )}
        </div>
        {!account.checkout_options.length && account.tier === 'free' && (
          <p>Purchases are currently unavailable.</p>
        )}
        {error && <p role="alert">{error}</p>}
      </section>
    </>
  )
}

function Keys({
  session,
  account,
  refresh,
}: {
  session: Session
  account: Account
  refresh: () => Promise<void>
}) {
  const [provider, setProvider] = useState('higgsfield'),
    [key, setKey] = useState(''),
    [busy, setBusy] = useState(false),
    [notice, setNotice] = useState('')
  async function save(remove = false) {
    if (busy || (!remove && !key.trim())) return
    setBusy(true)
    setNotice('')
    try {
      await call(
        session,
        '/v1/keys/' + provider,
        remove ? 'DELETE' : 'PUT',
        remove ? undefined : { api_key: key.trim() },
      )
      setKey('')
      await refresh()
      setNotice(remove ? 'Key removed.' : 'Key saved.')
    } catch (err) {
      setNotice(message(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <h1>API keys</h1>
      <section className="wc-form">
        <h2>Use your provider account</h2>
        <p>
          Choose your own key on a supported job to use your provider balance.
          The key stays on the server after you save it.
        </p>
        {account.tier === 'free' && (
          <p>
            <a href="#billing">Choose Regular or Pro to save provider keys.</a>
          </p>
        )}
        <label>
          Provider
          <select
            value={provider}
            onChange={(e) => {
              setProvider(e.target.value)
              setKey('')
              setNotice('')
            }}
          >
            {Object.entries(providers).map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          {account.providers.includes(provider)
            ? 'Replace saved key'
            : 'API key'}
          <input
            autoComplete="off"
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
        </label>
        <div className="wc-buttons">
          <button
            className="wc-primary"
            disabled={busy || !key.trim() || account.tier === 'free'}
            onClick={() => void save()}
          >
            Save key
          </button>
          {account.providers.includes(provider) && (
            <button disabled={busy} onClick={() => void save(true)}>
              Remove key
            </button>
          )}
        </div>
        {account.providers.length > 0 && (
          <p>
            Saved providers ·{' '}
            {account.providers.map((p) => providers[p] || p).join(', ')}
          </p>
        )}
        {notice && <p role="status">{notice}</p>}
      </section>
    </>
  )
}


const tourContent: Record<Page, { title: string; summary: string; next: string }> = {
  create: {
    title: 'Create clips and videos',
    summary: 'Start from a source video or a YouTube link, prepare short-form clips, or request a generated video, podcast edit, thumbnail or copy.',
    next: 'Source uploads and media processing become available when the cloud API and rendering workers are deployed.',
  },
  jobs: {
    title: 'My jobs',
    summary: 'Your workspace will track processing, completed clips, exports and downloadable results.',
    next: 'Private job history and downloads require a signed-in account and the deployed cloud API.',
  },
  billing: {
    title: 'Plan & credits',
    summary: 'Manage your plan, processing credits, storage allowance and billing from one place.',
    next: 'Subscriptions and payments remain unavailable until verified server-side billing is deployed.',
  },
  keys: {
    title: 'API keys',
    summary: 'Connect supported AI providers to use your own provider account for compatible media operations.',
    next: 'Provider credentials can only be saved once the encrypted backend vault is operational.',
  },
}

function WebsiteTour({ page, onExit, hasSession }: { page: Page; onExit: () => void; hasSession: boolean }) {
  const item = tourContent[page]
  return (
    <div className="wc-shell">
      <nav aria-label="Website preview navigation">
        {Object.entries(pages).map(([id, [icon, name]]) => (
          <a key={id} href={'#' + id} aria-current={page === id ? 'page' : undefined}>
            <Icon name={icon} />{name}
          </a>
        ))}
      </nav>
      <main>
        <p className="wc-tour-eyebrow">Website preview · Processing features not live yet</p>
        <h1>{item.title}</h1>
        <section className="wc-form">
          <p>{item.summary}</p>
          <p>{item.next}</p>
          {!hasSession && (
            <div className="wc-buttons">
              <button className="wc-primary" onClick={onExit}>
                {authConfigured ? 'Go to sign in' : 'Back to setup'}
              </button>
            </div>
          )}
        </section>
      </main>
    </div>
  )
}

export default function CloudApp() {
  const [tour, setTour] = useState(false)
  const [page, setPage] = useState<Page>(selectedPage),
    [session, setSession] = useState<Session | null>(null),
    [loading, setLoading] = useState(true)
  const [account, setAccount] = useState<Account | null>(null),
    [error, setError] = useState('')
  const currentUser = useRef('')
  currentUser.current = session?.user.id ?? ''
  useEffect(() => {
    const update = () => setPage(selectedPage())
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(() => {
    if (!auth) {
      setLoading(false)
      return
    }
    const { data } = auth.auth.onAuthStateChange((_event, s) => {
      setSession(s)
      setLoading(false)
      setError('')
    })
    return () => data.subscription.unsubscribe()
  }, [])
  const refresh = useCallback(async () => {
    if (!session) return
    const r = await call<Account>(session, '/v1/account')
    if (currentUser.current === session.user.id) setAccount(r)
  }, [session])
  useEffect(() => {
    setAccount(null)
    if (session && configured)
      refresh().catch((err) => {
        if (currentUser.current === session.user.id) setError(message(err))
      })
  }, [refresh, session])
  if (session) return <CloudWorkspace session={session} />
  return (
    <div className="web-studio">
      <header>
        <strong>
          <Icon name="clapper" /> AutoClip
        </strong>
        {session && (
          <button
            onClick={() =>
              void auth!.auth.signOut().then(({ error }) => {
                if (error) setError(error.message)
              })
            }
          >
            Sign out
          </button>
        )}
      </header>
      {tour || (session && !configured) ? (
        <WebsiteTour page={page} hasSession={!!session} onExit={() => setTour(false)} />
      ) : !authConfigured ? (
        <main className="wc-gate">
          <h1>Connect Supabase authentication</h1>
          <p>
            Set the following public project values in the Bolt environment
            and rebuild. Do not use the Supabase service-role or secret key.
          </p>
          <code>
            VITE_SUPABASE_URL
            <br />
            VITE_SUPABASE_PUBLISHABLE_KEY
          </code>
          <button onClick={() => setTour(true)}>Explore website preview</button>
        </main>
      ) : loading ? (
        <main className="wc-gate" role="status">
          Opening workspace…
        </main>
      ) : !session ? (
        <main className="wc-gate">
          <SignIn />
          <button onClick={() => setTour(true)}>Explore website without signing in</button>
        </main>
       ) : (
        <div className="wc-shell">
          <nav aria-label="Workspace">
            {Object.entries(pages).map(([id, [icon, name]]) => (
              <a
                key={id}
                href={'#' + id}
                aria-current={page === id ? 'page' : undefined}
              >
                <Icon name={icon} />
                {name}
              </a>
            ))}
            <Upcoming icon="gift" label="Refer a friend" text />
            <Upcoming icon="chart" label="Analytics" text />
          </nav>
          <main>
            {error && (
              <p role="alert">
                {error}{' '}
                <button
                  onClick={() => {
                    setError('')
                    void refresh().catch((e) => setError(message(e)))
                  }}
                >
                  Retry
                </button>
              </p>
            )}
            {!account ? (
              !error && <p role="status">Loading account…</p>
            ) : page === 'create' ? (
              <CloudCreate
                session={session}
                account={account}
                onJob={() => {
                  location.hash = 'jobs'
                  void refresh().catch((e) => setError(message(e)))
                }}
              />
            ) : page === 'jobs' ? (
              <CloudJobs session={session} />
            ) : page === 'billing' ? (
              <Billing session={session} account={account} />
            ) : (
              <Keys session={session} account={account} refresh={refresh} />
            )}
          </main>
        </div>
      )}
    </div>
  )
}
