import { useState } from 'react'
import { RestyleStudio } from './RestyleStudio'

export function SceneStudio() {
  const [effects, setEffects] = useState(false)
  const [visitedEffects, setVisitedEffects] = useState(false)
  return (
    <>
      <div className="cinema-switch" role="group" aria-label="Scene workflow">
        <button
          className="btn btn-ghost"
          type="button"
          aria-pressed={!effects}
          onClick={() => setEffects(false)}
        >
          Generate animation
        </button>
        <button
          className="btn btn-ghost"
          type="button"
          aria-pressed={effects}
          onClick={() => {
            setVisitedEffects(true)
            setEffects(true)
          }}
        >
          Frame effects
        </button>
      </div>
      <div hidden={effects}>
        <RestyleStudio kind="motion" />
      </div>
      {visitedEffects && (
        <div hidden={!effects}>
          <RestyleStudio kind="video" />
        </div>
      )}
    </>
  )
}
