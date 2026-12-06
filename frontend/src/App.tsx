import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Icon } from './components/Icon'
import { Upcoming } from './components/Upcoming'
import './cloud/navigation.css'
import { Modal } from './components/Modal'
import { CampaignAlerts } from './components/CampaignAlerts'
import { ProfileSwitcher } from './studio'
import { WorkspaceContext, type WorkspacePanel } from './workspace'

const pageNames: Record<string, string> = {
  '/new': 'New project', '/projects': 'My projects', '/profiles': 'Profiles & connections', '/drive': 'Google Drive',
  '/rewards': 'Clipping campaigns', '/dropbox': 'Dropbox',
  '/monitoring': 'Channel monitoring',
  '/library': 'Clip library', '/upload': 'Upload queue', '/settings': 'Settings',
}

export function App({cloudMode=false,cloudLabel='My workspace',onCloudSignOut}: {cloudMode?:boolean;cloudLabel?:string;onCloudSignOut?:()=>void}) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  const [projectTitle, setProjectTitle] = useState('Project')
  const [guide, setGuide] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)
  const isReview = pathname.endsWith('/clips')
  const searchable = isReview || pathname === '/projects' || pathname === '/library'
  const title = pageNames[pathname] || (isReview ? projectTitle : 'Project progress')
  const searchLabel = isReview ? 'Find clips by title or hook' : pathname === '/library' ? 'Find clips or projects' : 'Find a project'

  useEffect(() => { setSearch('') }, [pathname])
  useEffect(() => {
    const focus = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && searchRef.current) {
        e.preventDefault()
        searchRef.current.focus()
      }
    }
    window.addEventListener('keydown', focus)
    return () => window.removeEventListener('keydown', focus)
  }, [])

  function openPanel(name: WorkspacePanel) {
    if (name === 'help') setGuide(true)
    if (name === 'workspace' || name === 'connections') navigate('/profiles')
    if (name === 'storage') navigate('/drive')
    if (name === 'calendar') navigate('/upload')
  }
  const link = (to: string, icon: string, label: string) => (
    <NavLink end to={to} aria-label={label} title={label}
      className={({ isActive }) => 'ac-nav-item' + (isActive ? ' is-active' : '')}>
      <Icon name={icon} /><span className="ac-tooltip">{label}</span>
    </NavLink>
  )
  return <WorkspaceContext.Provider value={{ search, setSearch, setProjectTitle, openPanel, previewOnly: cloudMode }}>
    <div className="ac-shell">
      <aside className="ac-sidebar" aria-label="Workspace navigation">
        <Link to="/new" className="ac-logo" aria-label="AutoClip home" title="AutoClip home"><Icon name="clapper" /></Link>
        <nav className="ac-nav" aria-label="Main navigation">
          {link('/new', 'createFilm', 'New project')}
          {link('/projects', 'folder', 'My projects')}
          {link('/library', 'libraryFilm', 'Clip library')}
          <div className="ac-rail-rule" />
          {link('/upload', 'send', 'Upload queue')}
          {link('/rewards', 'campaign', 'Clipping campaigns')}
          {link('/profiles', 'profiles', 'Profiles and connections')}
          {link('/drive', 'drive', 'Google Drive')}
          {link('/dropbox', 'dropbox', 'Dropbox')}
          {link('/monitoring', 'broadcast', 'Channel monitoring')}
          <Upcoming rail icon="chart" label="Analytics" />
        </nav>
        <nav className="ac-sidebar-bottom" aria-label="Workspace tools">
          <Upcoming rail icon="gift" label="Refer a friend" />
          {link('/settings', 'gear', 'Settings')}
          <button type="button" className="ac-nav-item" title="Workspace guide" aria-label="Workspace guide" onClick={() => setGuide(true)}>
            <Icon name="help" /><span className="ac-tooltip">Workspace guide</span>
          </button>
        </nav>
      </aside>
      <header className={'ac-topbar' + (searchable ? ' has-search' : '')}>
        <div className="ac-breadcrumb"><Link to="/projects">Workspace</Link><Icon name="chevron" size={12} /><span className="ac-project-title" title={title}>{title}</span></div>
        {searchable && <label className="ac-search"><Icon name="search" size={16} /><input ref={searchRef} type="search" className="ac-search-input" placeholder={searchLabel} aria-label={searchLabel} value={search} onChange={e => setSearch(e.target.value)} /><kbd className="ac-shortcut">{/Mac/i.test(navigator.platform) ? '⌘' : 'Ctrl'} K</kbd></label>}
        <div className="ac-top-actions">
          <div className="cloud-actions" aria-label="Website features">
            <Upcoming icon="bell" label="Activity" />
            <Upcoming icon="bolt" label="Credits" text />
            <Upcoming icon="plans" label="Upgrade" text />
            {cloudMode ? <button type="button" className="cloud-action" onClick={onCloudSignOut}>Sign out</button> : <Upcoming icon="signIn" label="Sign in" text />}
          </div>
          {cloudMode ? <span className="ac-profile-switch" aria-label="Active profile">{cloudLabel}</span> : <ProfileSwitcher />}
        </div>
      </header>
      <main className="ac-main" id="main-content">{!cloudMode && <CampaignAlerts />}<Outlet /></main>
      {guide && <Modal title="Workspace guide" onClose={() => setGuide(false)}>
        <ul className="ac-info-list">
          <li>Start a project from Google Drive, a YouTube link, or a file on your computer. Track its progress from My projects.</li>
          <li>Open the clip editor to scrub through the video, correct captions, add a watermark, and choose a thumbnail.</li>
          <li>Use the Podcast tab for multi-camera or audio-only episodes. Scene animation regenerates video. Music video builds a storyboard from a song, and Thumbnails works from a selected frame.</li>
          <li><a href="/api/studio/creative-guide" target="_blank" rel="noreferrer">Open the Creative Studio guide ↗</a></li>
          <li>Connect your accounts in Profiles, then choose edited exports and destinations in Upload queue.</li>
        </ul>
      </Modal>}
    </div>
  </WorkspaceContext.Provider>
}
