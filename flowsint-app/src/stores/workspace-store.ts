import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { SerializedDockview } from 'dockview-react'
import {
  migrateWorkspaceStorage,
  type LastPlacements,
  type PanelPlacement
} from '@/components/sketches/workspace/panel-state'
import type { PanelId } from '@/components/sketches/workspace/panel-defs'

/**
 * Persisted dockable-workspace layouts for the sketch page.
 *
 * Layouts are stored per sketch (the layout Mat arranged for that
 * investigation), with a global default used for sketches that have
 * never been arranged. Named presets are built programmatically in
 * `presets.ts`; user-customized arrangements persist here as dockview
 * serialized JSON.
 *
 * Track I5: `lastPlacements` remembers where each hidden panel was
 * last seen per sketch so reopening restores it sensibly. Storage
 * is versioned; `migrate` sanitizes layouts saved before the left
 * menu bar was removed (unknown/`sidebar` panel references are
 * stripped, unusable layouts dropped per sketch — see
 * `panel-state.ts`).
 */
interface WorkspaceStore {
  /** Serialized dockview layout per sketch id. */
  layouts: Record<string, SerializedDockview>
  /** Fallback layout for sketches without their own arrangement. */
  defaultLayout: SerializedDockview | null
  /** Last applied preset name per sketch id (for the status bar). */
  activePreset: Record<string, string>
  /** Last known placement per sketch id, then panel id. */
  lastPlacements: Record<string, LastPlacements>
  /** True while the dock workspace is mounted (graph route). */
  dockActive: boolean
  setLayout: (sketchId: string, layout: SerializedDockview) => void
  setDefaultLayout: (layout: SerializedDockview) => void
  setActivePreset: (sketchId: string, preset: string) => void
  setDockActive: (active: boolean) => void
  clearLayout: (sketchId: string) => void
  setLastPlacement: (
    sketchId: string,
    panelId: PanelId,
    placement: PanelPlacement
  ) => void
  setLastPlacements: (sketchId: string, placements: LastPlacements) => void
  clearPlacements: (sketchId: string) => void
}

export const useWorkspaceStore = create<WorkspaceStore>()(
  persist(
    (set) => ({
      layouts: {},
      defaultLayout: null,
      activePreset: {},
      lastPlacements: {},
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
        }),
      setLastPlacement: (sketchId, panelId, placement) =>
        set((state) => ({
          lastPlacements: {
            ...state.lastPlacements,
            [sketchId]: { ...state.lastPlacements[sketchId], [panelId]: placement }
          }
        })),
      setLastPlacements: (sketchId, placements) =>
        set((state) => ({
          lastPlacements: {
            ...state.lastPlacements,
            [sketchId]: { ...state.lastPlacements[sketchId], ...placements }
          }
        })),
      clearPlacements: (sketchId) =>
        set((state) => {
          const lastPlacements = { ...state.lastPlacements }
          delete lastPlacements[sketchId]
          return { lastPlacements }
        })
    }),
    {
      name: 'workspace-storage',
      version: 2,
      // Persist merges this over the live store (actions survive).
      migrate: (persisted) =>
        migrateWorkspaceStorage(persisted) as unknown as WorkspaceStore,
      partialize: (state) => ({
        layouts: state.layouts,
        defaultLayout: state.defaultLayout,
        activePreset: state.activePreset,
        lastPlacements: state.lastPlacements
      })
    }
  )
)
