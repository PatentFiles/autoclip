import React, { lazy, Suspense } from 'react'
import ReactDOM from 'react-dom/client'
import { createBrowserRouter, Navigate, RouterProvider } from 'react-router-dom'

import { GoogleDrive } from './pages/GoogleDrive'
import { Profiles } from './pages/Profiles'
import { StudioProvider } from './studio'
import { App } from './App'
import './index.css'
import './workspace.css'
import './studio-layout.css'
import { ClipLibrary } from './pages/ClipLibrary'
import { Rewards } from './pages/Rewards'
import { DropboxLibrary } from './pages/DirectAccounts'
import { ChannelMonitoring } from './pages/ChannelMonitoring'
import { NewProject } from './pages/NewProject'
import './creative-studio.css'
import { JobProgress } from './pages/JobProgress'
import { Projects, PreviewBoundary } from './pages/Projects'
import { Review } from './pages/Review'
import { Settings } from './pages/Settings'
import { UploadQueue } from './pages/UploadQueue'

// Bolt runs Vite's dev server in a browser container. A preview without cloud keys
// should display setup, while a desktop install still opens its local API.
const boltPreview = import.meta.env.DEV && /(?:^|\.)(?:webcontainer-api\.io|webcontainer\.io|stackblitz\.io|bolt\.host)$/.test(location.hostname)
const connectedDesktop = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname) && /^\/online(?:\/|$)/.test(location.pathname)
const hosted = connectedDesktop || import.meta.env.MODE !== 'desktop' && (import.meta.env.MODE === 'cloud' || import.meta.env.VITE_APP_MODE === 'cloud' || boltPreview)
const CloudApp = lazy(() => import('./cloud/CloudApp'))
function desktopRouter() {return createBrowserRouter([
  {
    path: '/',
    element: <StudioProvider><App /></StudioProvider>,
    children: [
      { index: true, element: <Navigate to="/new" replace /> },
      { path: 'monitoring', element: <ChannelMonitoring /> },
      { path: 'projects', element: <Projects /> },
      { path: 'profiles', element: <Profiles /> },
      { path: 'drive', element: <GoogleDrive /> },
      { path: 'new', element: <PreviewBoundary title="New project"><NewProject /></PreviewBoundary> },
      { path: 'demo', element: <Navigate to="/new" replace /> },
      { path: 'library', element: <ClipLibrary /> },
      { path: 'rewards', element: <Rewards /> },
      { path: 'dropbox', element: <DropboxLibrary /> },
      { path: 'upload', element: <UploadQueue /> },
      { path: 'jobs/:jobId', element: <PreviewBoundary title="Project progress"><JobProgress /></PreviewBoundary> },
      { path: 'jobs/:jobId/clips', element: <PreviewBoundary title="Project clips"><Review /></PreviewBoundary> },
      { path: 'settings', element: <PreviewBoundary title="Styles and settings"><Settings /></PreviewBoundary> },
      { path: '*', element: <Navigate to="/new" replace /> },
    ],
  },
])}
const desktop = hosted ? null : desktopRouter()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>{desktop ? <RouterProvider router={desktop} /> : <Suspense fallback={<p role="status">Opening AutoClip…</p>}><CloudApp /></Suspense>}</React.StrictMode>,
)
