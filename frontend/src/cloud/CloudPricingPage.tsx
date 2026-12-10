import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useCloudSession } from './CloudData'
import { CreditUsageMeter, useCloudBalance } from './CloudAccount'
import { CloudEnterpriseEstimator } from './CloudEnterpriseEstimator'
import { CloudFeaturePreview } from './CloudFeaturePreview'
import { call, configured, stripeRedirect, type Account } from './client'
import catalog from '../../../catalog/pricing.json'
import './feature-pages.css'
import { generationEnabled } from './Compute'

const money = (n: number) => '$' + n.toLocaleString('en-US')
const count = (n: number) => n.toLocaleString('en-US')
const storage = (n: number) => n >= 1000 ? (n / 1000).toLocaleString('en-US',{maximumFractionDigits:1}) + ' TB' : n + ' GB'

export function CloudPricingPage() {
  const session = useCloudSession()
  const { balance, refresh: refreshBalance } = useCloudBalance(session)
  const [account,setAccount] = useState<Account|null>(null)
  const [estimate,setEstimate] = useState(false)
  const [featurePreview,setFeaturePreview] = useState<{feature:string;plan:string}|null>(null)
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
    <header className="ac-page-heading ac-pricing-page-header"><div><h1>Plans &amp; credits</h1>
      <p>Understand your remaining credits, compare plans, and buy more when needed.</p></div>
      <Link to="/new" className="btn btn-ghost ac-pricing-home">← Home</Link></header>
    <section className="ac-summary-grid">
      <div className="ac-metric"><small>Current plan</small><strong>{plans.find(p=>p.id===tier)?.name||'Free'}</strong></div>
      <div className="ac-metric"><small>Available credits</small><strong>{count(account?.credits_available??balance?.credits_available??0)}</strong></div>
      <div className="ac-metric"><small>Reserved for processing</small><strong>{count(account?.credits_reserved??balance?.credits_reserved??0)}</strong></div>
    </section>
    <section className="ac-panel ac-balance-panel" aria-label="Your credit usage">
      <h2>Your credit balance</h2>
      <CreditUsageMeter balance={balance ? {...balance,
        credits_available:account?.credits_available ?? balance.credits_available,
        credits_reserved:account?.credits_reserved ?? balance.credits_reserved,
        credits_granted_total:account?.credits_granted_total ?? balance.credits_granted_total,
      } : account ? {...account} : null}/>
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
            <ul>{plan.features.map(f=><li key={f}>
              <button className="ac-plan-feature-button" type="button" aria-label={'Preview '+f}
                title="Click to preview feature" onClick={()=>setFeaturePreview({feature:f,plan:plan.name})}>
                <span>{f}</span><small aria-hidden="true">ⓘ</small>
              </button></li>)}</ul>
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
      <div className="ac-credit-explainer-heading">
        <small>THE SIMPLE VERSION</small>
        <h2>What can you do with a credit?</h2>
        <p>A credit is AutoClip's processing currency, <strong>not an OpenAI token</strong>.
          The cost depends on what you create and how long it takes to process.</p>
      </div>
      <div className="ac-credit-rate-grid">
        {rates.filter(r=>['runpod-clip','runpod-podcast','runpod-music','openai-copy','openai-thumbnail',...(generationEnabled?['runpod-video']:[])].includes(r.capability)).map(r=><div className="ac-credit-rate" key={r.capability}>
          <strong>{r.credits_per_unit} <small>{r.credits_per_unit===1?'credit':'credits'}</small></strong>
          <span>{r.label}</span><small>for each {r.unit}</small>
        </div>)}
      </div>
      <div className="ac-credit-examples">
        <div><small>EXAMPLE · CLIPS</small><strong>30-minute source → {30*(rates.find(r=>r.capability==='runpod-clip')?.credits_per_unit??1)} credits for 1 candidate</strong>
          <span>Each additional highlight candidate adds 1 credit. For 10 candidates, the same video costs {30*(rates.find(r=>r.capability==='runpod-clip')?.credits_per_unit??1)+9} credits before optional production extras.</span></div>
        <div><small>EXAMPLE · PODCAST</small><strong>60-minute podcast → {60*(rates.find(r=>r.capability==='runpod-podcast')?.credits_per_unit??2)} credits</strong>
          <span>One hour of standard podcast processing. Additional camera and microphone inputs can cost more.</span></div>
      </div>
      <p className="ac-muted">Job slots limit queued and running requests. Core editing uses CPU processing, with optional supported GPU acceleration on your computer. Local processing uses no cloud processing credits; plan features and account storage limits still apply. Online jobs show a quote before you confirm. Optional provider services have their own rates.</p>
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
    {featurePreview&&<CloudFeaturePreview feature={featurePreview.feature} plan={featurePreview.plan}
      onClose={()=>setFeaturePreview(null)}/>}
  </div>
}
