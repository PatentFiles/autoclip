import { useEffect, useState } from 'react'
import { request, type Clip } from '../api'
import { currentVersions } from '../exportVersions'

type Frame = { frame: number; seconds: number }
type Props = { clip: Clip; disabled: boolean }

export function MediaArtwork({ clip, disabled }: Props) {
  const versions = currentVersions(clip)
  const [choice, setChoice] = useState('')
  const active = versions.find(item => item.id === choice) || versions[0]
  return <details className="rounded-lg border border-ink-800 p-3">
    <summary className="cursor-pointer text-sm font-medium text-ink-200">Thumbnail for this export</summary>
    {!active ? <p className="mt-2 text-sm text-ink-400">Render the clip to choose a frame from the finished video.</p> :
      <div className="mt-3 space-y-3">
        {versions.length > 1 && <label className="block text-sm">Export version
          <select className="field mt-1" value={active.id} onChange={event => setChoice(event.target.value)}>
            {versions.map(item => <option key={item.id} value={item.id}>{item.intro_name || 'Clip without intro'}</option>)}
          </select>
        </label>}
        <CoverForm key={active.id} exportId={active.id} disabled={disabled} />
      </div>}
  </details>
}

function CoverForm({ exportId, disabled }: { exportId: string; disabled: boolean }) {
  const base = `/api/exports/${encodeURIComponent(exportId)}`
  const [frames, setFrames] = useState<Frame[]>([])
  const [choice, setChoice] = useState<number | null>(null)
  const [headline, setHeadline] = useState('')
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState('')
  const [prompt, setPrompt] = useState('Natural editorial portrait with clear lighting and accurate facial features')
  const [revision, setRevision] = useState('')
  const [version, setVersion] = useState<number | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    void request<{ version: number | null }>(base + '/cover-info')
      .then(result => { if (active) setVersion(result.version) })
      .catch(cause => { if (active) setError(String(cause)) })
    return () => { active = false }
  }, [base])

  async function run(label: string, action: () => Promise<void>) {
    setBusy(label)
    setError('')
    try { await action() } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)) }
    finally { setBusy('') }
  }

  const findFrames = () => run('Finding frames', async () => {
    const options = await request<Frame[]>(base + '/cover-frames', { method: 'POST' })
    setFrames(options)
    setChoice(options[0]?.frame ?? null)
    setRevision('')
  })
  const discoverModels = () => run('Checking local models', async () => {
    const result = await request<{ models: string[] }>('/api/covers/local-models')
    setModels(result.models)
    if (!result.models.length) setError('Add an SD 1.5 or SDXL checkpoint to your local ComfyUI installation.')
  })
  const generate = () => run(model ? 'Generating with local AI' : 'Generating thumbnail', async () => {
    const result = await request<{ revision: string }>(base + '/cover-preview', {
      method: 'POST', body: JSON.stringify({ frame: choice, headline, mode: model ? 'local_ai' : 'frame', checkpoint: model, prompt }),
    })
    setRevision(result.revision)
  })
  const save = () => run('Saving thumbnail', async () => {
    const result = await request<{ version: number }>(base + '/cover/' + revision, { method: 'PUT' })
    setVersion(result.version)
    setRevision('')
  })

  return <fieldset disabled={disabled || !!busy} className="min-w-0 space-y-3 border-0 p-0 text-sm">
    {version && <div className="space-y-2">
      <img src={base + '/cover?v=' + version} className="max-h-40 max-w-full rounded object-contain" alt="Saved thumbnail" />
      <a className="text-sodium-500 underline" href={base + '/cover?v=' + version} download>Download saved JPEG</a>
      <button className="btn btn-ghost ml-2" type="button" onClick={() => void run('Removing thumbnail', async () => {
        await request(base + '/cover', { method: 'DELETE' })
        setVersion(null)
      })}>Remove thumbnail</button>
    </div>}
    <button className="btn btn-ghost" type="button" onClick={() => void findFrames()}>Find frames from video</button>
    {frames.length > 0 && <>
      <div className="grid grid-cols-4 gap-2" role="group" aria-label="Ranked frames">
        {frames.map((item, index) => <button type="button" key={item.frame}
          className={`rounded border p-1 ${choice === item.frame ? 'border-sodium-500' : 'border-ink-800'}`}
          aria-pressed={choice === item.frame} onClick={() => { setChoice(item.frame); setRevision('') }}>
          <img src={base + '/frames/' + item.frame} alt={`Rank ${index + 1}, ${item.seconds} seconds`} className="mx-auto max-h-24 object-contain" />
          <span className="text-xs">{item.seconds.toFixed(1)}s</span>
        </button>)}
      </div>
      <label className="block">Headline (optional)
        <input value={headline} maxLength={96} className="field mt-1" onChange={e => { setHeadline(e.target.value); setRevision('') }} />
      </label>
      <details>
        <summary className="cursor-pointer text-ink-300">Local AI styling (optional)</summary>
        <p className="my-2 text-xs text-ink-400">Requires ComfyUI running on this computer on port 8188 with an SD 1.5 or SDXL checkpoint.</p>
        <button type="button" className="btn btn-ghost" onClick={() => void discoverModels()}>Check installed models</button>
        {models.length > 0 && <label className="mt-2 block">Image model
          <select className="field mt-1" value={model} onChange={e => { setModel(e.target.value); setRevision('') }}>
            <option value="">Use original frame</option>
            {models.map(m => <option key={m}>{m}</option>)}
          </select>
        </label>}
        {model && <label className="mt-2 block">Style instructions
          <textarea className="field mt-1" maxLength={500} value={prompt} onChange={e => { setPrompt(e.target.value); setRevision('') }} />
        </label>}
      </details>
      <button type="button" className="btn btn-ghost" disabled={choice === null || (!!model && !prompt.trim())} onClick={() => void generate()}>Generate preview</button>
      {revision && <div className="space-y-2">
        <img className="max-h-48 max-w-full rounded object-contain" src={base + '/cover-preview/' + revision} alt="Generated thumbnail preview" />
        <button type="button" className="btn btn-primary" onClick={() => void save()}>Use this thumbnail</button>
      </div>}
    </>}
    {busy && <p role="status" className="text-ink-400">{busy}…</p>}
    {error && <p role="alert" className="text-red-300">{error}</p>}
  </fieldset>
}
