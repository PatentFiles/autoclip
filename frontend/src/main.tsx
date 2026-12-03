import React from 'react'
import ReactDOM from 'react-dom/client'
import { createBrowserRouter, Navigate, RouterProvider } from 'react-router-dom'

import { App } from './App'
import './index.css'
import './workspace.css'
import { Demo } from './pages/Demo'
import { Ingest } from './pages/Ingest'
import { JobProgress } from './pages/JobProgress'
import { Projects, PreviewBoundary } from './pages/Projects'
import { Review } from './pages/Review'
import { Settings } from './pages/Settings'

const previewOnly = import.meta.env.VITE_PREVIEW_MODE === 'true'
const router = createBrowserRouter([
  {
    path: '/',
    element: <App />,
    children: [
      { index: true, element: previewOnly ? <Navigate to="/demo" replace /> : <Projects /> },
      { path: 'new', element: <PreviewBoundary title="New project"><Ingest /></PreviewBoundary> },
      { path: 'demo', element: <Demo /> },
      { path: 'library', element: <Projects library /> },
      { path: 'jobs/:jobId', element: <PreviewBoundary title="Project progress"><JobProgress /></PreviewBoundary> },
      { path: 'jobs/:jobId/clips', element: <PreviewBoundary title="Project clips"><Review /></PreviewBoundary> },
      { path: 'settings', element: <PreviewBoundary title="Styles and settings"><Settings /></PreviewBoundary> },
      { path: '*', element: <Navigate to="/" replace /> },
    ],
  },
])

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode><RouterProvider router={router} /></React.StrictMode>,
)
