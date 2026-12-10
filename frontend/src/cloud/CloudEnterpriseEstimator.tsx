import { useMemo, useState, type FormEvent } from 'react'
import { Modal } from '../components/Modal'
import { cloudDatabase, useCloudSession } from './CloudData'
import catalog from '../../../catalog/pricing.json'
import { generationEnabled } from './Compute'

type QuoteFields = {
  clipMinutes: number; podcastMinutes: number; scripts: number;
  thumbnails: number; generatedSeconds: number; storageGB: number
}
const examples: QuoteFields = {
  clipMinutes: 4000, podcastMinutes: 300, scripts: 100,
  thumbnails: 40, generatedSeconds: generationEnabled ? 20 : 0, storageGB: 200,
}
const enterprise = catalog.monthly.filter(p => p.id.startsWith('enterprise_'))
const safe = (v: number) => Number.isFinite(v) ? Math.max(0, Math.min(1000000, Math.ceil(v))) : 0

export function estimateQuote(form: QuoteFields, rates: typeof catalog.rates = catalog.rates) {
  const rate = (id: string) => rates.find(r => r.capability === id)?.credits_per_unit || 0
  const fields = Object.fromEntries(Object.entries(form).map(([key, value]) => [key, safe(value)])) as QuoteFields
  const credits = fields.clipMinutes * rate('runpod-clip')
    + fields.podcastMinutes * rate('runpod-podcast')
    + fields.scripts * rate('openai-copy')
    + fields.thumbnails * rate('openai-thumbnail')
    + fields.generatedSeconds * rate('runpod-video')
  const plan = enterprise.find(p => p.credits >= credits && p.storage_gib >= fields.storageGB)
  return { fields, credits, plan, custom: !plan }
}

export function CloudEnterpriseEstimator({ onClose, rates }: { onClose: () => void; rates?: typeof catalog.rates }) {
  const session = useCloudSession()
  const db = cloudDatabase()
  const [form, setForm] = useState<QuoteFields>(examples)
  const [company, setCompany] = useState('')
  const [contact, setContact] = useState(String(session.user.user_metadata?.full_name || ''))
  const [email, setEmail] = useState(session.user.email || '')
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const result = useMemo(() => estimateQuote(form, rates), [form, rates])
  const price = result.plan?.price_usd || enterprise[enterprise.length - 1].price_usd
  function update(key: keyof QuoteFields, amount: string) {
    setForm(previous => ({ ...previous, [key]: safe(Number(amount)) }))
  }
  async function submit(e: FormEvent) {
    e.preventDefault()
    if (pending) return
    setPending(true); setError(''); setMessage('')
    try {
      const { error: failure } = await db.from('autoclip_enterprise_inquiries').insert({
        user_id: session.user.id,
        company_name: company.trim(), contact_name: contact.trim(),
        contact_email: email.trim(), estimate_plan: result.plan?.id || 'custom',
        estimated_monthly_usd: price, estimated_credits: result.credits,
        request_details: { ...result.fields, note: note.trim().slice(0, 2000) },
      })
      if (failure) throw failure
      setMessage('Your estimate has been saved to our sales queue. No payment or subscription was created. A sales notification service is required before we can promise a reply.')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setPending(false) }
  }
  return <Modal title="Enterprise pricing estimator" subtitle="Estimate a monthly budget from your real workload." className="ac-enterprise-modal" onClose={onClose}>
    <div className="ac-estimator">
      <p className="ac-muted">Estimate online processing from source video minutes and selected extras. Each job shows its exact quote before you confirm. Local rendering uses your own computer without cloud processing credits.</p>
      <div className="ac-estimate-inputs">
        {([
          ['clipMinutes', 'Video to clip', 'source minutes'],
          ['podcastMinutes', 'Podcast processing', 'source minutes'],
          ['scripts', 'AI-written captions and titles', 'results'],
          ['thumbnails', 'AI-generated thumbnails', 'images'],
          ['generatedSeconds', 'Generated AI video', 'seconds'],
          ['storageGB', 'Required cloud storage', 'GB'],
        ] as const).filter(([key]) => generationEnabled || key !== 'generatedSeconds').map(([key, title, unit]) => <label className="ac-estimator-field" key={key}>
          <span>{title}<small>{unit}</small></span>
          <input type="number" min={0} step={1} max={1000000} value={form[key]}
            onChange={e => update(key, e.target.value)} />
        </label>)}
      </div>
      <section className="ac-estimate-result" aria-live="polite">
        <small>Estimated monthly workload</small>
        <strong>{result.credits.toLocaleString()} credits</strong>
        <p>{result.plan?.name || 'Custom Enterprise capacity'}</p>
        <b>{result.custom ? 'From $' : '$'}{price.toLocaleString()} / month</b>
        {result.plan ? <p>{result.plan.credits.toLocaleString()} credits included · {result.plan.storage_gib.toLocaleString()} GB storage · {result.plan.parallel} simultaneous jobs</p>
          : <p>Above the highest listed plan; a custom capacity and storage quote is needed.</p>}
      </section>
      <div className="ac-estimate-enterprise-tiers">
        {enterprise.map(p => <div key={p.id}>
          <strong>{p.name}</strong><span>{'$'}{p.price_usd.toLocaleString()}/mo</span>
          <small>{p.credits.toLocaleString()} credits · {p.storage_gib.toLocaleString()} GB</small>
        </div>)}
      </div>
      <h3>Request a tailored quote</h3>
      <form className="ac-form" onSubmit={e => { void submit(e) }}>
        <div className="ac-estimate-contact-grid">
          <label>Company<input required minLength={2} maxLength={140} value={company} onChange={e => setCompany(e.target.value)} placeholder="Company or agency"/></label>
          <label>Contact name<input required minLength={2} maxLength={140} value={contact} onChange={e => setContact(e.target.value)}/></label>
        </div>
        <label>Email<input type="email" required maxLength={250} value={email} onChange={e => setEmail(e.target.value)}/></label>
        <label>Additional requirements<textarea rows={2} maxLength={2000} value={note} onChange={e => setNote(e.target.value)} placeholder="Brands, channels, campaigns, processing needs"/></label>
        <button type="submit" className="btn btn-primary" disabled={pending || !!message}>{pending ? 'Saving request…' : message ? 'Request recorded' : 'Request quote'}</button>
        {message && <p role="status">{message}</p>}{error && <p role="alert">{error}</p>}
      </form>
      <p className="ac-muted">These prices are indicative monthly capacity tiers, not binding quotes. Enterprise service levels, dedicated hardware, API quotas and custom integrations require a separate agreement.</p>
    </div>
  </Modal>
}
