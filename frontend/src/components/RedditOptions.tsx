import { useRef, useState } from 'react'
import { request, type Destination } from '../studio'

type Flair = { id: string; name: string }
type Rules = { allows_media: boolean; flair_required: boolean; flairs: Flair[] }
type Community = { subreddit?: string; flair_id?: string; flair_name?: string }

export function RedditOptions({
  destination,
  value,
  onChange,
}: {
  destination: Destination
  value: Community
  onChange: (next: Community) => void
}) {
  const [rules, setRules] = useState<Rules | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const revision = useRef(0)
  const name = (value.subreddit || '')
    .trim()
    .replace(/^\/?r\//i, '')
    .replace(/\/$/, '')

  async function loadRules() {
    const current = ++revision.current
    setLoading(true)
    setError('')
    try {
      const pid = encodeURIComponent(destination.profile_id)
      const account = encodeURIComponent(destination.id)
      const community = encodeURIComponent(name)
      const url = destination.connector === 'direct'
        ? '/api/studio/profiles/' + pid + '/direct/reddit/accounts/' + account + '/community/' + community
        : '/api/social/profiles/' + pid + '/channels/' + account + '/reddit/' + community
      const result = await request<Rules>(url)
      if (revision.current !== current) return
      setRules(result)
      if (
        value.flair_id &&
        !result.flairs.some((f) => f.id === value.flair_id)
      ) {
        onChange({ flair_id: '', flair_name: '' })
      }
    } catch (cause) {
      if (revision.current === current)
        setError(
          cause instanceof Error
            ? cause.message
            : 'Could not load community rules.',
        )
    } finally {
      if (revision.current === current) setLoading(false)
    }
  }

  return (
    <>
      <div className="ac-form-row">
        <label>
          Subreddit
          <input
            placeholder="r/CommunityName"
            value={value.subreddit || ''}
            onChange={(event) => {
              revision.current += 1
              setRules(null)
              setLoading(false)
              setError('')
              onChange({
                subreddit: event.target.value,
                flair_id: '',
                flair_name: '',
              })
            }}
          />
        </label>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={loading || !/^[A-Za-z0-9_]{2,21}$/.test(name)}
          onClick={() => void loadRules()}
        >
          {loading ? 'Checking community…' : 'Load post flairs'}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {rules && !rules.allows_media && (
        <p role="alert">
          This community does not accept media posts. Choose another subreddit
          for this clip.
        </p>
      )}
      {rules?.allows_media &&
        (rules.flairs.length > 0 || rules.flair_required) && (
          <label>
            {rules.flair_required
              ? 'Post flair (required)'
              : 'Post flair (optional)'}
            <select
              value={value.flair_id || ''}
              onChange={(event) => {
                const flair = rules.flairs.find(
                  (f) => f.id === event.target.value,
                )
                onChange({
                  flair_id: flair?.id || '',
                  flair_name: flair?.name || '',
                })
              }}
            >
              <option value="">
                {rules.flair_required ? 'Choose a flair' : 'No flair'}
              </option>
              {rules.flairs.map((f) => (
                <option value={f.id} key={f.id}>
                  {f.name}
                </option>
              ))}
            </select>
          </label>
        )}
      {rules?.allows_media && !rules.flairs.length && !rules.flair_required && (
        <small>No post flair is required.</small>
      )}
      {!rules && value.flair_id && (
        <small>Saved flair · {value.flair_name || value.flair_id}</small>
      )}
    </>
  )
}
