import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import {
  useDeclutterStore,
  type FocusDepth,
  type SavedGraphView
} from '@/stores/graph-declutter-store'
import type { Filters } from '@/types/filter'

/**
 * Saved graph views (Wave 2 declutter): a view captures filters, layout
 * choice, cluster state, focus, edge visibility, and camera. Applying
 * one restores the whole declutter posture in one step.
 */

export const BUILTIN_VIEW_PRIMARY_FAMILY = 'builtin:primary-family'
export const BUILTIN_VIEW_EVERYTHING = 'builtin:everything'

const allTypesCheckedFilters = (): Filters => {
  const { filters } = useGraphStore.getState()
  return {
    ...filters,
    types: filters.types.map((t) => ({ ...t, checked: true }))
  }
}

/** Capture the current declutter posture as a named view. */
export const captureCurrentView = (sketchId: string, name: string): SavedGraphView => {
  const declutter = useDeclutterStore.getState().getSketch(sketchId)
  const { filters } = useGraphStore.getState()
  const controls = useGraphControls.getState()
  return {
    id: `view-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    name,
    createdAt: Date.now(),
    filters: JSON.parse(JSON.stringify(filters)) as Filters,
    layoutType: controls.currentLayoutType,
    collapsedTypes: [...declutter.collapsedTypes],
    collapsedSubtrees: [...declutter.collapsedSubtrees],
    focus: declutter.focus ? { ...declutter.focus } : null,
    hiddenEdgeTypes: [...declutter.hiddenEdgeTypes],
    selectionEdgesOnly: declutter.selectionEdgesOnly,
    camera: controls.getCamera()
  }
}

const applyLayoutAndCamera = (
  view: Pick<SavedGraphView, 'layoutType' | 'camera'>
) => {
  const controls = useGraphControls.getState()
  const layoutChanged = view.layoutType !== controls.currentLayoutType
  if (layoutChanged) {
    controls.regenerateLayout(view.layoutType)
  }
  if (view.camera) {
    // Layout regeneration zooms to fit when done; restore the saved
    // camera after it settles.
    window.setTimeout(() => useGraphControls.getState().setCamera(view.camera!), layoutChanged ? 900 : 50)
  } else if (!layoutChanged) {
    controls.zoomToFit()
  }
}

/** Apply a saved view (or a built-in) to a sketch. */
export const applyGraphView = (sketchId: string, view: SavedGraphView) => {
  const declutter = useDeclutterStore.getState()
  declutter.patchSketch(sketchId, {
    collapsedTypes: [...view.collapsedTypes],
    collapsedSubtrees: [...view.collapsedSubtrees],
    focus: view.focus ? { ...view.focus } : null,
    hiddenEdgeTypes: [...view.hiddenEdgeTypes],
    selectionEdgesOnly: view.selectionEdgesOnly,
    activeViewId: view.id
  })
  useGraphStore.getState().setFilters(JSON.parse(JSON.stringify(view.filters)) as Filters)
  applyLayoutAndCamera(view)
}

/**
 * Built-in "Primary + family": focus the primary subject at depth 2
 * with clusters expanded and filters reset — the investigation's core
 * picture. Computed at apply time so it always targets the current
 * primary subject.
 */
export const applyPrimaryFamilyView = (sketchId: string, depth: FocusDepth = 2) => {
  const { nodes } = useGraphStore.getState()
  const primary = nodes.find(
    (n) => n.nodeProperties?.investigation_role === 'primary_subject'
  )
  const declutter = useDeclutterStore.getState()
  declutter.patchSketch(sketchId, {
    collapsedTypes: [],
    collapsedSubtrees: [],
    focus: primary ? { nodeId: primary.id, depth } : null,
    hiddenEdgeTypes: [],
    selectionEdgesOnly: false,
    activeViewId: BUILTIN_VIEW_PRIMARY_FAMILY
  })
  useGraphStore.getState().setFilters(allTypesCheckedFilters())
  if (primary && typeof primary.x === 'number' && typeof primary.y === 'number') {
    useGraphControls.getState().setCamera({ x: primary.x, y: primary.y, k: 1.1 })
  } else {
    useGraphControls.getState().zoomToFit()
  }
}

/** Built-in "Everything": clear all declutter state and fit the graph. */
export const applyEverythingView = (sketchId: string) => {
  const declutter = useDeclutterStore.getState()
  declutter.patchSketch(sketchId, {
    collapsedTypes: [],
    collapsedSubtrees: [],
    focus: null,
    hiddenEdgeTypes: [],
    selectionEdgesOnly: false,
    activeViewId: BUILTIN_VIEW_EVERYTHING
  })
  useGraphStore.getState().setFilters(allTypesCheckedFilters())
  useGraphControls.getState().zoomToFit()
}
