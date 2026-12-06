import { useCallback, useEffect, useRef, useState } from 'react'
import { useCloudSession } from './CloudData'
import { useCloudBalance } from './CloudAccount'
import { CloudEnterpriseEstimator } from './CloudEnterpriseEstimator'
import { call, configured, stripeRedirect, type Account } from './client'
import catalog from '../../../catalog/pricing.json'
import './feature-pages.css'

const money = (n: number) => '$' + n.toLocaleString('en-US')
const count = (n: number) => n.toLocaleString('en-US')
const storage = (n: number) => n >= 1000 ? (n / 1000).toLocaleString('en-US',{maximumFractionDigits:1}) + ' TB' : n + ' GB'

export function CloudPricingPage() {
  const session = useCloudSession()
  const { balance, refresh: refreshBalance } = useCloudBalance(session)
  const [account,setAccount] = useState<Account|null>(null)
  const [estimate,setEstimate] = useState(false)
  const [busy,setBusy] = useState('')
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(configured)
  const requests = useRef<Record<string,string>>({})
  const refresh = useCallback(async () => {
    if (!configured) return
    const data = await call<Account>(session,'/v1/account')
    setAccount(data); await refreshBalance()
  },[session,refreshBalance])
  useEffect(()=>{
    let live = true
    if(configured) {
      void call<Account>(session,'/v1/account').then(r=>{if(live)setAccount(r)})
        .catch(e=>{if(live)setError(String(e))})
        .finally(()=>{if(live)setLoading(false)})
    }
    return ()=>{live=false}
  },[session])
  async function purchase(product:string) {
    if(!configured||!account||busy) return
    setBusy(product);setError('')
    try {
      const response = await call<{url:string}>(session,
        product==='portal'?'/v1/billing/portal':'/v1/checkout','POST',
        product==='portal'?{}:{product,request_id:(requests.current[product] ??= crypto.randomUUID())})
      stripeRedirect(response.url)
    } catch(e) {setError(e instanceof Error?e.message:String(e));requests.current[product]=crypto.randomUUID()}
    finally {setBusy('')}
  }
  const tier = account?.tier ||
    (balance?.paid_until&&new Date(balance.paid_until).getTime()>Date.now()?balance.tier:'free')
  const isPaid = tier!=='free'
  const canBuy = (id:string)=>!!account?.checkout_options.includes(id)
  const plans = account?.pricing?.monthly || catalog.monthly
  const packs = account?.pricing?.packs || catalog.packs
  const rates = account?.pricing?.rates || catalog.rates
  return <div className="studio-page ac-feature-page ac-pricing-page">
    <header className="ac-page-heading"><div><h1>Plans &amp; credits</h1>
      <p>Know what each tier includes and precisely what your processing credits buy.</p></div></header>
    <section className="ac-summary-grid">
      <div className="ac-metric"><small>Current plan</small><strong>{plans.find(p=>p.id===tier)?.name||'Free'}</strong></div>
      <div className="ac-metric"><small>Available credits</small><strong>{count(account?.credits_available??balance?.credits_available??0)}</strong></div>
      <div className="ac-metric"><small>Reserved for processing</small><strong>{count(account?.credits_reserved??balance?.credits_reserved??0)}</strong></div>
    </section>
    {account?.credit_debt ? <p role="alert">Reversed payments left {account.credit_debt} outstanding processing credits.</p> : null}
    <section className="ac-pricing-section">
      <div className="ac-pricing-heading"><h2>Monthly plans</h2><span>USD · cancel through the billing portal</span></div>
      <div className="ac-plan-grid">
        {plans.filter(p=>['free','regular','pro','business'].includes(p.id)).map(plan=>{
          const current=plan.id===tier
          const enabled=canBuy(plan.id)
          return <article className={'ac-plan-card'+(plan.id==='pro'?' ac-plan-featured':'')} key={plan.id}>
            <div className="ac-plan-top"><h2>{plan.name}</h2>{current&&<span className="ac-state-tag">Your plan</span>}</div>
            <strong className="ac-plan-price">{money(plan.price_usd)} <small>/ month</small></strong>
            <p>{plan.description}</p>
            <div className="ac-plan-allotment"><strong>{count(plan.credits)} credits</strong><span>every billing period</span></div>
            <div className="ac-plan-allowance-detail">
              <span>{count(plan.credits)} standard source-video clipping minutes</span>
              <span>{storage(plan.storage_gib)} storage · {plan.parallel} in-flight job slots</span>
              <span>{count(plan.monitored_channels)} monitored YouTube channels</span>
            </div>
            <ul>{plan.features.map(f=><li key={f}>{f}</li>)}</ul>
            {plan.id==='free'
              ? <button className="btn btn-ghost" disabled>{current?'Your free plan':'Free workspace'}</button>
              : <button className="btn btn-primary" type="button" disabled={current||!!busy||(isPaid?!account?.has_billing_account:!enabled)}
                  onClick={()=>{void purchase(isPaid?'portal':plan.id)}}>
                  {current?'Your plan':isPaid?'Manage or change plan':enabled?'Choose '+plan.name:'Checkout not yet enabled'}
                </button>}
          </article>
        })}
      </div>
    </section>
    <section className="ac-panel ac-form ac-rate-explainer">
      <div className="ac-pricing-heading"><h2>What does one credit actually get you?</h2><span>Transparent rates per action</span></div>
      <p>These are AutoClip <strong>processing credits, not OpenAI tokens</strong>. Example: a 60-minute video costs 60 credits to process at 1 credit per started source minute. It does not mean 60 individual final clips.</p>
      <div className="ac-credit-rate-grid">
        {rates.filter(r=>['runpod-clip','runpod-podcast','openai-copy','openai-thumbnail','runpod-video'].includes(r.capability)).map(r=><div className="ac-credit-rate" key={r.capability}>
          <span>{r.label}</span><strong>{r.credits_per_unit} <small>credits</small></strong><small>per {r.unit}</small>
        </div>)}
      </div>
      <p className="ac-muted">Job slots limit the number of queued and running requests; they do not guarantee an equal number of dedicated GPUs. Premium model rates, processing availability and source limits depend on your connected provider and hosted GPU worker. No charge is placed before the job quote is shown. Bring-your-own-key model API charges are billed by your AI provider.</p>
    </section>
    <section className="ac-pricing-section">
      <div className="ac-pricing-heading"><h2>Top up your credits</h2><span>One-time credit packs · paid plans only</span></div>
      <div className="ac-pack-grid">
        {packs.map(pack=><article className="ac-pack-card" key={pack.id}>
          <small>{pack.name}</small><strong>{count(pack.credits)} credits</strong>
          <b>{money(pack.price_usd)} <small>one time</small></b>
          <span>Up to {count(pack.credits)} minutes of standard clipping</span>
          <button className="btn btn-primary" disabled={!isPaid||!canBuy(pack.id)||!!busy} onClick={()=>{void purchase(pack.id)}}>
            {busy===pack.id?'Opening checkout…':!isPaid?'Paid plan required':canBuy(pack.id)?'Buy credits':'Checkout not yet enabled'}
          </button>
        </article>)}
      </div>
      <p className="ac-muted">Credits are added only after a verified Stripe payment. Unused credits carry forward, but spending requires an active paid plan. Packs can be combined with any paid subscription.</p>
    </section>
    <section className="ac-pricing-section">
      <div className="ac-pricing-heading"><h2>Enterprise for agencies</h2>
        <button className="btn btn-primary" onClick={()=>setEstimate(true)}>Estimate my monthly cost</button></div>
      <div className="ac-enterprise-grid">
        {plans.filter(p=>p.id.startsWith('enterprise_')).map(p=><article className="ac-enterprise-card" key={p.id}>
          <h3>{p.name}</h3><strong>{money(p.price_usd)} <small>/ month · estimate</small></strong>
          <p>{count(p.credits)} credits per billing period</p>
          <p>{storage(p.storage_gib)} storage · {p.parallel} active job slots</p>
          <p>{count(p.monitored_channels)} tracked channels (subject to provider quotas)</p>
          <button className="btn btn-ghost" onClick={()=>setEstimate(true)}>Estimate &amp; request quote</button>
        </article>)}
      </div>
      <p className="ac-muted">{catalog.enterprise_note}</p>
    </section>
    <section className="ac-panel ac-form">
      <h2>Billing &amp; credit balance</h2>
      <p>Payments, renewals and credit grants are verified server-side. The return from checkout cannot create credits. Manage your existing subscription through Stripe.</p>
      <div className="wc-buttons">
        <button className="btn btn-ghost" disabled={!account?.has_billing_account||!!busy} onClick={()=>{void purchase('portal')}}>Manage subscription</button>
        <button className="btn btn-ghost" disabled={!configured||loading} onClick={()=>{void refresh().catch(e=>setError(String(e)))}}>Refresh balance</button>
      </div>
      {!configured&&<p className="ac-muted">The secure cloud API is not connected to this website yet. Prices and allowances are visible; live checkout is unavailable until matching Stripe products and backend credentials are configured.</p>}
      {error&&<p role="alert">{error}</p>}
    </section>
    {estimate&&<CloudEnterpriseEstimator onClose={()=>setEstimate(false)} rates={rates}/>}
  </div>
}
