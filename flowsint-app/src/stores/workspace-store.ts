import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { SerializedDockview } from 'dockview-react'

/**
 * Persisted dockable-workspace layouts for the sketch page.
 *
 * Layouts are stored per sketch (the layout Mat arranged for that
 * investigation), with a global default used for sketches that have
 * never been arranged. Named presets are built programmatically in
 * `presets.ts`; user-customized arrangements persist here as dockview
 * serialized JSON.
 */
interface WorkspaceStore {
  /** Serialized dockview layout per sketch id. */
  layouts: Record<string, SerializedDockview>
  /** Fallback layout for sketches without their own arrangement. */
  defaultLayout: SerializedDockview | null
  /** Last applied preset name per sketch id (for the status bar). */
  activePreset: Record<string, string>
  /** True while the dock workspace is mounted (graph route). */
  dockActive: boolean
  setLayout: (sketchId: string, layout: SerializedDockview) => void
  setDefaultLayout: (layout: SerializedDockview) => void
  setActivePreset: (sketchId: string, preset: string) => void
  setDockActive: (active: boolean) => void
  clearLayout: (sketchId: string) => void
}

export const useWorkspaceStore = create<WorkspaceStore>()(
  persist(
    (set) => ({
      layouts: {},
      defaultLayout: null,
      activePreset: {},
      dockActive: false,
      setLayout: (sketchId, layout) =>
        set((state) => ({ layouts: { ...state.layouts, [sketchId]: layout } })),
      setDefaultLayout: (layout) => set({ defaultLayout: layout }),
      setActivePreset: (sketchId, preset) =>
        set((state) => ({ activePreset: { ...state.activePreset, [sketchId]: preset } })),
      setDockActive: (active) => set({ dockActive: active }),
      clearLayout: (sketchId) =>
        set((state) => {
          const layouts = { ...state.layouts }
          delete layouts[sketchId]
          return { layouts }
        })
    }),
    {
      name: 'workspace-storage',
      partialize: (state) => ({
        layouts: state.layouts,
        defaultLayout: state.defaultLayout,
        activePreset: state.activePreset
      })
    }
  )
)
