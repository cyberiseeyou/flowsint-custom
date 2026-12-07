import type { DockviewApi, IDockviewPanel } from 'dockview-react'
import { PANEL_DEFS, type PanelId, type PresetName } from './panel-defs'
import {
  dockBackPlacement,
  isPanelId,
  resolveOpenPlacement,
  type FloatingBounds,
  type LastPlacements,
  type PanelLocation,
  type PanelPlacement,
  type ResolvedPlacement
} from './panel-state'
import { buildPreset } from './presets'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useLayoutStore } from '@/stores/layout-store'

/**
 * Imperative bridge to the mounted dockview instance.
 *
 * The dock workspace registers its api here on mount; top bar,
 * toolbar, status bar, command palette, and keyboard shortcuts
 * drive the workspace through these functions. All functions are
 * safe no-ops when no workspace is mounted (non-graph routes).
 *
 * Track I5 window management:
 * - `closePanel` hides a panel after recording its placement;
 *   `openPanel` restores that placement when it is still
 *   meaningful, else docks at the panel's default position.
 * - `floatPanel` / `popOutPanel` bring a panel out as a floating
 *   window / separate browser window.
 * - `dockPanelBack` pops a floating/popout (or moved) panel back
 *   into place at its default dock position.
 * Placement math lives in `panel-state.ts` (pure, unit-tested);
 * this module only translates it to dockview calls. Dockview
 * group-move APIs vary slightly across 8.x point releases, so
 * moves go through guarded casts with a close+reopen fallback —
 * the observable result (panel docked at the default position)
 * is the same either way.
 */
let dockApi: DockviewApi | null = null
let currentSketchId: string | null = null

export function registerDockApi(api: DockviewApi | null, sketchId: string | null): void {
  dockApi = api
  currentSketchId = sketchId
}

export function getDockApi(): DockviewApi | null {
  return dockApi
}

export function isPanelOpen(id: PanelId): boolean {
  return !!dockApi?.getPanel(id)
}

export function getOpenPanelIds(): PanelId[] {
  if (!dockApi) return []
  return dockApi.panels.map((p) => p.id).filter(isPanelId)
}

interface GroupApiLike {
  location?: { type?: string }
}

function groupLocationType(panel: IDockviewPanel): string {
  try {
    const api = panel.group.api as unknown as GroupApiLike
    return api.location?.type ?? 'grid'
  } catch {
    return 'grid'
  }
}

/** Where a panel currently lives: grid, floating, popout, closed. */
export function getPanelLocation(id: PanelId): PanelLocation {
  const panel = dockApi?.getPanel(id)
  if (!panel) return 'closed'
  const type = groupLocationType(panel)
  if (type === 'floating') return 'floating'
  if (type === 'popout') return 'popout'
  return 'grid'
}

export function getGridPanelIds(): PanelId[] {
  return getOpenPanelIds().filter((id) => getPanelLocation(id) === 'grid')
}

function floatingBoundsOf(panel: IDockviewPanel): FloatingBounds | null {
  try {
    const element = (
      panel.group as unknown as { element?: HTMLElement }
    ).element
    const rect = element?.getBoundingClientRect()
    if (!rect || rect.width === 0) return null
    return { x: rect.left, y: rect.top, width: rect.width, height: rect.height }
  } catch {
    return null
  }
}

/** Capture a panel's current placement; null when closed. */
export function capturePlacement(id: PanelId): PanelPlacement | null {
  const panel = dockApi?.getPanel(id)
  if (!panel) return null
  const location = getPanelLocation(id)
  if (location === 'closed') return null
  let groupPanelIds: PanelId[] = [id]
  let index = 0
  try {
    const siblings = panel.group.panels
    groupPanelIds = siblings.map((p) => p.id).filter(isPanelId)
    index = Math.max(0, siblings.findIndex((p) => p.id === id))
  } catch {
    // Group introspection is best-effort; default dock still works.
  }
  return {
    location,
    groupPanelIds,
    index,
    floating: location === 'floating' ? floatingBoundsOf(panel) : null
  }
}

function storePlacement(id: PanelId): void {
  if (!currentSketchId) return
  const placement = capturePlacement(id)
  if (placement) {
    useWorkspaceStore.getState().setLastPlacement(currentSketchId, id, placement)
  }
}

/** Snapshot every open panel's placement (called on persist). */
export function snapshotPlacements(): void {
  if (!dockApi || !currentSketchId) return
  const placements: LastPlacements = {}
  for (const id of getOpenPanelIds()) {
    const placement = capturePlacement(id)
    if (placement) placements[id] = placement
  }
  if (Object.keys(placements).length > 0) {
    useWorkspaceStore.getState().setLastPlacements(currentSketchId, placements)
  }
}

interface MoveApiLike {
  moveTo?: (options: { group: unknown; index?: number }) => void
}

interface AddGroupApiLike {
  addGroup?: (options: {
    referenceGroup?: unknown
    direction?: 'left' | 'right' | 'above' | 'below'
  }) => unknown
}

function movePanelToGroup(
  panel: IDockviewPanel,
  group: unknown,
  index?: number
): boolean {
  try {
    const api = panel.api as unknown as MoveApiLike
    if (typeof api.moveTo !== 'function') return false
    api.moveTo({ group, index })
    return true
  } catch {
    return false
  }
}

/**
 * Move an open panel to a resolved grid placement. Returns false
 * when the dockview move API is unavailable or fails; callers
 * fall back to close+reopen at the same placement.
 */
function movePanelToPlacement(
  panel: IDockviewPanel,
  placement: ResolvedPlacement
): boolean {
  if (!dockApi) return false
  if (placement.mode === 'within') {
    const reference = dockApi.getPanel(placement.referencePanelId)
    if (!reference) return false
    if (reference.group === panel.group) {
      panel.api.setActive()
      return true
    }
    const index =
      placement.index === Number.MAX_SAFE_INTEGER ? undefined : placement.index
    return movePanelToGroup(panel, reference.group, index)
  }
  if (placement.mode === 'adjacent') {
    const reference = dockApi.getPanel(placement.referencePanelId)
    if (!reference) return false
    try {
      const addGroup = (dockApi as unknown as AddGroupApiLike).addGroup
      if (typeof addGroup !== 'function') return false
      const group = addGroup.call(dockApi, {
        referenceGroup: reference.group,
        direction: placement.direction
      })
      if (!group) return false
      return movePanelToGroup(panel, group)
    } catch {
      return false
    }
  }
  return false
}

function addPanelAtPlacement(
  id: PanelId,
  placement: ResolvedPlacement
): IDockviewPanel | undefined {
  if (!dockApi) return undefined
  const def = PANEL_DEFS[id]
  const gridPlacement =
    placement.mode === 'floating' || placement.mode === 'popout'
      ? dockBackPlacement(id, getGridPanelIds())
      : placement

  let panel: IDockviewPanel
  if (gridPlacement.mode === 'within' || gridPlacement.mode === 'adjacent') {
    panel = dockApi.addPanel({
      id,
      component: id,
      title: def.title,
      position: {
        referencePanel: gridPlacement.referencePanelId,
        direction:
          gridPlacement.mode === 'within' ? 'within' : gridPlacement.direction
      },
      initialWidth: def.initialWidth,
      initialHeight: def.initialHeight
    })
    // Restore the former tab index when reopening into a group.
    if (
      gridPlacement.mode === 'within' &&
      gridPlacement.index !== Number.MAX_SAFE_INTEGER
    ) {
      movePanelToGroup(panel, panel.group, gridPlacement.index)
    }
  } else {
    panel = dockApi.addPanel({
      id,
      component: id,
      title: def.title,
      initialWidth: def.initialWidth,
      initialHeight: def.initialHeight
    })
  }
  panel.api.setActive()

  if (placement.mode === 'floating') {
    dockApi.addFloatingGroup(panel, placement.bounds)
  } else if (placement.mode === 'popout') {
    void dockApi.addPopoutGroup(panel)
  }
  return panel
}

export interface OpenPanelOptions {
  /** `last` (default) restores the last position; `default` docks fresh. */
  placement?: 'last' | 'default'
}

export function openPanel(
  id: PanelId,
  options?: OpenPanelOptions
): IDockviewPanel | undefined {
  if (!dockApi) return undefined
  const existing = dockApi.getPanel(id)
  if (existing) {
    existing.api.setActive()
    return existing
  }
  const gridIds = getGridPanelIds()
  const placement =
    options?.placement === 'default'
      ? dockBackPlacement(id, gridIds)
      : resolveOpenPlacement(
          id,
          gridIds,
          currentSketchId
            ? useWorkspaceStore.getState().lastPlacements[currentSketchId]?.[id]
            : undefined
        )
  return addPanelAtPlacement(id, placement)
}

/** Hide a panel, remembering where it was for the next open. */
export function closePanel(id: PanelId): void {
  if (!dockApi?.getPanel(id)) return
  storePlacement(id)
  dockApi.getPanel(id)?.api.close()
}

export function togglePanel(id: PanelId): void {
  if (isPanelOpen(id)) {
    closePanel(id)
  } else {
    openPanel(id)
  }
}

export function focusPanel(id: PanelId): void {
  openPanel(id)
}

/**
 * Pop a panel back into place: dock it at its default position.
 * Works from floating, popout, or a moved grid position; a closed
 * panel simply opens at its default dock.
 */
export function dockPanelBack(id: PanelId): void {
  if (!dockApi) return
  const panel = dockApi.getPanel(id)
  if (!panel) {
    openPanel(id, { placement: 'default' })
    return
  }
  const placement = dockBackPlacement(id, getGridPanelIds())
  if (placement.mode === 'root') {
    // No grid reference (e.g. the only panel is floating):
    // close and reopen so the dock recreates it in the grid.
    panel.api.close()
    openPanel(id, { placement: 'default' })
    return
  }
  if (movePanelToPlacement(panel, placement)) {
    panel.api.setActive()
    storePlacement(id)
    persistLayout()
    return
  }
  // Fallback: close + reopen at the default dock. The close goes
  // through the raw api so the floating placement is not recorded
  // as the panel's "last position".
  panel.api.close()
  openPanel(id, { placement: 'default' })
}

export function applyPreset(name: PresetName): void {
  if (!dockApi || !currentSketchId) return
  buildPreset(dockApi, name)
  useWorkspaceStore.getState().setActivePreset(currentSketchId, name)
  // A preset redefines every position; stale last-placements from
  // the previous arrangement no longer describe this layout.
  useWorkspaceStore.getState().clearPlacements(currentSketchId)
  persistLayout()
}

export function resetLayout(): void {
  if (!currentSketchId) return
  useWorkspaceStore.getState().clearLayout(currentSketchId)
  applyPreset('Investigate')
}

export function saveAsDefaultLayout(): void {
  if (!dockApi) return
  useWorkspaceStore.getState().setDefaultLayout(dockApi.toJSON())
}

export function persistLayout(): void {
  if (!dockApi || !currentSketchId) return
  snapshotPlacements()
  useWorkspaceStore.getState().setLayout(currentSketchId, dockApi.toJSON())
}

export function popOutPanel(id: PanelId): void {
  if (!dockApi) return
  if (getPanelLocation(id) === 'popout') {
    dockApi.getPanel(id)?.api.setActive()
    return
  }
  const panel = openPanel(id)
  if (panel) {
    void dockApi.addPopoutGroup(panel)
    storePlacement(id)
    persistLayout()
  }
}

export function floatPanel(id: PanelId): void {
  if (!dockApi) return
  if (getPanelLocation(id) === 'floating') {
    dockApi.getPanel(id)?.api.setActive()
    return
  }
  const panel = openPanel(id)
  if (panel) {
    // openPanel may already have restored a floating placement.
    if (getPanelLocation(id) !== 'floating') {
      dockApi.addFloatingGroup(panel, {
        x: Math.max(40, window.innerWidth / 2 - 320),
        y: 80,
        width: 640,
        height: 480
      })
    }
    storePlacement(id)
    persistLayout()
  }
}

/**
 * Chat visibility is shared with the floating chat (layout-store
 * `isOpenChat`): opening the dock chat panel flips the same flag the
 * launcher button reads.
 */
export function toggleChatPanel(): void {
  if (!dockApi) return
  if (isPanelOpen('chat')) {
    closePanel('chat')
    useLayoutStore.getState().closeChat()
  } else {
    openPanel('chat')
    useLayoutStore.getState().openChat()
  }
}

export function toggleConsolePanel(): void {
  if (!dockApi) return
  if (isPanelOpen('console')) {
    closePanel('console')
    if (useLayoutStore.getState().isOpenConsole) {
      useLayoutStore.getState().toggleConsole()
    }
  } else {
    openPanel('console')
    if (!useLayoutStore.getState().isOpenConsole) {
      useLayoutStore.getState().toggleConsole()
    }
  }
}
