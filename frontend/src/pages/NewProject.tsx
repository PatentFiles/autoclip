import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { Icon } from '../components/Icon'
import { useStudio } from '../studio'
import { Ingest } from './Ingest'
import { PodcastStudio } from './PodcastStudio'
import { RestyleStudio } from './RestyleStudio'
import { SceneStudio } from './SceneStudio'
import { MusicVideoStudio } from './MusicVideoStudio'
import { CloudModePanel } from '../cloud/CloudProjectMode'

const modes = [
  {
    id: 'clips',
    title: 'Clips',
    icon: 'scissors',
    help: 'Find highlights in an interview, performance, or scene.',
  },
  {
    id: 'podcast',
    title: 'Podcast',
    icon: 'headset',
    help: 'Sync your recordings, shorten pauses, and export a finished episode.',
  },
  {
    id: 'video',
    title: 'Scene animation',
    icon: 'palette',
    help: 'Recreate footage in a new visual style and carry over the original soundtrack.',
  },
  {
    id: 'music',
    title: 'Music video',
    icon: 'film',
    help: 'Plan shots around your song, generate the visuals, and assemble the finished music video.',
  },
  {
    id: 'thumbnail',
    title: 'Thumbnails',
    icon: 'picture',
    help: 'Choose a frame from your footage and export a cover image.',
  },
] as const
type Mode = (typeof modes)[number]['id']

export function NewProject() {
  const { profile, error, refresh } = useStudio()
  const [retryError, setRetryError] = useState('')
  if (!profile)
    return error || retryError ? (
      <div className="ac-panel ac-form">
        <p role="alert">{retryError || error}</p>
        <div>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() =>
              void refresh().catch((e) => setRetryError(e.message))
            }
          >
            Retry workspace
          </button>
        </div>
      </div>
    ) : (
      <p role="status">Loading workspace…</p>
    )
  return <ProjectModes key={profile.id} />
}
export function CloudNewProject() { return <ProjectModes cloudMode /> }
function ProjectModes({cloudMode=false}:{cloudMode?:boolean}) {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const current = modes.find((m) => m.id === params.get('mode')) || modes[0]
  const [visited, setVisited] = useState<Set<Mode>>(() => new Set([current.id]))
  const tabs = useRef<Array<HTMLButtonElement | null>>([])
  useEffect(() => {
    setVisited((old) =>
      old.has(current.id) ? old : new Set([...old, current.id]),
    )
  }, [current.id])
  function select(mode: Mode) {
    const next = new URLSearchParams(params)
    if (mode === 'clips') next.delete('mode')
    else next.set('mode', mode)
    setParams(next, { state: location.state, preventScrollReset: true })
  }
  function navigate(e: KeyboardEvent, index: number) {
    const to =
      e.key === 'ArrowRight'
        ? (index + 1) % modes.length
        : e.key === 'ArrowLeft'
          ? (index + modes.length - 1) % modes.length
          : e.key === 'Home'
            ? 0
            : e.key === 'End'
              ? modes.length - 1
              : -1
    if (to < 0) return
    e.preventDefault()
    select(modes[to].id)
    tabs.current[to]?.focus()
  }
  return (
    <div className="v6-project">
      <header className="ac-start-header">
        <div>
          <h1>
            New project<span aria-hidden="true">.</span>
          </h1>
          <p>
            {current.id === 'clips' &&
            (params.has('driveSource') || params.has('source'))
              ? 'Review your imported video and clip settings.'
              : current.help}
          </p>
        </div>
        <Link to="/projects" className="ac-start-link">
          <Icon name="folder" size={16} />
          My projects
          <Icon name="arrowRight" size={14} />
        </Link>
      </header>
      <div className="v6-modes" role="tablist" aria-label="Project type">
        {modes.map((m, i) => (
          <button
            type="button"
            key={m.id}
            id={'mode-' + m.id}
            ref={(el) => {
              tabs.current[i] = el
            }}
            role="tab"
            aria-controls={'panel-' + m.id}
            aria-selected={m.id === current.id}
            tabIndex={m.id === current.id ? 0 : -1}
            onKeyDown={(e) => navigate(e, i)}
            onClick={() => select(m.id)}
          >
            {m.icon === 'picture' ? (
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.6"
                aria-hidden="true"
              >
                <rect x="3" y="4" width="18" height="16" rx="2" />
                <circle cx="9" cy="9" r="1.5" />
                <path d="m4 18 5-5 3 3 4-6 5 6" />
              </svg>
            ) : (
              <Icon name={m.icon} />
            )}
            <span>{m.title}</span>
          </button>
        ))}
      </div>
      {modes.map((m) => (
        <section
          key={m.id}
          role="tabpanel"
          id={'panel-' + m.id}
          aria-labelledby={'mode-' + m.id}
          hidden={current.id !== m.id}
          className="v6-panel"
        >
          {(visited.has(m.id) || m.id === current.id) &&
            (cloudMode ? <CloudModePanel mode={m.id} /> : m.id === 'clips' ? (
              <Ingest embedded />
            ) : m.id === 'podcast' ? (
              <PodcastStudio />
            ) : m.id === 'video' ? (
              <SceneStudio />
            ) : m.id === 'music' ? (
              <MusicVideoStudio />
            ) : (
              <RestyleStudio kind="thumbnail" />
            ))}
        </section>
      ))}
    </div>
  )
}
