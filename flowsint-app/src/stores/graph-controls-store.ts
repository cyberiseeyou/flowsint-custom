import { create } from 'zustand'
import { persist } from 'zustand/middleware'

type ViewType = 'graph' | 'table' | 'map' | 'relationships'
type LayoutType = 'force' | 'hierarchy' | 'flow'
type SelectionMode = 'lasso' | 'rectangle'

type GraphControlsStore = {
  view: ViewType
  isSelectorModeActive: boolean
  selectionMode: SelectionMode
  currentLayoutType: LayoutType
  /**
   * Lineage parent map (child uuid -> parent uuid) from the last
   * flow layout. Used to emphasize parent->child edges. Session
   * state only (not persisted).
   */
  lineageParents: Record<string, string | null>
  zoomToFit: () => void
  zoomIn: () => void
  zoomOut: () => void
  zoomToSelection: () => void
  centerOnNode: (x: number, y: number) => void
  /** Current camera (center + zoom) for saved views; null when no graph is mounted. */
  getCamera: () => { x: number; y: number; k: number } | null
  /** Restore a saved-view camera. */
  setCamera: (camera: { x: number; y: number; k: number }) => void
  onLayout: (layout: any) => void
  setActions: (actions: Partial<GraphControlsStore>) => void
  refetchGraph: (onSuccess?: () => void) => void
  regenerateLayout: (layoutType: LayoutType) => void
  getViewportCenter: () => { x: number; y: number } | null
  setCurrentLayoutType: (layoutType: LayoutType) => void
  setLineageParents: (parents: Record<string, string | null>) => void
  setView: (view: 'graph' | 'table' | 'map' | 'relationships') => void
  setIsSelectorModeActive: (active: boolean) => void
  setSelectionMode: (mode: SelectionMode) => void
}

export const useGraphControls = create<GraphControlsStore>()(
  persist(
    (set) => ({
      view: 'graph',
      isSelectorModeActive: false,
      selectionMode: 'lasso',
      currentLayoutType: 'force',
      lineageParents: {},
      zoomToFit: () => {},
      zoomIn: () => {},
      zoomOut: () => {},
      zoomToSelection: () => {},
      centerOnNode: () => {},
      getCamera: () => null,
      setCamera: () => {},
      onLayout: () => {},
      setActions: (actions) => set(actions),
      refetchGraph: () => {},
      regenerateLayout: () => {},
      getViewportCenter: () => null,
      setCurrentLayoutType: (layoutType) => set({ currentLayoutType: layoutType }),
      setLineageParents: (parents) => set({ lineageParents: parents }),
      setView: (view) => set({ view }),
      setIsSelectorModeActive: (active) => set({ isSelectorModeActive: active }),
      setSelectionMode: (mode) => set({ selectionMode: mode }),
    }),
    {
      name: 'graph-controls-storage',
      partialize: (state) => ({
        view: state.view,
        currentLayoutType: state.currentLayoutType,
        selectionMode: state.selectionMode
      })
    }
  )
)
