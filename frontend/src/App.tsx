import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'

import { Icon } from './components/Icon'
import { Modal } from './components/Modal'
import { WorkspaceContext, type WorkspacePanel } from './workspace'

const PANEL_COPY: Record<WorkspacePanel, { title: string; description: string; items: string[] }> = {
  channels: { title: 'Channel monitoring', description: 'Keep all your source channels in one workspace.', items: ['Channel search and new-upload monitoring are planned for the next integration.', 'You can import an individual YouTube video or upload your own file today.', 'No channel is being monitored by this workspace yet.'] },
  calendar: { title: 'Publishing calendar', description: 'A release schedule for every brand and destination.', items: ['Social publishing is not connected yet.', 'Clips can already be edited, exported, and downloaded.', 'Future schedules will use your selected timezone, including America/Phoenix.'] },
  connections: { title: 'Connected accounts', description: 'Your destination accounts will appear here.', items: ['YouTube · Instagram · Facebook · TikTok', 'No social accounts are connected. No posts will be published from this preview.', 'Official account authorization and publishing integrations are the next step.'] },
  analytics: { title: 'Clip analytics', description: 'Separate a selection score from real audience results.', items: ['Each clip’s current score is an AI ranking aid.', 'Views, watch time, and retention will appear after publishing integrations are connected.', 'A ranking score is not a prediction or guarantee of performance.'] },
  credits: { title: 'Workspace usage', description: 'This version uses the self-hosted clipping engine.', items: ['No credit balance or paid subscription is connected.', 'Processing uses the computer running your worker and your selected model provider.', 'Your provider may charge for model requests. Local models use your own hardware.'] },
  upgrade: { title: 'Premium automation', description: 'The subscription layer is planned around your clipping workflow.', items: ['Source monitoring, multiple brands, scheduling, and customer workspaces.', 'Checkout is not enabled in this version.', 'Plans and billing will be available when the hosted subscription service is connected.'] },
  notifications: { title: 'Activity', description: 'There are no publishing notifications.', items: ['Open a project to see live processing progress.', 'Completed clips remain available in their project.', 'Account and publishing alerts will appear here when those services are connected.'] },
  workspace: { title: 'Your workspace', description: 'A personal clipping workspace, ready for your own footage.', items: ['My projects contains the videos processed by your connected engine.', 'Sample workspace is a clearly labeled visual demonstration.', 'Multiple customer workspaces and team permissions are planned for the hosted version.'] },
  storage: { title: 'Media storage', description: 'Original footage and exports stay with the clipping engine today.', items: ['Google Drive archiving is planned; no Drive account is connected yet.', 'Download completed clips directly from their cards.', 'Each customer will be able to connect their own archive when Drive support is added.'] },
  help: { title: 'Using your clip workspace', description: 'Browse, compare, and finish clips in one place.', items: ['Search filters clip titles, opening hooks, and selection explanations.', 'Click a score to see why a clip was chosen. Unscored quality badges show an em dash.', 'Play previews the rendered video. Scissors opens trimming and captions. Download saves an existing export.', 'Use Ctrl K or Command K to focus search. Press Escape to close a dialog.'] },
}

/** Screenshot-led shell: compact rail and header leave the canvas to the clips. */
export function App() {
  const location = useLocation()
  const previewOnly = import.meta.env.VITE_PREVIEW_MODE === 'true'
  const [search, setSearch] = useState('')
  const [projectTitle, setProjectTitle] = useState('My projects')
  const [panel, setPanel] = useState<WorkspacePanel | null>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const demo = location.pathname === '/demo'

  useEffect(() => { setSearch('') }, [location.pathname])
  useEffect(() => {
    const focusSearch = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        searchRef.current?.focus()
      }
    }
    window.addEventListener('keydown', focusSearch)
    return () => window.removeEventListener('keydown', focusSearch)
  }, [])

  const navLink = (to: string, icon: string, title: string, end = false) => (
    <NavLink to={to} end={end} aria-label={title} title={title} className={({ isActive }) => 'ac-nav-item' + (isActive ? ' is-active' : '')}><Icon name={icon} /><span className="ac-tooltip">{title}</span></NavLink>
  )
  const navPanel = (name: WorkspacePanel, icon: string, title: string) => (
    <button type="button" className="ac-nav-item" onClick={() => setPanel(name)} aria-label={title} title={title}><Icon name={icon} /><span className="ac-tooltip">{title}</span></button>
  )

  return (
    <WorkspaceContext.Provider value={{ search, setSearch, setProjectTitle, openPanel: setPanel, previewOnly }}>
      <div className="ac-shell">
        <aside className="ac-sidebar" aria-label="Workspace navigation">
          <Link to={previewOnly ? '/demo' : '/'} className="ac-logo" aria-label="AutoClip home" title="AutoClip home"><Icon name="panel" /></Link>
          <button className="ac-avatar" onClick={() => setPanel('workspace')} aria-label="Your workspace" title="Your workspace">A</button>
          <nav className="ac-nav" aria-label="Main navigation">
            {navPanel('workspace', 'users', 'Workspace')}
            {navLink('/', 'grid', 'My projects', true)}
            {navLink('/new', 'film', 'New project')}
            {navPanel('channels', 'broadcast', 'Source channels')}
            {navLink('/demo', 'scissors', 'Sample workspace')}
            {navLink('/settings', 'palette', 'Styles and settings')}
            {navLink('/library', 'library', 'Clip library')}
            {navPanel('calendar', 'calendar', 'Publishing calendar')}
            {navPanel('analytics', 'chart', 'Analytics')}
            {navPanel('connections', 'link', 'Connected accounts')}
          </nav>
          <nav className="ac-sidebar-bottom" aria-label="Workspace tools">
            {navLink('/settings', 'flask', 'Model settings')}
            {navPanel('storage', 'database', 'Storage')}
            {navPanel('help', 'book', 'Workspace guide')}
            {navPanel('upgrade', 'gift', 'Premium features')}
            {navPanel('help', 'help', 'Help')}
          </nav>
        </aside>
        <header className="ac-topbar">
          <div className="ac-breadcrumb"><Link to={previewOnly ? '/demo' : '/'}>My projects</Link><span aria-hidden="true">/</span><span className="ac-project-title" title={projectTitle}>{projectTitle}</span></div>
          <label className="ac-search"><Icon name="search" size={16} /><input ref={searchRef} type="search" className="ac-search-input" placeholder="Find clips by title or hook…" aria-label="Find clips by title or hook" value={search} onChange={(event) => setSearch(event.target.value)} /><kbd className="ac-shortcut">⌘K</kbd></label>
          <div className="ac-top-actions">
            <button className="ac-icon-button" onClick={() => setPanel('notifications')} aria-label="Activity" title="Activity"><Icon name="bell" size={17} /></button>
            <button className="ac-credit-button" onClick={() => setPanel('credits')}><Icon name="bolt" size={15} />Credits</button>
            <button className="ac-upgrade-button" onClick={() => setPanel('upgrade')}>Upgrade</button>
          </div>
        </header>
        <main className={'ac-main' + (demo ? ' is-demo' : '')} id="main-content"><Outlet /></main>
        <button className="ac-help-button" onClick={() => setPanel('help')} aria-label="Open help" title="Help"><Icon name="headset" /></button>
        {panel && <Modal title={PANEL_COPY[panel].title} subtitle={PANEL_COPY[panel].description} onClose={() => setPanel(null)}><ul className="ac-info-list">{PANEL_COPY[panel].items.map((item) => <li key={item}>{item}</li>)}</ul>{panel === 'channels' && !previewOnly && <Link className="btn btn-primary" to="/new" onClick={() => setPanel(null)}>Import a video</Link>}</Modal>}
      </div>
    </WorkspaceContext.Provider>
  )
}
