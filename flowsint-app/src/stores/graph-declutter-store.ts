import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { Filters } from '@/types/filter'

/**
 * Graph declutter state (UI redesign Wave 2): type/subtree clusters,
 * focus mode, edge-type visibility, minimap override, and saved views.
 *
 * Persisted per sketch (localStorage, keyed by sketch id — consistent
 * with workspace layout persistence). Session-only fields (lineage
 * children map, hover sync, cluster representatives) live outside the
 * persisted slice.
 */

export type FocusDepth = 1 | 2 | 3

export interface FocusState {
  nodeId: string
  depth: FocusDepth
}

export interface GraphCamera {
  x: number
  y: number
  k: number
}

export interface SavedGraphView {
  id: string
  name: string
  createdAt: number
  filters: Filters
  layoutType: 'force' | 'hierarchy' | 'flow'
  collapsedTypes: string[]
  collapsedSubtrees: string[]
  focus: FocusState | null
  hiddenEdgeTypes: string[]
  selectionEdgesOnly: boolean
  camera: GraphCamera | null
}

export interface SketchDeclutter {
  /** Node types currently collapsed into cluster supernodes. */
  collapsedTypes: string[]
  /** Node ids whose lineage descendants are hidden (subtree collapse). */
  collapsedSubtrees: string[]
  focus: FocusState | null
  /** Edge labels (relationship types) hidden by the edge-type toggles. */
  hiddenEdgeTypes: string[]
  selectionEdgesOnly: boolean
  /** null = follow the graph-settings showMinimap preference. */
  minimapVisible: boolean | null
  views: SavedGraphView[]
  activeViewId: string | null
  hintDismissed: boolean
}

export const DEFAULT_SKETCH_DECLUTTER: SketchDeclutter = {
  collapsedTypes: [],
  collapsedSubtrees: [],
  focus: null,
  hiddenEdgeTypes: [],
  selectionEdgesOnly: false,
  minimapVisible: null,
  views: [],
  activeViewId: null,
  hintDismissed: false
}

export type HoverSource = 'graph' | 'table' | null

/**
 * Temporal brush (Wave 3 F3): a date window from the timeline
 * panel plus the node/edge ids active inside it. The graph dims
 * everything outside the active sets (focus+context), reusing the
 * same render-context dimming as focus mode. Session-only.
 */
export interface TemporalBrush {
  start: string
  end: string
  label: string
  nodeIds: string[]
  edgeIds: string[]
  linkKeys: string[]
}

interface DeclutterStore {
  bySketch: Record<string, SketchDeclutter>
  // --- session-only (not persisted) ---
  /** Lineage children by graph node id, per sketch. */
  lineageChildrenBySketch: Record<string, Record<string, string[]>>
  /** Hidden node id -> visible representative (cluster supernode / subtree root). */
  representativesBySketch: Record<string, Record<string, string>>
  hoverNodeId: string | null
  hoverSource: HoverSource
  selectedClusterId: string | null
  saveViewRequested: boolean
  /** Temporal brush per sketch (timeline panel; not persisted). */
  temporalBySketch: Record<string, TemporalBrush | null>

  getSketch: (sketchId: string) => SketchDeclutter
  patchSketch: (sketchId: string, patch: Partial<SketchDeclutter>) => void
  toggleTypeCluster: (sketchId: string, type: string) => void
  setCollapsedTypes: (sketchId: string, types: string[]) => void
  expandAllClusters: (sketchId: string) => void
  toggleSubtree: (sketchId: string, rootId: string) => void
  setFocus: (sketchId: string, focus: FocusState | null) => void
  setFocusDepth: (sketchId: string, depth: FocusDepth) => void
  toggleEdgeType: (sketchId: string, label: string) => void
  setSelectionEdgesOnly: (sketchId: string, value: boolean) => void
  setMinimapVisible: (sketchId: string, value: boolean | null) => void
  dismissHint: (sketchId: string) => void
  saveView: (sketchId: string, view: SavedGraphView) => void
  deleteView: (sketchId: string, viewId: string) => void
  setActiveView: (sketchId: string, viewId: string | null) => void
  setLineageChildren: (sketchId: string, children: Record<string, string[]>) => void
  setRepresentatives: (sketchId: string, reps: Record<string, string>) => void
  setHover: (nodeId: string | null, source: HoverSource) => void
  setSelectedClusterId: (clusterId: string | null) => void
  setSaveViewRequested: (value: boolean) => void
  setTemporalBrush: (sketchId: string, brush: TemporalBrush | null) => void
}

const patch = (
  bySketch: Record<string, SketchDeclutter>,
  sketchId: string,
  update: Partial<SketchDeclutter>
): Record<string, SketchDeclutter> => ({
  ...bySketch,
  [sketchId]: { ...(bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER), ...update }
})

const toggleIn = (list: string[], value: string): string[] =>
  list.includes(value) ? list.filter((v) => v !== value) : [...list, value]

export const useDeclutterStore = create<DeclutterStore>()(
  persist(
    (set, get) => ({
      bySketch: {},
      lineageChildrenBySketch: {},
      representativesBySketch: {},
      hoverNodeId: null,
      hoverSource: null,
      selectedClusterId: null,
      saveViewRequested: false,
      temporalBySketch: {},

      getSketch: (sketchId) => get().bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER,

      patchSketch: (sketchId, update) =>
        set((s) => ({ bySketch: patch(s.bySketch, sketchId, update) })),

      toggleTypeCluster: (sketchId, type) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          return {
            bySketch: patch(s.bySketch, sketchId, {
              collapsedTypes: toggleIn(current.collapsedTypes, type),
              activeViewId: null
            })
          }
        }),

      setCollapsedTypes: (sketchId, types) =>
        set((s) => ({
          bySketch: patch(s.bySketch, sketchId, { collapsedTypes: types, activeViewId: null })
        })),

      expandAllClusters: (sketchId) =>
        set((s) => ({
          bySketch: patch(s.bySketch, sketchId, {
            collapsedTypes: [],
            collapsedSubtrees: [],
            activeViewId: null
          })
        })),

      toggleSubtree: (sketchId, rootId) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          return {
            bySketch: patch(s.bySketch, sketchId, {
              collapsedSubtrees: toggleIn(current.collapsedSubtrees, rootId),
              activeViewId: null
            })
          }
        }),

      setFocus: (sketchId, focus) =>
        set((s) => ({ bySketch: patch(s.bySketch, sketchId, { focus }) })),

      setFocusDepth: (sketchId, depth) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          if (!current.focus) return s
          return {
            bySketch: patch(s.bySketch, sketchId, { focus: { ...current.focus, depth } })
          }
        }),

      toggleEdgeType: (sketchId, label) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          return {
            bySketch: patch(s.bySketch, sketchId, {
              hiddenEdgeTypes: toggleIn(current.hiddenEdgeTypes, label),
              activeViewId: null
            })
          }
        }),

      setSelectionEdgesOnly: (sketchId, value) =>
        set((s) => ({
          bySketch: patch(s.bySketch, sketchId, { selectionEdgesOnly: value, activeViewId: null })
        })),

      setMinimapVisible: (sketchId, value) =>
        set((s) => ({ bySketch: patch(s.bySketch, sketchId, { minimapVisible: value }) })),

      dismissHint: (sketchId) =>
        set((s) => ({ bySketch: patch(s.bySketch, sketchId, { hintDismissed: true }) })),

      saveView: (sketchId, view) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          return {
            bySketch: patch(s.bySketch, sketchId, {
              views: [...current.views.filter((v) => v.id !== view.id), view],
              activeViewId: view.id
            })
          }
        }),

      deleteView: (sketchId, viewId) =>
        set((s) => {
          const current = s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER
          return {
            bySketch: patch(s.bySketch, sketchId, {
              views: current.views.filter((v) => v.id !== viewId),
              activeViewId: current.activeViewId === viewId ? null : current.activeViewId
            })
          }
        }),

      setActiveView: (sketchId, viewId) =>
        set((s) => ({ bySketch: patch(s.bySketch, sketchId, { activeViewId: viewId }) })),

      setLineageChildren: (sketchId, children) =>
        set((s) => ({
          lineageChildrenBySketch: { ...s.lineageChildrenBySketch, [sketchId]: children }
        })),

      setRepresentatives: (sketchId, reps) =>
        set((s) => ({
          representativesBySketch: { ...s.representativesBySketch, [sketchId]: reps }
        })),

      setHover: (nodeId, source) => set({ hoverNodeId: nodeId, hoverSource: source }),

      setSelectedClusterId: (clusterId) => set({ selectedClusterId: clusterId }),

      setSaveViewRequested: (value) => set({ saveViewRequested: value }),

      setTemporalBrush: (sketchId, brush) =>
        set((s) => ({
          temporalBySketch: { ...s.temporalBySketch, [sketchId]: brush }
        }))
    }),
    {
      name: 'graph-declutter-storage',
      partialize: (state) => ({ bySketch: state.bySketch })
    }
  )
)

/** Reactive per-sketch declutter state with defaults applied. */
export const useSketchDeclutter = (sketchId: string | undefined): SketchDeclutter =>
  useDeclutterStore((s) =>
    sketchId ? (s.bySketch[sketchId] ?? DEFAULT_SKETCH_DECLUTTER) : DEFAULT_SKETCH_DECLUTTER
  )
