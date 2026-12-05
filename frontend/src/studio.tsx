import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from 'react'

export const artistPlatforms = [
  'youtube',
  'instagram',
  'facebook',
  'tiktok',
  'x',
  'reddit',
  'threads',
  'bluesky',
]
export const names: Record<string, string> = {
  youtube: 'YouTube',
  drive: 'Google Drive',
  dropbox: 'Dropbox',
  facebook: 'Facebook',
  instagram: 'Instagram',
  'instagram-standalone': 'Instagram',
  tiktok: 'TikTok',
  x: 'X',
  reddit: 'Reddit',
  threads: 'Threads',
  bluesky: 'Bluesky',
}
export interface Profile {
  id: string
  name: string
  handles: Record<string, string>
  hashtags: string
  active: boolean
}
export type Destination = {
  key: string
  id: string
  platform: string
  connector: string
  profile_id: string
  label: string
}

export async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  })
  const data = await res.json().catch(() => null)
  if (!res.ok)
    throw new Error(
      typeof data?.detail === 'string'
        ? data.detail
        : Array.isArray(data?.detail)
          ? data.detail.map((e: { msg: string }) => e.msg).join('. ')
          : 'Request failed (' + res.status + ')',
    )
  return data as T
}
const StudioContext = createContext<{
  profiles: Profile[]
  profile?: Profile
  refresh: () => Promise<void>
  activate: (id: string) => Promise<void>
  error: string
} | null>(null)
export function StudioProvider({ children }: { children: ReactNode }) {
  const [profiles, setProfiles] = useState<Profile[]>([])
  const [error, setError] = useState('')
  async function refresh() {
    const next = await request<Profile[]>('/api/studio/profiles')
    setProfiles(next)
    setError('')
  }
  async function activate(id: string) {
    await request('/api/studio/profiles/' + id + '/activate', 'POST')
    await refresh()
  }
  useEffect(() => {
    refresh().catch((e) => setError(e.message))
  }, [])
  return (
    <StudioContext.Provider
      value={{
        profiles,
        profile: profiles.find((p) => p.active),
        refresh,
        activate,
        error,
      }}
    >
      {children}
    </StudioContext.Provider>
  )
}
export function useStudio() {
  const context = useContext(StudioContext)
  if (!context) throw Error('Missing studio context')
  return context
}
export function ProfileSwitcher() {
  const { profile, profiles, activate } = useStudio()
  const [issue, setIssue] = useState('')
  if (!profile) return null
  return (
    <label className="ac-profile-switch">
      <span className="sr-only">Active artist profile</span>
      <select
        aria-label="Active artist profile"
        value={profile.id}
        onChange={(e) => {
          setIssue('')
          void activate(e.target.value).catch((e) => setIssue(e.message))
        }}
      >
        {profiles.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </select>
      {issue && <span role="alert">{issue}</span>}
    </label>
  )
}
