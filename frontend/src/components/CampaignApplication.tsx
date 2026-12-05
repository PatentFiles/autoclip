import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { request } from '../studio'
type Entry = { target: string; status: string; answers: string }
type Data = {
  required: boolean
  destinations: { key: string; label: string }[]
  applications: Entry[]
}
export function CampaignApplication({
  path,
  url,
}: {
  path: string
  url: string
}) {
  const [open, setOpen] = useState(false),
    [data, setData] = useState<Data | null>(null)
  const [target, setTarget] = useState(''),
    [status, setStatus] = useState('draft'),
    [answers, setAnswers] = useState('')
  const [issue, setIssue] = useState(''),
    [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(false)
  function select(d: Data, key: string) {
    const saved = d.applications.find((a) => a.target === key)
    setTarget(key)
    setStatus(saved?.status ?? 'draft')
    setAnswers(saved?.answers ?? '')
    setNotice('')
  }
  useEffect(() => {
    if (!open) return
    let live = true
    request<Data>(path + '/applications')
      .then((d) => {
        if (live) {
          setData(d)
          select(d, d.destinations[0]?.key || '')
        }
      })
      .catch((e) => {
        if (live) setIssue(e.message)
      })
    return () => {
      live = false
    }
  }, [path, open])
  async function act(fn: () => Promise<void>) {
    setBusy(true)
    setIssue('')
    setNotice('')
    try {
      await fn()
    } catch (e) {
      setIssue(String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="v6-application">
      <button
        className="btn btn-ghost"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {open ? 'Close application' : 'Manage applications'}
      </button>
      {open && (
        <div className="v6-application-body ac-form">
          {issue && <p role="alert">{issue}</p>}
          {!data && !issue && <p role="status">Loading applications…</p>}
          {data && (
            <>
              <label className="studio-check">
                <input
                  type="checkbox"
                  checked={data.required}
                  disabled={busy}
                  onChange={(e) => {
                    const required = e.target.checked
                    void act(async () => {
                      await request(path + '/requirement', 'PUT', { required })
                      setData({ ...data, required })
                    })
                  }}
                />
                Application approval required to publish
              </label>
              {data.destinations.length > 0 ? (
                <>
                  <label>
                    Publishing account
                    <select
                      value={target}
                      onChange={(e) => select(data, e.target.value)}
                    >
                      {data.destinations.map((d) => (
                        <option key={d.key} value={d.key}>
                          {d.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Application answers
                    <textarea
                      rows={4}
                      maxLength={12000}
                      value={answers}
                      onChange={(e) => setAnswers(e.target.value)}
                      placeholder="Prepare your answers for the creator’s application form."
                    />
                  </label>
                  <label>
                    Marketplace status
                    <select
                      value={status}
                      onChange={(e) => setStatus(e.target.value)}
                    >
                      <option value="draft">Draft</option>
                      <option value="applied">
                        Applied · awaiting response
                      </option>
                      <option value="approved">Approved by marketplace</option>
                      <option value="declined">Declined by marketplace</option>
                    </select>
                  </label>
                  <div className="ac-toolbar">
                    <button
                      className="btn btn-primary"
                      disabled={busy}
                      onClick={() =>
                        void act(async () => {
                          await request(path + '/applications', 'PUT', {
                            target,
                            status,
                            answers,
                          })
                          setData({
                            ...data,
                            applications: [
                              ...data.applications.filter(
                                (a) => a.target !== target,
                              ),
                              { target, status, answers },
                            ],
                          })
                          setNotice('Application saved on this computer.')
                        })
                      }
                    >
                      Save application
                    </button>
                    <button
                      className="btn btn-ghost"
                      disabled={!answers || busy}
                      onClick={() =>
                        void act(async () => {
                          await navigator.clipboard.writeText(answers)
                          setNotice('Answers copied.')
                        })
                      }
                    >
                      Copy answers
                    </button>
                    <a href={url} target="_blank" rel="noreferrer">
                      Apply on marketplace ↗
                    </a>
                  </div>
                </>
              ) : (
                <p>
                  <Link to="/profiles">Connect a publishing account</Link> for
                  one of the platforms in the brief.
                </p>
              )}
            </>
          )}
          {notice && <p role="status">{notice}</p>}
        </div>
      )}
    </div>
  )
}
