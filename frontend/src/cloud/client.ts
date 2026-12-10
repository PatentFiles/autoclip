import { createClient, type Session } from '@supabase/supabase-js'
import catalog from '../../../catalog/pricing.json'

const supabaseUrl = import.meta.env.VITE_SUPABASE_URL?.trim()
const publishableKey = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY?.trim()
const apiOrigin = import.meta.env.VITE_CLOUD_API_URL?.replace(/\/+$/, '')
function trustedEndpoint(value?: string) {
  if (!value) return false
  try {
    const u = new URL(value)
    return (
      u.protocol === 'https:' ||
      (u.protocol === 'http:' &&
        ['localhost', '127.0.0.1', '[::1]'].includes(u.hostname))
    )
  } catch {
    return false
  }
}
// Supabase login is independent of the paid processing API. Allow customers
// to verify email/Google authentication before processing or billing deployment.
export const authConfigured = Boolean(
  publishableKey && trustedEndpoint(supabaseUrl),
)
export const configured = Boolean(authConfigured && trustedEndpoint(apiOrigin))
export const auth = authConfigured
  ? createClient(supabaseUrl!, publishableKey!, { auth: { flowType: 'pkce' } })
  : null

export type Capability = {
  id: string
  provider: string
  company: boolean
  byok: boolean
  input: 'prompt' | 'file'
  min_seconds: number
  max_seconds: number
}
export type Account = {
  user_id: string
  tier: string
  credits_available: number
  credits_reserved: number
  credits_granted_total?: number
  credit_debt?: number
  paid_until: string | null
  providers: string[]
  capabilities: Capability[]
  checkout_options: string[]
  has_billing_account?: boolean
  offers?: {
    id: string
    credits: number
    storage_gib?: number
    parallel?: number
  }[]
  pricing?: Pick<typeof catalog, 'monthly'|'packs'|'rates'|'version'|'currency'|'production_surcharge'|'explanation'|'rollover'|'enterprise_note'>
  current_allowance?: (typeof catalog.monthly)[number]
}
export type Job = {
  id: string
  status: string
  capability: string
  funding: string
  reserved_credits: number
  charged_credits: number
  created_at: string
  result: { text?: string; url?: string; path?: string } | null
  error?: string
}
export const names: Record<string, string> = {
  'runpod-video': 'Generate video with Wan',
  'runpod-scene': 'Recreate a scene with Wan',
  'runpod-clip': 'Clip a video',
  'runpod-podcast': 'Edit a podcast',
  'runpod-music': 'Arrange a music video',
  'openai-thumbnail': 'Generate a thumbnail',
  'openai-thumbnail-edit': 'Design a thumbnail from a video frame',
  'higgsfield-video': 'Generate video',
  'higgsfield-edit': 'Animate existing footage',
  'openai-copy': 'Write copy with OpenAI',
  'anthropic-copy': 'Write copy with Claude',
  'gemini-copy': 'Write copy with Gemini',
}
export const providers: Record<string, string> = {
  higgsfield: 'Higgsfield',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  gemini: 'Google Gemini',
}
export async function call<T>(
  session: Session,
  path: string,
  method = 'GET',
  body?: unknown,
): Promise<T> {
  if (!auth || !configured) throw Error('Cloud setup is incomplete.')
  // getSession refreshes expired credentials. Reject cross-account transitions in an open form.
  const { data, error } = await auth.auth.getSession()
  if (error || !data.session || data.session.user.id !== session.user.id)
    throw Error('Sign in again to continue.')
  const res = await fetch(apiOrigin + path, {
    method,
    headers: {
      Authorization: 'Bearer ' + data.session.access_token,
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
  })
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}))
    throw Error(
      typeof detail.detail === 'string'
        ? detail.detail
        : 'The cloud service could not complete this request (' +
            res.status +
            ').',
    )
  }
  return res.status === 204 ? (undefined as T) : res.json()
}
export function stripeRedirect(url: string) {
  const dest = new URL(url)
  if (
    dest.protocol !== 'https:' ||
    !['checkout.stripe.com', 'billing.stripe.com'].includes(dest.hostname) ||
    !!dest.port || !!dest.username || !!dest.password
  )
    throw Error('The billing service returned an unexpected destination.')
  window.location.assign(url)
}
