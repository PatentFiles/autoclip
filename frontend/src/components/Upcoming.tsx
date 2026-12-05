import { useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from './Icon'

/** Keep a future action discoverable with a pointer, touch, or keyboard without opening a dead end. */
export function Upcoming({
  icon,
  label,
  rail = false,
  text = false,
}: {
  icon: string
  label: string
  rail?: boolean
  text?: boolean
}) {
  const [position, setPosition] = useState<{ left: number; top: number }>()
  const element = useRef<HTMLButtonElement>(null)
  const id = useId()
  const show = () => {
    const rect = element.current?.getBoundingClientRect()
    if (rect)
      setPosition({
        left: rail
          ? rect.right + 9
          : Math.max(8, Math.min(innerWidth - 194, rect.right - 182)),
        top: Math.min(innerHeight - 53, rail ? rect.top : rect.bottom + 8),
      })
  }
  return (
    <>
      <button
        ref={element}
        type="button"
        aria-disabled="true"
        aria-label={label + ', coming soon'}
        aria-describedby={position ? id : undefined}
        className={rail ? 'ac-nav-item ac-pending' : 'cloud-action ac-pending'}
        onFocus={show}
        onBlur={() => setPosition(undefined)}
        onPointerEnter={show}
        onPointerLeave={() => setPosition(undefined)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') setPosition(undefined)
        }}
      >
        <Icon name={icon} size={rail ? 20 : 15} />
        {text && <span>{label}</span>}
      </button>
      {position &&
        createPortal(
          <span id={id} role="tooltip" style={position} className="cloud-hint">
            <strong>{label}</strong>
            <small>Coming soon</small>
          </span>,
          document.body,
        )}
    </>
  )
}
