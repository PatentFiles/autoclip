import { createContext, useContext } from 'react'
import type { Session } from '@supabase/supabase-js'
import { auth } from './client'

// Browser writes are limited to owner-owned editor records by Supabase RLS.
// Cloud render jobs, paid credits, provider tokens and OAuth secrets remain server-only.
export const CloudSessionContext = createContext<Session | null>(null)
export function useCloudSession(): Session {
  const session = useContext(CloudSessionContext)
  if (!session) throw new Error('A signed-in session is required.')
  return session
}
export function cloudDatabase() {
  if (!auth) throw new Error('Supabase authentication is not configured.')
  return auth
}
export type CloudProject = {
  id: string
  title: string
  kind: 'clips' | 'podcast' | 'video' | 'music' | 'thumbnail'
  status: string
  created_at: string
  archived: boolean
}
export const asError = (err: unknown) => err instanceof Error ? err.message : String(err)
