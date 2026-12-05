import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { request } from '../studio'
import { StudioSpinner } from './StudioSpinner'

type Member = {
  id: string
  job_id: string
  title: string
  project: string
  has_video: number
}
export type Match = { key: string; evidence: string; a: Member; b: Member }
type Scan = {
  running: boolean
  processed: number
  total: number
  unreadable: number
  finished: string | null
  error: string
  kept: number
  pairs: Match[]
}
const path = '/api/studio/vault'
export function DuplicateReview() {
  const [scan, setScan] = useState<Scan | null>(null)
  const [issue, setIssue] = useState(''),
    [busy, setBusy] = useState(false)
  const refresh = useCallback(async () => {
    setScan(await request<Scan>(path + '/duplicates'))
  }, [])
  useEffect(() => {
    let active = true
    const read = () =>
      request<Scan>(path + '/duplicates')
        .then((s) => {
          if (active) setScan(s)
        })
        .catch((e) => {
          if (active) setIssue(e.message)
        })
    void read()
    const t = setInterval(read, scan?.running ? 1200 : 10000)
    return () => {
      active = false
      clearInterval(t)
    }
  }, [scan?.running])
  async function action(route: string) {
    setBusy(true)
    setIssue('')
    try {
      await request(path + route, 'POST')
      await refresh()
    } catch (e) {
      setIssue(String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="ac-form">
      <header className="v6-heading">
        <div>
          <h1>Duplicate review</h1>
          <p>
            Compare source ranges, exported files, and frames across the clip
            library.
          </p>
        </div>
        <button
          className="btn btn-primary"
          disabled={busy || scan?.running}
          onClick={() => void action('/scan')}
        >
          {scan?.running ? (
            <>
              <StudioSpinner /> Scanning
            </>
          ) : (
            'Scan vault'
          )}
        </button>
      </header>
      {issue && (
        <p role="alert" className="ac-inline-error">
          {issue}
        </p>
      )}
      {scan && (
        <>
          <p role="status">
            {scan.error ||
              (scan.running
                ? 'Compared ' + scan.processed + ' of ' + scan.total + ' clips.'
                : scan.finished
                  ? 'Last scan ' +
                    new Date(scan.finished).toLocaleString() +
                    ' · ' +
                    scan.total +
                    ' clips · ' +
                    scan.pairs.length +
                    ' matches to review.'
                  : 'Ready for the first scan.')}
            {!!scan.unreadable &&
              ' · ' +
                scan.unreadable +
                ' clips had missing media or unavailable visual samples.'}
          </p>
          {scan.pairs.map((pair) => (
            <article key={pair.key} className="ac-panel v6-match">
              <div className="v6-heading">
                <h2>{pair.evidence}</h2>
                <button
                  disabled={busy}
                  className="btn btn-ghost"
                  onClick={() =>
                    void action('/duplicates/' + pair.key + '/keep')
                  }
                >
                  Keep both
                </button>
              </div>
              <div className="v6-pair">
                {[pair.a, pair.b].map((c) => (
                  <Link
                    key={c.id}
                    to={'/jobs/' + c.job_id + '/clips?edit=' + c.id}
                  >
                    {!!c.has_video && (
                      <img
                        loading="lazy"
                        alt=""
                        src={'/api/clips/' + c.id + '/thumbnail'}
                      />
                    )}
                    <strong>{c.title || 'Untitled clip'}</strong>
                    <small>{c.project}</small>
                  </Link>
                ))}
              </div>
            </article>
          ))}
          {!!scan.kept && (
            <button
              className="btn btn-ghost"
              disabled={busy}
              onClick={() => void action('/duplicates/reset')}
            >
              Review kept pairs again ({scan.kept})
            </button>
          )}
        </>
      )}
    </section>
  )
}
