import { createContext, useContext } from 'react'

export type WorkspacePanel = 'channels' | 'calendar' | 'connections' | 'analytics' | 'credits' | 'upgrade' | 'notifications' | 'help' | 'workspace' | 'storage'

export interface WorkspaceContextValue {
  search: string
  setSearch: (value: string) => void
  setProjectTitle: (value: string) => void
  openPanel: (panel: WorkspacePanel) => void
  previewOnly: boolean
}

export const WorkspaceContext = createContext<WorkspaceContextValue | null>(null)

export function useWorkspace() {
  const value = useContext(WorkspaceContext)
  if (!value) throw new Error('Workspace components must be rendered inside App.')
  return value
}
