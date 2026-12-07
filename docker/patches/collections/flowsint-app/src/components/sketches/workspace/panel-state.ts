import type { SerializedDockview } from 'dockview-react'
import { PANEL_DEFS, PANEL_IDS, type PanelId } from './panel-defs'

/**
 * Pure panel-state logic for the dockable workspace (Track I5).
 *
 * Everything here is framework-free (no React, no dockview runtime
 * calls) so the panel launcher, workspace actions, and persisted
 * layout migration share one testable vocabulary:
 *
 * - visibility toggles over the set of open panel ids;
 * - placement resolution when a hidden panel reopens (last known
 *   position when it is still meaningful, default dock otherwise);
 * - dock-back placement (always the panel's default dock);
 * - sanitizing persisted dockview layouts so layouts saved before
 *   the left menu bar was removed — including any that reference
 *   unknown or `sidebar` panels — restore without breaking.
 */

export type PanelLocation = 'grid' | 'floating' | 'popout' | 'closed'

export interface FloatingBounds {
  x: number
  y: number
  width: number
  height: number
}

/** Where a panel was last seen, captured before it closed/moved. */
export interface PanelPlacement {
  location: Exclude<PanelLocation, 'closed'>
  /** Panel ids that shared the panel's group, in tab order. */
  groupPanelIds: PanelId[]
  /** Tab index inside the group. */
  index: number
  /** Floating window bounds, when the panel was floating. */
  floating?: FloatingBounds | null
}

export type LastPlacements = Partial<Record<PanelId, PanelPlacement>>

export type ResolvedPlacement =
  | { mode: 'root' }
  | { mode: 'within'; referencePanelId: PanelId; index: number }
  | {
      mode: 'adjacent'
      referencePanelId: PanelId
      direction: 'left' | 'right' | 'above' | 'below'
    }
  | { mode: 'floating'; bounds: FloatingBounds }
  | { mode: 'popout' }

const PANEL_ID_SET = new Set<string>(PANEL_IDS)

export function isPanelId(value: unknown): value is PanelId {
  return typeof value === 'string' && PANEL_ID_SET.has(value)
}

/** Panels that are currently open (visible somewhere in the dock). */
export function visiblePanelIds(openIds: readonly PanelId[]): PanelId[] {
  return PANEL_IDS.filter((id) => openIds.includes(id))
}

export function isPanelVisible(
  openIds: readonly PanelId[],
  id: PanelId
): boolean {
  return openIds.includes(id)
}

/**
 * Toggle one panel's visibility over an open-id set.
 *
 * Returns the action the caller should perform (`open`/`close`)
 * and the resulting open-id set. Closing the graph is allowed at
 * this layer; the workspace re-opens it when a view panel closes
 * (see dock-workspace), matching the pre-I5 behavior.
 */
export function togglePanelVisibility(
  openIds: readonly PanelId[],
  id: PanelId
): { action: 'open' | 'close'; nextOpenIds: PanelId[] } {
  if (openIds.includes(id)) {
    return { action: 'close', nextOpenIds: openIds.filter((p) => p !== id) }
  }
  return { action: 'open', nextOpenIds: [...openIds, id] }
}

function defaultReference(
  id: PanelId,
  gridOpenIds: readonly PanelId[]
): PanelId | null {
  const candidates = gridOpenIds.filter((p) => p !== id)
  if (candidates.length === 0) return null
  if (id !== 'graph' && candidates.includes('graph')) return 'graph'
  return candidates[0]
}

/**
 * Default dock placement for a panel: its `PANEL_DEFS` direction
 * relative to the graph (or the first grid panel). Used for
 * first opens and for dock-back ("pop back into place").
 */
export function defaultPlacementFor(
  id: PanelId,
  gridOpenIds: readonly PanelId[]
): ResolvedPlacement {
  const reference = defaultReference(id, gridOpenIds)
  if (!reference) return { mode: 'root' }
  const direction = PANEL_DEFS[id].openDirection
  if (direction === 'within') {
    return { mode: 'within', referencePanelId: reference, index: Number.MAX_SAFE_INTEGER }
  }
  return { mode: 'adjacent', referencePanelId: reference, direction }
}

/**
 * Placement for reopening a hidden panel: its last known position
 * when that position is still meaningful (a former group sibling
 * is still docked, or it was floating/popout), else the default
 * dock. `gridOpenIds` must contain grid-docked panels only, so a
 * floating sibling never becomes the dock reference.
 */
export function resolveOpenPlacement(
  id: PanelId,
  gridOpenIds: readonly PanelId[],
  last: PanelPlacement | undefined
): ResolvedPlacement {
  if (last) {
    if (last.location === 'floating' && last.floating) {
      return { mode: 'floating', bounds: last.floating }
    }
    if (last.location === 'popout') {
      return { mode: 'popout' }
    }
    const sibling = last.groupPanelIds.find(
      (p) => p !== id && gridOpenIds.includes(p)
    )
    if (sibling) {
      return { mode: 'within', referencePanelId: sibling, index: last.index }
    }
  }
  return defaultPlacementFor(id, gridOpenIds)
}

/**
 * Dock-back placement: always the default dock, ignoring any
 * floating/popout history. This is "pop back into place".
 */
export function dockBackPlacement(
  id: PanelId,
  gridOpenIds: readonly PanelId[]
): ResolvedPlacement {
  return defaultPlacementFor(id, gridOpenIds)
}

/** Validate/normalize a raw placement snapshot; null when unusable. */
export function placementFromSnapshot(raw: unknown): PanelPlacement | null {
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const location = record.location
  if (location !== 'grid' && location !== 'floating' && location !== 'popout') {
    return null
  }
  const groupPanelIds = Array.isArray(record.groupPanelIds)
    ? record.groupPanelIds.filter(isPanelId)
    : []
  const index =
    typeof record.index === 'number' && Number.isFinite(record.index)
      ? Math.max(0, Math.floor(record.index))
      : 0
  let floating: FloatingBounds | null = null
  const bounds = record.floating
  if (bounds && typeof bounds === 'object') {
    const b = bounds as Record<string, unknown>
    const nums = [b.x, b.y, b.width, b.height]
    if (nums.every((n) => typeof n === 'number' && Number.isFinite(n))) {
      floating = {
        x: b.x as number,
        y: b.y as number,
        width: b.width as number,
        height: b.height as number
      }
    }
  }
  return { location, groupPanelIds, index, floating }
}

export function sanitizeLastPlacements(raw: unknown): LastPlacements {
  const out: LastPlacements = {}
  if (!raw || typeof raw !== 'object') return out
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (!isPanelId(key)) continue
    const placement = placementFromSnapshot(value)
    if (placement) out[key] = placement
  }
  return out
}

// --- Persisted layout sanitizing / migration --------------------------

type AnyRecord = Record<string, unknown>

function isRecord(value: unknown): value is AnyRecord {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function pruneGridObject(node: unknown, kept: Set<string>): AnyRecord | null {
  if (!isRecord(node)) return null
  if (node.type === 'leaf') {
    if (!isRecord(node.data)) return null
    const views = Array.isArray(node.data.views)
      ? node.data.views.filter(
          (v): v is string => typeof v === 'string' && kept.has(v)
        )
      : []
    if (views.length === 0) return null
    const activeView =
      typeof node.data.activeView === 'string' &&
      views.includes(node.data.activeView)
        ? node.data.activeView
        : views[0]
    return { ...node, data: { ...node.data, views, activeView } }
  }
  if (node.type === 'branch') {
    if (!Array.isArray(node.data)) return null
    const children = node.data
      .map((child) => pruneGridObject(child, kept))
      .filter((child): child is AnyRecord => child !== null)
    if (children.length === 0) return null
    // A branch left with one child collapses to that child; the
    // dock keeps a sane split from the child's own size.
    if (children.length === 1) return children[0]
    return { ...node, data: children }
  }
  return null
}

function pruneGroupList(value: unknown, kept: Set<string>): AnyRecord[] {
  if (!Array.isArray(value)) return []
  const out: AnyRecord[] = []
  for (const entry of value) {
    if (!isRecord(entry)) continue
    const holder = isRecord(entry.data) ? entry.data : entry
    const rawViews = holder.views
    if (!Array.isArray(rawViews)) {
      // Shape we do not recognize: keep the entry only if it does
      // not claim views we removed. Entries without a views list
      // cannot reference a stripped panel by id here.
      out.push(entry)
      continue
    }
    const views = rawViews.filter(
      (v): v is string => typeof v === 'string' && kept.has(v)
    )
    if (views.length === 0) continue
    if (holder === entry.data) {
      out.push({ ...entry, data: { ...holder, views } })
    } else {
      out.push({ ...entry, views })
    }
  }
  return out
}

/**
 * Sanitize one serialized dockview layout for restore.
 *
 * Drops panels whose id/component is not a known workspace panel
 * (including legacy `sidebar` references from before the menu bar
 * was removed), prunes grid leaves/groups that referenced dropped
 * panels, and returns null when nothing usable remains — the
 * caller then falls back to the Investigate preset. A layout
 * without the graph panel is kept: the workspace re-opens the
 * graph on restore, as it did before I5.
 */
export function sanitizeDockLayout(raw: unknown): SerializedDockview | null {
  if (!isRecord(raw)) return null
  if (!isRecord(raw.panels)) return null
  if (!isRecord(raw.grid) || !isRecord(raw.grid.root)) return null

  const keptPanels: AnyRecord = {}
  for (const [id, panel] of Object.entries(raw.panels)) {
    if (!isPanelId(id)) continue
    if (isRecord(panel)) {
      const component = panel.component
      if (component !== undefined && !isPanelId(component)) continue
    }
    keptPanels[id] = panel
  }
  const kept = new Set(Object.keys(keptPanels))
  if (kept.size === 0) return null

  const root = pruneGridObject(raw.grid.root, kept)
  if (!root) return null

  const sanitized: AnyRecord = {
    ...raw,
    panels: keptPanels,
    grid: { ...raw.grid, root },
    floatingGroups: pruneGroupList(raw.floatingGroups, kept),
    popoutGroups: pruneGroupList(raw.popoutGroups, kept)
  }
  if (
    sanitized.activeGroup !== undefined &&
    typeof sanitized.activeGroup !== 'string'
  ) {
    delete sanitized.activeGroup
  }
  return sanitized as unknown as SerializedDockview
}

export interface MigratedWorkspaceStorage {
  layouts: Record<string, SerializedDockview>
  defaultLayout: SerializedDockview | null
  activePreset: Record<string, string>
  lastPlacements: Record<string, LastPlacements>
}

/**
 * Migrate persisted `workspace-storage` state (any older version)
 * to the current shape. Unusable layouts are dropped per sketch
 * (that sketch falls back to a preset) instead of failing the
 * whole restore; unknown keys — including anything sidebar-era —
 * are ignored.
 */
export function migrateWorkspaceStorage(
  persisted: unknown
): MigratedWorkspaceStorage {
  const out: MigratedWorkspaceStorage = {
    layouts: {},
    defaultLayout: null,
    activePreset: {},
    lastPlacements: {}
  }
  if (!isRecord(persisted)) return out

  if (isRecord(persisted.layouts)) {
    for (const [sketchId, layout] of Object.entries(persisted.layouts)) {
      const sanitized = sanitizeDockLayout(layout)
      if (sanitized) out.layouts[sketchId] = sanitized
    }
  }
  out.defaultLayout = sanitizeDockLayout(persisted.defaultLayout)

  if (isRecord(persisted.activePreset)) {
    for (const [sketchId, preset] of Object.entries(persisted.activePreset)) {
      if (typeof preset === 'string' && preset) {
        out.activePreset[sketchId] = preset
      }
    }
  }

  if (isRecord(persisted.lastPlacements)) {
    for (const [sketchId, placements] of Object.entries(
      persisted.lastPlacements
    )) {
      const sanitized = sanitizeLastPlacements(placements)
      if (Object.keys(sanitized).length > 0) {
        out.lastPlacements[sketchId] = sanitized
      }
    }
  }
  return out
}
