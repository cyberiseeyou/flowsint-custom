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
import {
  createRegionSnapshot,
  findHiddenRegionForPanel,
  flattenEntryBuild,
  insertRegionIntoLayout,
  layoutPanelIds,
  leafTargets,
  mergeHiddenRegionsIntoLayout,
  regionForPanelDefault,
  regionPanelIdsFromLayout,
  removePanelFromSnapshot,
  sortEntriesForBuild,
  verifyRegionRestored,
  type DockRegionId,
  type HiddenRegions,
  type RegionSnapshot
} from './group-state'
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
 *
 * Panel groups (left/right/bottom dock groups as units):
 * `hideRegion` snapshots the region (see `group-state.ts`) and
 * closes its panels so the center expands without remounting;
 * `showRegion` rebuilds the snapshot panel-by-panel at its
 * anchors, restores group sizes, and verifies the result
 * structurally — falling back to a serialized merge + `fromJSON`
 * when leaf-split insertion cannot express the snapshot's tree.
 * Showing, floating, popping out, or docking back a panel whose
 * group is hidden unhides the group first, so per-panel controls
 * keep working while a group is hidden. Floating/pop-out windows
 * are never part of a region and are unaffected by group toggles.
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
  // A panel whose dock group is hidden unhides the group first;
  // the panel then either exists (it was in the snapshot) or joins
  // the restored group below.
  let unhiddenRegion = ensurePanelRegionVisible(id)
  if (options?.placement === 'default' && !regionShowInProgress) {
    // Docking at the default position must not recreate a hidden
    // group's territory while its snapshot still exists.
    const defaultRegion = regionForPanelDefault(id)
    if (defaultRegion && isRegionHidden(defaultRegion)) {
      showRegion(defaultRegion)
      unhiddenRegion = defaultRegion
    }
  }
  const restored = dockApi.getPanel(id)
  if (restored) {
    restored.api.setActive()
    return restored
  }
  if (unhiddenRegion && options?.placement !== 'default') {
    const regionPanelIds = regionPanelIdsFromLayout(
      dockApi.toJSON(),
      unhiddenRegion
    )
    if (regionPanelIds.length > 0) {
      return addPanelAtPlacement(id, {
        mode: 'within',
        referencePanelId: regionPanelIds[0],
        index: Number.MAX_SAFE_INTEGER
      })
    }
  }
  const resolvePlacement = (): ResolvedPlacement => {
    const gridIds = getGridPanelIds()
    return options?.placement === 'default'
      ? dockBackPlacement(id, gridIds)
      : resolveOpenPlacement(
          id,
          gridIds,
          currentSketchId
            ? useWorkspaceStore.getState().lastPlacements[currentSketchId]?.[id]
            : undefined
        )
  }
  let placement = resolvePlacement()
  if (placement.mode === 'adjacent') {
    // Last-placement fallback can still aim at a hidden group's
    // territory (its former siblings are gone): unhide the group
    // and resolve again against the restored layout.
    const targetRegion: DockRegionId | null =
      placement.direction === 'left'
        ? 'left'
        : placement.direction === 'right'
          ? 'right'
          : placement.direction === 'below'
            ? 'bottom'
            : null
    if (targetRegion && isRegionHidden(targetRegion) && !regionShowInProgress) {
      showRegion(targetRegion)
      const nowOpen = dockApi.getPanel(id)
      if (nowOpen) {
        nowOpen.api.setActive()
        return nowOpen
      }
      placement = resolvePlacement()
    }
  }
  return addPanelAtPlacement(id, placement)
}

/**
 * Hide a panel, remembering where it was for the next open. A
 * panel inside a hidden dock group is closed for real: it leaves
 * the group snapshot (its placement is recorded so reopening
 * rejoins the group when the group is shown again).
 */
export function closePanel(id: PanelId): void {
  if (!dockApi) return
  if (!dockApi.getPanel(id)) {
    const region = getHiddenRegionForPanel(id)
    if (region && currentSketchId) {
      const store = useWorkspaceStore.getState()
      const snapshot = store.hiddenRegions[currentSketchId]?.[region]
      if (snapshot) {
        const leaf = snapshot.entries
          .flatMap((entry) => leafTargets(entry))
          .find((target) => target.views.includes(id))
        if (leaf) {
          store.setLastPlacement(currentSketchId, id, {
            location: 'grid',
            groupPanelIds: leaf.views,
            index: Math.max(0, leaf.views.indexOf(id)),
            floating: null
          })
        }
        store.setHiddenRegion(
          currentSketchId,
          region,
          removePanelFromSnapshot(snapshot, id)
        )
      }
    }
    return
  }
  storePlacement(id)
  dockApi.getPanel(id)?.api.close()
}

export function togglePanel(id: PanelId): void {
  // A panel in a hidden group is not visible, so toggling it
  // shows it: unhide the group and activate the panel.
  const hiddenRegion = getHiddenRegionForPanel(id)
  if (hiddenRegion) {
    showRegion(hiddenRegion)
    dockApi?.getPanel(id)?.api.setActive()
    return
  }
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
  // Docking back into a hidden group unhides it first, so the
  // panel lands in the restored group instead of a fresh split.
  ensurePanelRegionVisible(id)
  const defaultRegion = regionForPanelDefault(id)
  if (defaultRegion && isRegionHidden(defaultRegion)) {
    showRegion(defaultRegion)
  }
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
  // A preset redefines every position; stale last-placements and
  // hidden-group snapshots from the previous arrangement no longer
  // describe this layout. All groups start visible in a preset.
  useWorkspaceStore.getState().clearPlacements(currentSketchId)
  useWorkspaceStore.getState().clearHiddenRegions(currentSketchId)
  persistLayout()
}

export function resetLayout(): void {
  if (!currentSketchId) return
  useWorkspaceStore.getState().clearLayout(currentSketchId)
  applyPreset('Investigate')
}

export function saveAsDefaultLayout(): void {
  if (!dockApi) return
  // The default captures the full arrangement, including groups
  // currently hidden, so new sketches do not lose those panels.
  const merged = mergeHiddenRegionsIntoLayout(dockApi.toJSON(), getHiddenRegions())
  useWorkspaceStore.getState().setDefaultLayout(merged ?? dockApi.toJSON())
}

export function persistLayout(): void {
  if (!dockApi || !currentSketchId) return
  snapshotPlacements()
  useWorkspaceStore.getState().setLayout(currentSketchId, dockApi.toJSON())
}

// --- Dock groups (left/right/bottom regions) ---------------------------

export type RegionState = 'visible' | 'hidden' | 'empty'

/** Hidden-group snapshots for the mounted sketch. */
export function getHiddenRegions(): HiddenRegions {
  if (!currentSketchId) return {}
  return useWorkspaceStore.getState().hiddenRegions[currentSketchId] ?? {}
}

export function isRegionHidden(region: DockRegionId): boolean {
  return !!getHiddenRegions()[region]
}

/** Hidden group holding a panel, if any. */
export function getHiddenRegionForPanel(id: PanelId): DockRegionId | null {
  return findHiddenRegionForPanel(getHiddenRegions(), id)
}

/** Panel ids occupying a region in the live layout (visible only). */
export function getRegionPanelIds(region: DockRegionId): PanelId[] {
  if (!dockApi) return []
  return regionPanelIdsFromLayout(dockApi.toJSON(), region)
}

/**
 * Region state for controls: `hidden` (snapshot stored), `visible`
 * (group present in the layout), or `empty` (no group to toggle —
 * its panels were closed individually or never opened).
 */
export function getRegionState(region: DockRegionId): RegionState {
  if (isRegionHidden(region)) return 'hidden'
  return getRegionPanelIds(region).length > 0 ? 'visible' : 'empty'
}

/**
 * Hide a whole dock group: snapshot its exact arrangement, then
 * close its panels so the center expands into the freed space.
 * Closing goes through the raw panel api (not `closePanel`) so
 * per-panel placements keep their pre-hide values; the dock's
 * remove listeners sync the legacy layout-store flags.
 */
export function hideRegion(region: DockRegionId): boolean {
  if (!dockApi || !currentSketchId) return false
  if (isRegionHidden(region)) return true
  persistLayout()
  const created = createRegionSnapshot(dockApi.toJSON(), region)
  if (!created) return false
  useWorkspaceStore
    .getState()
    .setHiddenRegion(currentSketchId, region, created.snapshot)
  for (const panelId of created.snapshot.panelIds) {
    dockApi.getPanel(panelId)?.api.close()
  }
  persistLayout()
  return true
}

interface SetSizeApiLike {
  setSize?: (size: { width?: number; height?: number }) => void
}

function setGroupSize(
  panelId: PanelId,
  size: { width?: number; height?: number }
): void {
  try {
    const api = dockApi?.getPanel(panelId)?.group.api as
      | SetSizeApiLike
      | undefined
    api?.setSize?.(size)
  } catch {
    // Sizing is best-effort; dockview keeps a sane split.
  }
}

/**
 * Rebuild a hidden group panel-by-panel at its recorded anchors
 * (the center and other groups stay mounted). Returns false when
 * the result does not structurally match the snapshot — dockview
 * leaf splits cannot express every branch insertion — so the
 * caller can fall back to the serialized merge.
 */
function tryImperativeShow(snapshot: RegionSnapshot): boolean {
  if (!dockApi) return false
  try {
    const steps = sortEntriesForBuild(snapshot.entries).flatMap(
      flattenEntryBuild
    )
    for (const step of steps) {
      if (dockApi.getPanel(step.panelId)) continue
      if (!dockApi.getPanel(step.referencePanelId)) return false
      dockApi.addPanel({
        id: step.panelId,
        component: step.panelId,
        title: PANEL_DEFS[step.panelId].title,
        position: {
          referencePanel: step.referencePanelId,
          direction: step.direction
        },
        initialWidth: step.initialWidth,
        initialHeight: step.initialHeight,
        inactive: step.inactive
      })
    }
    for (const entry of snapshot.entries) {
      for (const target of leafTargets(entry)) {
        const size: { width?: number; height?: number } = {}
        if (target.width !== undefined) size.width = target.width
        if (target.height !== undefined) size.height = target.height
        setGroupSize(target.views[0], size)
      }
    }
    for (const entry of snapshot.entries) {
      for (const target of leafTargets(entry)) {
        dockApi.getPanel(target.activeView)?.api.setActive()
      }
    }
    return verifyRegionRestored(dockApi.toJSON(), snapshot)
  } catch {
    return false
  }
}

// Guards the last-resort reopen loop in showRegion against
// re-entering the unhide-first logic in openPanel.
let regionShowInProgress = false

/**
 * Show a hidden dock group, restoring the exact arrangement from
 * its snapshot: imperative rebuild first (no remount of the
 * center), serialized merge + `fromJSON` as the exact fallback,
 * and per-panel default opens as the last resort so panels are
 * never lost.
 */
export function showRegion(region: DockRegionId): boolean {
  if (!dockApi || !currentSketchId) return false
  const snapshot = getHiddenRegions()[region]
  if (!snapshot) return false

  const baseLayout = dockApi.toJSON()
  let restored = tryImperativeShow(snapshot)
  if (!restored) {
    // Prune panels a partial earlier restore already opened, so
    // the merge never duplicates a panel in the grid tree.
    let effective: RegionSnapshot | null = snapshot
    const present = new Set(layoutPanelIds(baseLayout))
    for (const panelId of snapshot.panelIds) {
      if (present.has(panelId) && effective) {
        effective = removePanelFromSnapshot(effective, panelId)
      }
    }
    if (!effective) {
      restored = snapshot.panelIds.every((panelId) => isPanelOpen(panelId))
    } else {
      const merged = insertRegionIntoLayout(baseLayout, effective)
      if (merged) {
        try {
          dockApi.fromJSON(merged)
          restored =
            verifyRegionRestored(dockApi.toJSON(), effective) ||
            snapshot.panelIds.every((panelId) => isPanelOpen(panelId))
        } catch {
          restored = false
        }
      }
    }
  }
  if (!restored) {
    regionShowInProgress = true
    try {
      for (const panelId of snapshot.panelIds) {
        if (!isPanelOpen(panelId)) {
          openPanel(panelId, { placement: 'default' })
        }
      }
    } finally {
      regionShowInProgress = false
    }
    restored = snapshot.panelIds.every((panelId) => isPanelOpen(panelId))
  }
  if (!restored) return false

  useWorkspaceStore.getState().setHiddenRegion(currentSketchId, region, null)
  const target = snapshot.activePanelId ?? snapshot.centerPanelId
  dockApi.getPanel(target)?.api.setActive()
  persistLayout()
  return true
}

export function toggleRegion(region: DockRegionId): void {
  if (isRegionHidden(region)) {
    showRegion(region)
  } else {
    hideRegion(region)
  }
}

/**
 * Unhide the group a panel belongs to, when it is hidden: the
 * panel is in a group snapshot, its last group-mates are, or it
 * has never been placed and its default group is hidden. Returns
 * the unhidden region, or null when nothing was hidden. This is
 * the rule that keeps per-panel show/float/pop-out/dock-back
 * working while a group is hidden: the group comes back first.
 */
export function ensurePanelRegionVisible(id: PanelId): DockRegionId | null {
  if (!dockApi || !currentSketchId || regionShowInProgress) return null
  const hidden = getHiddenRegions()
  const holding = findHiddenRegionForPanel(hidden, id)
  if (holding) {
    showRegion(holding)
    return holding
  }
  const last =
    useWorkspaceStore.getState().lastPlacements[currentSketchId]?.[id]
  if (last) {
    for (const region of Object.keys(hidden) as DockRegionId[]) {
      const snapshot = hidden[region]
      if (
        snapshot &&
        last.groupPanelIds.some((panelId) =>
          snapshot.panelIds.includes(panelId)
        )
      ) {
        showRegion(region)
        return region
      }
    }
    return null
  }
  const defaultRegion = regionForPanelDefault(id)
  if (defaultRegion && hidden[defaultRegion]) {
    showRegion(defaultRegion)
    return defaultRegion
  }
  return null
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
