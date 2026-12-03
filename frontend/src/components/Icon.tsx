import type { ReactNode, SVGProps } from 'react'

const paths: Record<string, ReactNode> = {
  panel: <><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M9 4v16m4-11 3 3-3 3" /></>,
  grid: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></>,
  film: <><rect x="3" y="3" width="18" height="18" rx="2" /><path d="M7 3v18M17 3v18M3 8h4m-4 8h4M17 8h4m-4 8h4M7 12h10" /></>,
  scissors: <><circle cx="6" cy="6" r="3" /><circle cx="6" cy="18" r="3" /><path d="m8.2 8.2 12.3 12.3M8.2 15.8 20.5 3.5M14 14l-3-3" /></>,
  broadcast: <><path d="M5 5a10 10 0 0 0 0 14M19 5a10 10 0 0 1 0 14M8 8a6 6 0 0 0 0 8m8-8a6 6 0 0 1 0 8" /><circle cx="12" cy="12" r="2" /></>,
  palette: <><path d="M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1.7-3c-.7-1.2 0-2 1.3-2h1a4 4 0 0 0 4-4 9 9 0 0 0-9-9Z" /><circle cx="7.5" cy="10" r=".6" /><circle cx="11" cy="7" r=".6" /><circle cx="16" cy="8" r=".6" /></>,
  library: <path d="M4 4v16M8 4v16m3-15 5 15m-1-16 5 16" />,
  calendar: <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M7 3v4m10-4v4M3 10h18M7 14h2m3 0h2m3 0h1M7 17h2m3 0h2" /></>,
  chart: <path d="M5 20V10m7 10V4m7 16V8" />,
  link: <path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-2 2m3 4a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l2-2" />,
  users: <><circle cx="10" cy="8" r="3" /><path d="M3 21v-3a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v3m2-14v6m-3-3h6" /></>,
  flask: <path d="M9 3h6m-5 0v7L5 19a1.5 1.5 0 0 0 1.3 2h11.4a1.5 1.5 0 0 0 1.3-2l-5-9V3M8 15h8" />,
  database: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v7c0 4 16 4 16 0V5M4 12v7c0 4 16 4 16 0v-7" /></>,
  book: <path d="M12 5C8 2 3 3 3 3v16s5-1 9 2c4-3 9-2 9-2V3s-5-1-9 2Zm0 0v16" />,
  gift: <><rect x="3" y="8" width="18" height="4" rx="1" /><path d="M5 12v9h14v-9M12 8v13M12 8H8a3 3 0 1 1 3-3Zm0 0h4a3 3 0 1 0-3-3Z" /></>,
  help: <><circle cx="12" cy="12" r="9" /><path d="M9.2 9a3 3 0 1 1 5 2c-1.5 1-2.2 1.4-2.2 3m0 3h.01" /></>,
  headset: <><path d="M4 14v-3a8 8 0 0 1 16 0v6a4 4 0 0 1-4 4h-3" /><rect x="3" y="11" width="4" height="7" rx="2" /><rect x="17" y="11" width="4" height="7" rx="2" /></>,
  search: <><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></>,
  bell: <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4" />,
  bolt: <path d="m13 2-9 12h7l-1 8 10-13h-7Z" />,
  play: <path d="m8 5 11 7-11 7Z" />,
  pause: <path d="M8 5v14m8-14v14" />,
  download: <path d="M12 3v12m-4-4 4 4 4-4M4 15v6h16v-6" />,
  check: <path d="m5 12 4 4L19 6" />,
  checkCircle: <><circle cx="12" cy="12" r="9" /><path d="m8 12 3 3 5-6" /></>,
  close: <path d="m6 6 12 12M6 18 18 6" />,
  plus: <path d="M12 4v16M4 12h16" />,
  chevron: <path d="m9 5 7 7-7 7" />,
  sparkles: <path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5ZM20 2v4m-2-2h4" />,
  upload: <path d="M12 16V3m-4 4 4-4 4 4M4 15v6h16v-6" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v6m0-10h.01" /></>,
  settings: <><path d="M4 6h16M4 12h16M4 18h16" /><circle cx="8" cy="6" r="2" /><circle cx="16" cy="12" r="2" /><circle cx="9" cy="18" r="2" /></>,
  refresh: <><path d="M20 4v6h-6M4 20v-6h6M5 9a7 7 0 0 1 12-5l3 6M4 14l3 6a7 7 0 0 0 12-5" /></>,
  cloud: <path d="M6 18a5 5 0 1 1 0-10 7 7 0 0 1 13 1 4.5 4.5 0 0 1-1 9Z" />,
}

/** Consistent line icons, bundled with the app so the workspace works offline. */
export function Icon({ name, size = 18, ...props }: SVGProps<SVGSVGElement> & { name: string; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...props}>{paths[name] ?? paths.info}</svg>
}
