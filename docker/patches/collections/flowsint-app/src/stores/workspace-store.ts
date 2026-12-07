import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { SerializedDockview } from 'dockview-react'
import {
  migrateWorkspaceStorage,
  type LastPlacements,
  type PanelPlacement
} from '@/components/sketches/workspace/panel-state'
import {
  sanitizeHiddenRegions,
  type DockRegionId,
  type HiddenRegions,
  type RegionSnapshot
} from '@/components/sketches/workspace/group-state'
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
 *
 * Panel groups: `hiddenRegions` stores the hide-time snapshot of
 * each hidden left/right/bottom dock group per sketch (see
 * `group-state.ts`). The persisted `layouts` entry always holds
 * the visible layout; a hidden group's panels live only in its
 * snapshot until the group is shown again, so group visibility
 * survives reloads exactly like panel arrangements do.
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
  /** Hidden dock-group snapshots per sketch id, then region. */
  hiddenRegions: Record<string, HiddenRegions>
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
  setHiddenRegion: (
    sketchId: string,
    region: DockRegionId,
    snapshot: RegionSnapshot | null
  ) => void
  setHiddenRegions: (sketchId: string, hidden: HiddenRegions) => void
  clearHiddenRegions: (sketchId: string) => void
}

export const useWorkspaceStore = create<WorkspaceStore>()(
  persist(
    (set) => ({
      layouts: {},
      defaultLayout: null,
      activePreset: {},
      lastPlacements: {},
      hiddenRegions: {},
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
        }),
      setHiddenRegion: (sketchId, region, snapshot) =>
        set((state) => {
          const hidden = { ...state.hiddenRegions[sketchId] }
          if (snapshot) {
            hidden[region] = snapshot
          } else {
            delete hidden[region]
          }
          return {
            hiddenRegions: { ...state.hiddenRegions, [sketchId]: hidden }
          }
        }),
      setHiddenRegions: (sketchId, hidden) =>
        set((state) => ({
          hiddenRegions: { ...state.hiddenRegions, [sketchId]: hidden }
        })),
      clearHiddenRegions: (sketchId) =>
        set((state) => {
          const hiddenRegions = { ...state.hiddenRegions }
          delete hiddenRegions[sketchId]
          return { hiddenRegions }
        })
    }),
    {
      name: 'workspace-storage',
      version: 3,
      // Persist merges this over the live store (actions survive).
      migrate: (persisted) =>
        ({
          ...migrateWorkspaceStorage(persisted),
          hiddenRegions: sanitizeHiddenRegions(
            persisted && typeof persisted === 'object'
              ? (persisted as Record<string, unknown>).hiddenRegions
              : undefined
          )
        }) as unknown as WorkspaceStore,
      partialize: (state) => ({
        layouts: state.layouts,
        defaultLayout: state.defaultLayout,
        activePreset: state.activePreset,
        lastPlacements: state.lastPlacements,
        hiddenRegions: state.hiddenRegions
      })
    }
  )
)
