import { useId, useLayoutEffect, useRef, type ReactNode } from 'react'

interface ModalProps {
  title: string
  subtitle?: string
  children: ReactNode
  onClose: () => void
  className?: string
}

/** Native modal dialogs supply focus trapping, inert background content and
 * focus restoration without a second, competing keyboard implementation. */
export function Modal({ title, subtitle, children, onClose, className = '' }: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const subtitleId = useId()

  useLayoutEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return

    // A card may still be playing when its editor or score is opened. Native
    // modality makes the background inert, but does not stop its media audio.
    document.querySelectorAll<HTMLVideoElement>('video[data-clip-preview]').forEach((video) => {
      if (!dialog.contains(video)) video.pause()
    })

    const previousOverflow = document.body.style.overflow
    if (!dialog.open) dialog.showModal()
    document.body.style.overflow = 'hidden'

    return () => {
      // Layout cleanup closes before DOM removal, allowing the native dialog
      // to return focus to the control that opened it.
      dialog.close()
      document.body.style.overflow = previousOverflow
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      className={`ac-modal ${className}`.trim()}
      aria-labelledby={titleId}
      aria-describedby={subtitle ? subtitleId : undefined}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        // A click in the dialog's padding is not a backdrop click. Checking
        // bounds also avoids closing while interacting with an empty panel.
        if (event.target !== event.currentTarget) return
        const bounds = event.currentTarget.getBoundingClientRect()
        if (
          event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom
        ) onClose()
      }}
    >
      <header className="ac-modal-header">
        <div className="min-w-0">
          <h2 id={titleId}>{title}</h2>
          {subtitle && <p id={subtitleId}>{subtitle}</p>}
        </div>
        <button type="button" className="ac-modal-close" onClick={onClose} aria-label="Close dialog">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="m6 6 12 12M18 6 6 18" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
          </svg>
        </button>
      </header>
      <div className="ac-modal-content">{children}</div>
    </dialog>
  )
}
