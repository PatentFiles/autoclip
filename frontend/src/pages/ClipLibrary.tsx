import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, formatDuration } from '../api'
import { request } from '../studio'
import { useWorkspace } from '../workspace'
import { DuplicateReview } from '../components/DuplicateReview'
import { Projects } from './Projects'

type Item = {
  id: string
  job_id: string
  title: string
  project: string
  has_video: number
  duration: number
  export_id: string | null
}
type Page = { items: Item[]; total: number }
export function ClipLibrary() {
  const [params, setParams] = useSearchParams()
  const duplicate = params.get('view') === 'duplicates'
  const byProject = params.get('view') === 'projects'
  return (
    <>
      <div className="ac-toolbar library-mode" aria-label="Library view">
        <button
          className={'btn ' + (!byProject && !duplicate ? 'btn-primary' : 'btn-ghost')}
          aria-pressed={!byProject && !duplicate}
          onClick={() => setParams({})}
        >
          Clips
        </button>
        <button
          className={'btn ' + (byProject ? 'btn-primary' : 'btn-ghost')}
          aria-pressed={byProject}
          onClick={() => setParams({ view: 'projects' })}
        >
          By project
        </button>
        <button className={'btn '+(duplicate?'btn-primary':'btn-ghost')} aria-pressed={duplicate} onClick={()=>setParams({view:'duplicates'})}>Duplicate review</button>
      </div>
      {duplicate ? <DuplicateReview /> : byProject ? <Projects library /> : <ClipShelf />}
    </>
  )
}
function ClipShelf() {
  const { search, setProjectTitle } = useWorkspace()
  const [page, setPage] = useState(0),
    [query, setQuery] = useState(search),
    [list, setList] = useState<Page>({ items: [], total: 0 })
  const [loading, setLoading] = useState(true),
    [error, setError] = useState(''),
    [reload, setReload] = useState(0)
  const [editing, setEditing] = useState(''),
    [title, setTitle] = useState(''),
    [saving, setSaving] = useState(false)
  useEffect(() => setProjectTitle('Clip library'), [setProjectTitle])
  useEffect(() => {
    const t = setTimeout(() => {
      setQuery(search)
      setPage(0)
    }, 180)
    return () => clearTimeout(t)
  }, [search])
  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    request<Page>(
      '/api/library/clips?offset=' +
        page * 48 +
        '&q=' +
        encodeURIComponent(query),
    )
      .then((r) => {
        if (active) {
          if (page && page * 48 >= r.total)
            setPage(Math.max(0, Math.ceil(r.total / 48) - 1))
          else setList(r)
        }
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [page, query, reload])
  return (
    <section className="ac-wide-library">
      <div className="ac-page-heading">
        <h1>Clip library ({list.total})</h1>
        <Link className="btn btn-ghost" to="/new">
          New project
        </Link>
      </div>
      {error && (
        <p className="ac-inline-error" role="alert">
          {error}{' '}
          <button
            className="btn btn-quiet"
            onClick={() => setReload((r) => r + 1)}
          >
            Retry
          </button>
        </p>
      )}
      {loading ? (
        <p role="status">Loading clips…</p>
      ) : !list.items.length ? (
        <p>
          {query
            ? 'No matching clips.'
            : 'Clips from finished projects will appear here.'}
        </p>
      ) : (
        <div className="library-grid">
          {list.items.map((c) => (
            <article className="library-card" key={c.id}>
              <Link
                className="library-poster"
                to={'/jobs/' + c.job_id + '/clips?edit=' + c.id}
                aria-label={'Edit ' + c.title}
              >
                {c.has_video ? (
                  <img
                    alt=""
                    loading="lazy"
                    src={
                      '/api/clips/' +
                      c.id +
                      '/thumbnail' +
                      (c.export_id
                        ? '?export_id=' + encodeURIComponent(c.export_id)
                        : '')
                    }
                    onError={(e) => {
                      e.currentTarget.hidden = true
                    }}
                  />
                ) : (
                  <span>Audio</span>
                )}
                <small>{formatDuration(c.duration)}</small>
              </Link>
              <div className="library-copy">
                <Link to={'/jobs/' + c.job_id + '/clips'}>{c.project}</Link>
                {editing === c.id ? (
                  <form
                    onSubmit={async (e) => {
                      e.preventDefault()
                      if (!title.trim() || saving) return
                      setSaving(true)
                      try {
                        const result = await api.patchClip(c.id, {
                          title: title.trim(),
                        })
                        setList((p) => ({
                          ...p,
                          items: p.items.map((x) =>
                            x.id === c.id ? { ...x, title: result.title } : x,
                          ),
                        }))
                        setEditing('')
                      } catch (e) {
                        setError(String(e))
                      } finally {
                        setSaving(false)
                      }
                    }}
                  >
                    <label>
                      Clip name
                      <input
                        className="field"
                        autoFocus
                        value={title}
                        maxLength={250}
                        onChange={(e) => setTitle(e.target.value)}
                      />
                    </label>
                    <div className="ac-toolbar">
                      <button
                        className="btn btn-primary"
                        disabled={saving || !title.trim()}
                      >
                        Save
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost"
                        onClick={() => setEditing('')}
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    <h2>{c.title || 'Untitled clip'}</h2>
                    <div className="ac-toolbar">
                      <Link
                        className="btn btn-ghost"
                        to={'/jobs/' + c.job_id + '/clips?edit=' + c.id}
                      >
                        Edit clip
                      </Link>
                      <button
                        className="btn btn-quiet"
                        onClick={() => {
                          setEditing(c.id)
                          setTitle(c.title)
                        }}
                      >
                        Rename
                      </button>
                    </div>
                  </>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
      {list.total > 48 && (
        <div className="ac-toolbar library-pager">
          <button
            className="btn btn-ghost"
            disabled={!page || loading}
            onClick={() => setPage((p) => p - 1)}
          >
            Previous
          </button>
          <span>
            Page {page + 1} of {Math.ceil(list.total / 48)}
          </span>
          <button
            className="btn btn-ghost"
            disabled={(page + 1) * 48 >= list.total || loading}
            onClick={() => setPage((p) => p + 1)}
          >
            Next
          </button>
        </div>
      )}
    </section>
  )
}
