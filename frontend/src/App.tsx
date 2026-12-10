import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Icon } from './components/Icon'
import { Upcoming } from './components/Upcoming'
import './cloud/navigation.css'
import { Modal } from './components/Modal'
import { CampaignAlerts } from './components/CampaignAlerts'
import { ProfileSwitcher } from './studio'
import { WorkspaceContext, type WorkspacePanel } from './workspace'
import { HeaderCredits } from './cloud/CloudAccount'
import { CloudNotifications } from './cloud/CloudNotifications'
import './cloud/feature-pages.css'
import { websiteUrl } from './cloud/Compute'

const pageNames: Record<string, string> = {
  '/new': 'New project', '/projects': 'My projects', '/profiles': 'Profiles & connections', '/drive': 'Google Drive',
  '/rewards': 'Clipping campaigns', '/dropbox': 'Dropbox',
  '/monitoring': 'Channel monitoring',
  '/library': 'Clip library', '/upload': 'Upload queue', '/settings': 'Settings',
  '/processing':'Processing & desktop apps','/billing':'Plans & credits','/referrals':'Refer a friend',
  '/integrations':'Integrations','/socials':'Social accounts',
}

export function App({cloudMode=false,cloudLabel='My workspace',onCloudSignOut}: {cloudMode?:boolean;cloudLabel?:string;onCloudSignOut?:()=>void}) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  const [projectTitle, setProjectTitle] = useState('Project')
  const [guide, setGuide] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [mobile, setMobile] = useState(() => window.matchMedia('(max-width: 720px)').matches)
  const menuButton = useRef<HTMLButtonElement>(null)
  const drawer = useRef<HTMLElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const isReview = pathname.endsWith('/clips')
  const searchable = isReview || pathname === '/projects' || pathname === '/library'
  const title = pageNames[pathname] || (isReview ? projectTitle : 'Project progress')
  const searchLabel = isReview ? 'Find clips by title or hook' : pathname === '/library' ? 'Find clips or projects' : 'Find a project'

  useEffect(() => { setSearch(''); setMenuOpen(false) }, [pathname])
  useEffect(() => {
    // A visually hidden navigation rail must also be removed from tab order.
    drawer.current?.toggleAttribute('inert', mobile && !menuOpen)
  }, [mobile, menuOpen])
  useEffect(() => {
    const media = window.matchMedia('(max-width: 720px)')
    const changed = () => { setMobile(media.matches); if (!media.matches) setMenuOpen(false) }
    changed()
    media.addEventListener('change', changed)
    return () => media.removeEventListener('change', changed)
  }, [])
  useEffect(() => {
    if (!mobile || !menuOpen) return
    const original = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const previousFocus = document.activeElement as HTMLElement | null
    const first = drawer.current?.querySelector<HTMLElement>('button:not([disabled]), a[href]')
    first?.focus()
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setMenuOpen(false)
        menuButton.current?.focus()
        return
      }
      if (event.key !== 'Tab' || !drawer.current) return
      const items = [...drawer.current.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled])'
      )].filter(el => el.getClientRects().length > 0)
      if (!items.length) return
      if (event.shiftKey && document.activeElement === items[0]) {
        event.preventDefault()
        items[items.length - 1].focus()
      } else if (!event.shiftKey && document.activeElement === items[items.length - 1]) {
        event.preventDefault()
        items[0].focus()
      }
    }
    document.addEventListener('keydown', keyboard)
    return () => {
      document.body.style.overflow = original
      document.removeEventListener('keydown', keyboard)
      if (previousFocus?.isConnected) previousFocus.focus()
    }
  }, [menuOpen, mobile])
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
      {mobile && menuOpen && <button type="button" className="ac-mobile-backdrop"
        aria-label="Close navigation menu" onClick={() => setMenuOpen(false)} />}
      <aside id="ac-workspace-drawer" ref={drawer}
        className={'ac-sidebar'+(menuOpen ? ' is-open' : '')}
        aria-label="Workspace navigation" aria-hidden={mobile && !menuOpen}>
        <div className="ac-mobile-drawer-header">
          <strong>AutoClip <span>Workspace</span></strong>
          <button type="button" className="ac-mobile-close" aria-label="Close menu"
            onClick={() => { setMenuOpen(false);menuButton.current?.focus() }}>
            <Icon name="close" size={21}/></button>
        </div>
        <Link to="/new" className="ac-logo" aria-label="AutoClip home" title="AutoClip home"
          onClick={() => setMenuOpen(false)}><Icon name="clapper" /></Link>
        <nav className="ac-nav" aria-label="Main navigation" onClick={() => setMenuOpen(false)}>
          {link('/new', 'createFilm', 'New project')}
          {link('/projects', 'folder', 'My projects')}
          {link('/library', 'libraryFilm', 'Clip library')}
          <div className="ac-rail-rule" />
          {link('/upload', 'send', 'Upload queue')}
          {link('/rewards', 'campaign', 'Clipping campaigns')}
          {link('/profiles', 'profiles', 'Profiles and connections')}
          {cloudMode && link('/integrations', 'link', 'Integrations')}
          {link('/drive', 'drive', 'Google Drive')}
          {link('/dropbox', 'dropbox', 'Dropbox')}
          {link('/monitoring', 'broadcast', 'Channel monitoring')}
          <Upcoming rail icon="chart" label="Analytics" />
        </nav>
        <nav className="ac-sidebar-bottom" aria-label="Workspace tools" onClick={() => setMenuOpen(false)}>
          {cloudMode ? link('/referrals','gift','Refer a friend') : <Upcoming rail icon="gift" label="Refer a friend" />}
          {cloudMode ? link('/processing', 'bolt', 'Processing & desktop apps') : <a className="ac-nav-item" href="/online#/processing" aria-label="Connected workspace" title="Connected workspace"><Icon name="cloud"/><span className="ac-tooltip">Connected workspace</span></a>}
          {!cloudMode && <a className="ac-nav-item" href={websiteUrl} target="_blank" rel="noreferrer" aria-label="Open website" title="Open website"><Icon name="link"/><span className="ac-tooltip">Open website</span></a>}
          {link('/settings', 'gear', 'Settings')}
          <button type="button" className="ac-nav-item" title="Workspace guide" aria-label="Workspace guide" onClick={() => setGuide(true)}>
            <Icon name="help" /><span className="ac-tooltip">Workspace guide</span>
          </button>
        </nav>
        <div className="ac-mobile-account">
          <span className="ac-mobile-profile-name" title={cloudLabel}>
            {cloudMode ? cloudLabel : 'Desktop workspace'}</span>
          {cloudMode && <button type="button" onClick={() => {setMenuOpen(false);onCloudSignOut?.()}}>
            <Icon name="signIn" size={17}/> Sign out</button>}
        </div>
      </aside>
      <header className={'ac-topbar' + (searchable ? ' has-search' : '')}>
        <button ref={menuButton} className="ac-mobile-menu-button" type="button"
          aria-label={menuOpen ? 'Close navigation menu' : 'Open navigation menu'}
          aria-expanded={menuOpen} aria-controls="ac-workspace-drawer"
          onClick={() => setMenuOpen(open => !open)}>
          <Icon name={menuOpen ? 'close' : 'menu'} size={23}/>
        </button>
        <div className="ac-breadcrumb"><Link to="/projects">Workspace</Link><Icon name="chevron" size={12} /><span className="ac-project-title" title={title}>{title}</span></div>
        {searchable && <label className="ac-search"><Icon name="search" size={16} /><input ref={searchRef} type="search" className="ac-search-input" placeholder={searchLabel} aria-label={searchLabel} value={search} onChange={e => setSearch(e.target.value)} /><kbd className="ac-shortcut">{/Mac/i.test(navigator.platform) ? '⌘' : 'Ctrl'} K</kbd></label>}
        <div className="ac-top-actions">
          <div className="cloud-actions" aria-label="Website features">
            {cloudMode ? <CloudNotifications /> : <Upcoming icon="bell" label="Activity" />}
            {cloudMode ? <HeaderCredits /> : <Upcoming icon="bolt" label="Credits" text />}
            {cloudMode ? <Link to="/billing" className="cloud-action"><Icon name="plans" />Upgrade</Link> : <Upcoming icon="plans" label="Upgrade" text />}
            {cloudMode ? <button type="button" className="cloud-action" onClick={onCloudSignOut}>Sign out</button> : <a className="cloud-action" href="/online"><Icon name="signIn"/>Sign in</a>}
          </div>
          {cloudMode ? <span className="ac-profile-switch" aria-label="Active profile">{cloudLabel}</span> : <ProfileSwitcher />}
        </div>
      </header>
      <main className="ac-main" id="main-content">{!cloudMode && <CampaignAlerts />}<Outlet /></main>
      {guide && <Modal title="Workspace guide" onClose={() => setGuide(false)}>
        {cloudMode ? <ul className="ac-info-list">
          <li><Link to="/new" onClick={() => setGuide(false)}>Create a project</Link> from a YouTube link or a saved source. Projects appear in My projects.</li>
          <li><Link to="/integrations" onClick={() => setGuide(false)}>Connect Google Drive, Dropbox or YouTube</Link>. Choose the Social accounts tab to connect a publishing destination.</li>
          <li><Link to="/monitoring" onClick={() => setGuide(false)}>Track a YouTube channel</Link> to discover new videos. Automatic monitoring needs the hosted API.</li>
          <li><Link to="/upload" onClick={() => setGuide(false)}>Upload queue</Link> holds your planned exports and releases. Publishing requires an authorized social account and processing service.</li>
          <li><Link to="/processing" onClick={() => setGuide(false)}>Processing & desktop apps</Link> connects your Windows PC or Mac and lets you choose local CPU/GPU or online cloud processing for each edit.</li>
          <li><Link to="/billing" onClick={() => setGuide(false)}>Plans & credits</Link> shows your live balance, paid tiers and billing options.</li>
          <li><Link to="/referrals" onClick={() => setGuide(false)}>Refer a friend</Link> to create your shareable link and invite other creators.</li>
        </ul> : <ul className="ac-info-list">
          <li>Start a project from Google Drive, a YouTube link, or a file on your computer. Track its progress from My projects.</li>
          <li>Open the clip editor to scrub through the video, correct captions, add a watermark, and choose a thumbnail.</li>
          <li>Build multi-camera or audio-only shows in Podcast. Open the <a href="/online#/new?mode=music">connected Music Video Studio</a> to arrange your existing footage around a song. Connected projects need an internet connection for account and media synchronization.</li>
          <li><a href="/api/studio/creative-guide" target="_blank" rel="noreferrer">Open the Creative Studio guide ↗</a></li>
          <li>Connect your accounts in Profiles, then choose edited exports and destinations in Upload queue.</li>
        </ul>}
      </Modal>}
    </div>
  </WorkspaceContext.Provider>
}
