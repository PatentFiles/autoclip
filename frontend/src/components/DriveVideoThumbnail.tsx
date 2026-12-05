import { useState } from 'react'

export type DrivePreview = {
  accountId: string
  fileId: string
  modifiedTime?: string
}

type Props = DrivePreview & {
  profileId: string
  retry?: number
}

export function DriveVideoThumbnail({ profileId, accountId, fileId, modifiedTime, retry = 0 }: Props) {
  const path = '/api/google/profiles/' + encodeURIComponent(profileId)
    + '/connections/' + encodeURIComponent(accountId) + '/files/' + encodeURIComponent(fileId) + '/thumbnail'
  const src = modifiedTime ? path + '?v=' + encodeURIComponent(modifiedTime) : path
  const [failed, setFailed] = useState<{ src: string; retry: number } | null>(null)
  const unavailable = failed?.src === src && failed.retry === retry

  return (
    <span className="drive-thumbnail">
      {unavailable ? <span className="drive-thumbnail-unavailable">Preview unavailable</span> : (
        <img src={src} alt="" loading="lazy" decoding="async" width={160} height={100}
          onError={() => setFailed({ src, retry })} />
      )}
    </span>
  )
}
