import type { SerializedDockview } from 'dockview-react'
import { PANEL_DEFS, type PanelId } from './panel-defs'
import { isPanelId } from './panel-state'

/**
 * Pure dock-group (region) logic for the sketch workspace.
 *
 * Track I5 shipped per-panel show/hide/float/dock. This module adds
 * group-level toggles: hide/show the whole LEFT, RIGHT, and BOTTOM
 * dock groups as units, restoring the exact prior arrangement
 * (panels, tab order, active tabs, sizes) on show.
 *
 * Group model
 * -----------
 * Dockview layouts serialize as a split tree (`grid.root`): branch
 * nodes alternate orientation by depth (root orientation comes from
 * `grid.orientation`), leaf nodes are tab groups. The presets build
 * the same shape every time — a center leaf holding the graph, with
 * sibling subtrees around it:
 *
 *   Investigate: H[ left-stack, graph, V[ details-stack, chat ] ]
 *   Review:      H[ review-stack, V[ graph, activity ], details ]
 *   Timeline:    H[ V[ graph, timeline-stack ], details-stack ]
 *
 * A *region* is defined relative to the center leaf (the leaf
 * holding `graph`, falling back to table/map/relationships when the
 * graph is closed): walking the center leaf's ancestor branches,
 * siblings before the center child in a horizontal branch are the
 * LEFT region, siblings after it are RIGHT, and siblings after the
 * center child in a vertical branch are BOTTOM. Siblings above the
 * center (vertical branch, before side) belong to no region and are
 * never hidden — no preset creates them. Floating and pop-out
 * groups live outside the grid tree and are never part of a region.
 * This definition follows user drags: whatever sits left/right/below
 * the graph is that region, however it is nested.
 *
 * Hide/show mechanism
 * -------------------
 * Hiding snapshots the region's serialized subtrees (structure,
 * sizes, active views, panel records, reinsertion anchors) and
 * removes them from the layout; the workspace then closes those
 * panels so the center expands without remounting. Showing rebuilds
 * the subtrees panel-by-panel at their anchors and restores group
 * sizes, then verifies the result structurally against the snapshot.
 * If the imperative rebuild cannot reproduce the snapshot (dockview
 * leaf-split insertion cannot express every branch insertion),
 * `insertRegionIntoLayout` merges the snapshot back into the
 * serialized layout and the caller applies it with `fromJSON`,
 * which reproduces the tree exactly. Branch sizes restore verbatim
 * when the branch composition matches the snapshot; otherwise the
 * region keeps its recorded size and siblings scale proportionally,
 * so sequential hide/show of multiple regions returns to the exact
 * original arrangement.
 *
 * Everything here is framework-free (no React, no dockview runtime
 * calls) so the toggle logic is unit-tested directly; the imperative
 * shell lives in `workspace-actions.ts`.
 */

export type DockRegionId = 'left' | 'right' | 'bottom'

export const DOCK_REGION_IDS: DockRegionId[] = ['left', 'right', 'bottom']

export const REGION_LABELS: Record<DockRegionId, string> = {
  left: 'Left',
  right: 'Right',
  bottom: 'Bottom'
}

export type GridOrientation = 'HORIZONTAL' | 'VERTICAL'

export interface GridLeafNode {
  type: 'leaf'
  /** Dockview group id. */
  id: string
  views: PanelId[]
  activeView: PanelId
  /** Size along the parent branch axis, in px at snapshot time. */
  size: number
  /** Original serialized node, kept so unknown fields survive. */
  raw?: Record<string, unknown>
}

export interface GridBranchNode {
  type: 'branch'
  children: GridNode[]
  size: number
  /**
   * Split axis of this branch. Dockview serializes orientation only
   * at the grid root and derives the rest by depth parity; it is
   * stored explicitly here so branch collapses during hide/show
   * cannot silently flip a subtree's geometry. Serialization
   * re-normalizes the tree to dockview's alternating invariant.
   */
  orientation: GridOrientation
  raw?: Record<string, unknown>
}

export type GridNode = GridLeafNode | GridBranchNode

/** One removed subtree of a region, with its reinsertion anchors. */
export interface RegionEntrySnapshot {
  /** Serialized subtree removed from the grid (sizes intact). */
  node: GridNode
  /** Orientation of the branch the subtree was removed from. */
  parentOrientation: GridOrientation
  /** Which side of the center-path child the subtree sat on. */
  side: 'before' | 'after'
  /** Depth of the parent branch (0 = root branch). */
  depth: number
  /** Child index inside the parent branch at snapshot time. */
  indexInParent: number
  /** Sorted panel ids of the whole parent branch at snapshot time. */
  parentPanelIds: PanelId[]
  /** Sorted panel ids of the sibling subtree immediately before. */
  beforePanelIds: PanelId[] | null
  /** Sorted panel ids of the sibling subtree immediately after. */
  afterPanelIds: PanelId[] | null
  /** Parent-branch child sizes keyed by child panel-set signature. */
  branchChildSizes: Record<string, number>
  /** First panel of the center-path sibling subtree (rebuild anchor). */
  anchorPanelId: PanelId
  /** Child-index path from the grid root to this subtree. */
  path: number[]
}

/** Everything needed to restore one hidden region exactly. */
export interface RegionSnapshot {
  region: DockRegionId
  entries: RegionEntrySnapshot[]
  /** Serialized dockview panel records for the region's panels. */
  panels: Record<string, unknown>
  panelIds: PanelId[]
  /** Panel that was active at hide time, when it was in the region. */
  activePanelId: PanelId | null
  /** Center leaf's active panel at hide time. */
  centerPanelId: PanelId
}

export type HiddenRegions = Partial<Record<DockRegionId, RegionSnapshot>>

export interface RegionClassification {
  centerPanelId: PanelId
  centerLeafId: string
  regions: Record<DockRegionId, RegionEntrySnapshot[]>
}

// --- Small helpers -----------------------------------------------------

type AnyRecord = Record<string, unknown>

function isRecord(value: unknown): value is AnyRecord {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function finiteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function flipOrientation(orientation: GridOrientation): GridOrientation {
  return orientation === 'HORIZONTAL' ? 'VERTICAL' : 'HORIZONTAL'
}

export function nodePanelIds(node: GridNode): PanelId[] {
  if (node.type === 'leaf') return [...node.views]
  return node.children.flatMap(nodePanelIds)
}

/** Stable signature of a subtree's panel set (sorted ids). */
export function nodeSignature(node: GridNode): string {
  return [...nodePanelIds(node)].sort().join(',')
}

function panelSetSignature(panelIds: readonly PanelId[]): string {
  return [...panelIds].sort().join(',')
}

export function firstPanelId(node: GridNode): PanelId {
  if (node.type === 'leaf') return node.views[0]
  return firstPanelId(node.children[0])
}

function sortedPanelIds(node: GridNode): PanelId[] {
  return [...nodePanelIds(node)].sort()
}

// --- Serialized layout parsing -----------------------------------------

interface ParsedLayout {
  root: GridNode
  orientation: GridOrientation
  panels: Record<string, unknown>
  activeGroup: string | null
  /** Deep-cloned original layout record (floating/popout preserved). */
  raw: AnyRecord
}

function parseNode(raw: unknown, orientation: GridOrientation): GridNode | null {
  if (!isRecord(raw)) return null
  if (raw.type === 'leaf') {
    if (!isRecord(raw.data)) return null
    const views = Array.isArray(raw.data.views)
      ? raw.data.views.filter(isPanelId)
      : []
    if (views.length === 0) return null
    const activeView =
      isPanelId(raw.data.activeView) && views.includes(raw.data.activeView)
        ? raw.data.activeView
        : views[0]
    return {
      type: 'leaf',
      id: typeof raw.data.id === 'string' ? raw.data.id : '',
      views,
      activeView,
      size: finiteNumber(raw.size) ?? 0,
      raw: cloneJson(raw)
    }
  }
  if (raw.type === 'branch') {
    if (!Array.isArray(raw.data)) return null
    const children = raw.data
      .map((child) => parseNode(child, flipOrientation(orientation)))
      .filter((child): child is GridNode => child !== null)
    if (children.length === 0) return null
    const size = finiteNumber(raw.size)
    if (children.length === 1) {
      // A branch with one child collapses; the child inherits the
      // branch's size so proportions survive. The child's own
      // orientation (explicit) is unaffected by the collapse.
      const only = children[0]
      return { ...only, size: size ?? only.size }
    }
    return {
      type: 'branch',
      children,
      size: size ?? children.reduce((sum, child) => sum + child.size, 0),
      orientation,
      raw: cloneJson(raw)
    }
  }
  return null
}

function parseLayout(layout: unknown): ParsedLayout | null {
  if (!isRecord(layout)) return null
  if (!isRecord(layout.grid) || !isRecord(layout.grid.root)) return null
  const orientation: GridOrientation =
    layout.grid.orientation === 'VERTICAL' ? 'VERTICAL' : 'HORIZONTAL'
  const root = parseNode(layout.grid.root, orientation)
  if (!root) return null
  return {
    root,
    orientation,
    panels: isRecord(layout.panels) ? cloneJson(layout.panels) : {},
    activeGroup:
      typeof layout.activeGroup === 'string' ? layout.activeGroup : null,
    raw: cloneJson(layout)
  }
}

function serializeNode(node: GridNode): AnyRecord {
  if (node.type === 'leaf') {
    const rawData = isRecord(node.raw?.data) ? node.raw.data : {}
    return {
      ...(node.raw ?? {}),
      type: 'leaf',
      data: { ...rawData, id: node.id, views: node.views, activeView: node.activeView },
      size: node.size
    }
  }
  return {
    ...(node.raw ?? {}),
    type: 'branch',
    data: node.children.map(serializeNode),
    size: node.size
  }
}

/**
 * Restore dockview's alternating-orientation invariant: a branch
 * whose child branch shares its orientation (possible after a
 * single-child collapse) merges that child's children in place,
 * scaling their sizes to the merged child's size. Geometry is
 * unchanged; dockview derives orientations by depth parity, so the
 * serialized tree must alternate.
 */
function normalizeNode(node: GridNode): GridNode {
  if (node.type === 'leaf') return node
  const children: GridNode[] = []
  for (const child of node.children.map(normalizeNode)) {
    if (child.type === 'branch' && child.orientation === node.orientation) {
      const childTotal = child.children.reduce((sum, c) => sum + c.size, 0)
      for (const grandchild of child.children) {
        children.push({
          ...grandchild,
          size:
            childTotal > 0
              ? (grandchild.size / childTotal) * child.size
              : child.size / child.children.length
        })
      }
    } else {
      children.push(child)
    }
  }
  if (children.length === 1) return { ...children[0], size: node.size }
  return { ...node, children }
}

function buildSerialized(parsed: ParsedLayout): SerializedDockview {
  const rawGrid = isRecord(parsed.raw.grid) ? parsed.raw.grid : {}
  const root = normalizeNode(cloneJson(parsed.root))
  const out: AnyRecord = {
    ...parsed.raw,
    grid: {
      ...rawGrid,
      root: serializeNode(root),
      orientation: root.type === 'branch' ? root.orientation : parsed.orientation
    },
    panels: parsed.panels
  }
  if (parsed.activeGroup) {
    out.activeGroup = parsed.activeGroup
  } else {
    delete out.activeGroup
  }
  return out as unknown as SerializedDockview
}

/** All panel ids in a serialized layout (grid, floating, popout). */
export function layoutPanelIds(layout: unknown): PanelId[] {
  const parsed = parseLayout(layout)
  if (!parsed) return []
  const ids = new Set<PanelId>(nodePanelIds(parsed.root))
  for (const id of Object.keys(parsed.panels)) {
    if (isPanelId(id)) ids.add(id)
  }
  return [...ids]
}

// --- Center + region classification ------------------------------------

interface LeafPath {
  leaf: GridLeafNode
  /** Child indices from the root to the leaf. */
  path: number[]
}

function findLeafPath(
  root: GridNode,
  predicate: (leaf: GridLeafNode) => boolean
): LeafPath | null {
  if (root.type === 'leaf') {
    return predicate(root) ? { leaf: root, path: [] } : null
  }
  for (let i = 0; i < root.children.length; i++) {
    const found = findLeafPath(root.children[i], predicate)
    if (found) return { leaf: found.leaf, path: [i, ...found.path] }
  }
  return null
}

const CENTER_PANEL_PRIORITY: PanelId[] = ['graph', 'table', 'map', 'relationships']

function findCenterLeafPath(root: GridNode): LeafPath | null {
  for (const panelId of CENTER_PANEL_PRIORITY) {
    const found = findLeafPath(root, (leaf) => leaf.views.includes(panelId))
    if (found) return found
  }
  return null
}

function nodeAtPath(root: GridNode, path: readonly number[]): GridNode | null {
  let node: GridNode = root
  for (const index of path) {
    if (node.type !== 'branch') return null
    const next = node.children[index]
    if (!next) return null
    node = next
  }
  return node
}

function classifyParsed(parsed: ParsedLayout): RegionClassification | null {
  const center = findCenterLeafPath(parsed.root)
  if (!center) return null
  const regions: Record<DockRegionId, RegionEntrySnapshot[]> = {
    left: [],
    right: [],
    bottom: []
  }
  for (let depth = 0; depth < center.path.length; depth++) {
    const branch = nodeAtPath(parsed.root, center.path.slice(0, depth))
    if (!branch || branch.type !== 'branch') continue
    const orientation = branch.orientation
    const childIndex = center.path[depth]
    const anchorPanelId = firstPanelId(branch.children[childIndex])
    const branchChildSizes: Record<string, number> = {}
    for (const child of branch.children) {
      branchChildSizes[nodeSignature(child)] = child.size
    }
    branch.children.forEach((child, j) => {
      if (j === childIndex) return
      const side: 'before' | 'after' = j < childIndex ? 'before' : 'after'
      const region: DockRegionId | null =
        orientation === 'HORIZONTAL'
          ? side === 'before'
            ? 'left'
            : 'right'
          : side === 'after'
            ? 'bottom'
            : null // Above the center: belongs to no region.
      if (!region) return
      regions[region].push({
        node: cloneJson(child),
        parentOrientation: orientation,
        side,
        depth,
        indexInParent: j,
        parentPanelIds: sortedPanelIds(branch),
        beforePanelIds: j > 0 ? sortedPanelIds(branch.children[j - 1]) : null,
        afterPanelIds:
          j < branch.children.length - 1
            ? sortedPanelIds(branch.children[j + 1])
            : null,
        branchChildSizes: { ...branchChildSizes },
        anchorPanelId,
        path: [...center.path.slice(0, depth), j]
      })
    })
  }
  return {
    centerPanelId: center.leaf.activeView,
    centerLeafId: center.leaf.id,
    regions
  }
}

/**
 * Classify a serialized layout into center + left/right/bottom
 * regions. Null when the layout has no center leaf (no graph or
 * view panel docked) — region toggles are inert then.
 */
export function classifyLayoutRegions(
  layout: unknown
): RegionClassification | null {
  const parsed = parseLayout(layout)
  return parsed ? classifyParsed(parsed) : null
}

/** Panel ids currently occupying a region in a serialized layout. */
export function regionPanelIdsFromLayout(
  layout: unknown,
  region: DockRegionId
): PanelId[] {
  const classification = classifyLayoutRegions(layout)
  if (!classification) return []
  return classification.regions[region].flatMap((entry) =>
    nodePanelIds(entry.node)
  )
}

// --- Hide: snapshot + remove -------------------------------------------

function collapseBranches(node: GridNode): GridNode {
  if (node.type === 'leaf') return node
  const children = node.children.map(collapseBranches)
  if (children.length === 1) {
    return { ...children[0], size: node.size }
  }
  return { ...node, children }
}

function removeEntries(
  root: GridNode,
  entries: readonly RegionEntrySnapshot[]
): GridNode {
  const next = cloneJson(root)
  const ordered = [...entries].sort(
    (a, b) =>
      b.path.length - a.path.length ||
      b.path[b.path.length - 1] - a.path[a.path.length - 1]
  )
  for (const entry of ordered) {
    const parent = nodeAtPath(next, entry.path.slice(0, -1))
    if (!parent || parent.type !== 'branch') continue
    parent.children.splice(entry.path[entry.path.length - 1], 1)
  }
  return collapseBranches(next)
}

/**
 * Snapshot a region for hiding: returns the snapshot plus the
 * layout with the region removed (center expanded into the freed
 * space by dockview's split normalization). Null when the region
 * has no panels or the layout has no center.
 */
export function createRegionSnapshot(
  layout: unknown,
  region: DockRegionId
): { snapshot: RegionSnapshot; visibleLayout: SerializedDockview } | null {
  const parsed = parseLayout(layout)
  if (!parsed) return null
  const classification = classifyParsed(parsed)
  if (!classification) return null
  const entries = classification.regions[region]
  if (entries.length === 0) return null

  const panelIds = entries.flatMap((entry) => nodePanelIds(entry.node))
  const panels: Record<string, unknown> = {}
  for (const id of panelIds) {
    panels[id] =
      parsed.panels[id] ??
      { id, component: id, title: PANEL_DEFS[id].title }
  }

  let activePanelId: PanelId | null = null
  if (parsed.activeGroup) {
    const activeLeaf = findLeafPath(
      parsed.root,
      (leaf) => leaf.id === parsed.activeGroup
    )
    if (activeLeaf && panelIds.includes(activeLeaf.leaf.activeView)) {
      activePanelId = activeLeaf.leaf.activeView
    }
  }

  const snapshot: RegionSnapshot = {
    region,
    entries: cloneJson(entries),
    panels,
    panelIds,
    activePanelId,
    centerPanelId: classification.centerPanelId
  }

  const visibleRoot = removeEntries(parsed.root, entries)
  const visiblePanels = { ...parsed.panels }
  for (const id of panelIds) delete visiblePanels[id]
  const removedLeafIds = new Set(
    entries.flatMap((entry) =>
      collectLeaves(entry.node).map((leaf) => leaf.id)
    )
  )
  const visibleLayout = buildSerialized({
    ...parsed,
    root: visibleRoot,
    panels: visiblePanels,
    activeGroup:
      parsed.activeGroup && removedLeafIds.has(parsed.activeGroup)
        ? classification.centerLeafId
        : parsed.activeGroup
  })
  return { snapshot, visibleLayout }
}

// --- Show: serialized merge (fallback + virtual merges) ----------------

interface InsertCounts {
  before: number
  after: number
}

function applyBranchSizes(
  branch: GridBranchNode,
  inserted: GridNode,
  previousTotal: number,
  recorded: Record<string, number>,
  centerChild: GridNode | null
): void {
  const childSigs = branch.children.map(nodeSignature)
  const recordedSigs = Object.keys(recorded)
  const compositionMatches =
    childSigs.length === recordedSigs.length &&
    childSigs.every((sig) => recordedSigs.includes(sig))
  if (compositionMatches) {
    for (const child of branch.children) {
      child.size = recorded[nodeSignature(child)]
    }
    return
  }
  if (previousTotal <= 0) return
  // Composition changed while hidden (another region still hidden,
  // a panel opened/closed, a sibling resized): the region returns
  // at its recorded size, untouched siblings keep their current
  // sizes, and the center child absorbs the difference — it is the
  // flexible remainder in every preset. This keeps sequential
  // hide/show of multiple regions exact.
  let entrySize = inserted.size > 0 ? inserted.size : previousTotal * 0.25
  entrySize = Math.min(entrySize, previousTotal * 0.85)
  const others = branch.children.filter((child) => child !== inserted)
  const absorber =
    centerChild && others.includes(centerChild) ? centerChild : null
  if (absorber) {
    const fixedSum = others
      .filter((child) => child !== absorber)
      .reduce((sum, child) => sum + child.size, 0)
    const absorbed = previousTotal - entrySize - fixedSum
    if (absorbed >= 40) {
      absorber.size = absorbed
      inserted.size = entrySize
      return
    }
  }
  const remaining = previousTotal - entrySize
  const othersSum = others.reduce((sum, child) => sum + child.size, 0)
  for (const child of others) {
    child.size =
      othersSum > 0
        ? (child.size / othersSum) * remaining
        : remaining / others.length
  }
  inserted.size = entrySize
}

function symmetricDifferenceSize(a: readonly PanelId[], b: readonly PanelId[]): number {
  const setA = new Set(a)
  const setB = new Set(b)
  let diff = 0
  for (const id of setA) if (!setB.has(id)) diff++
  for (const id of setB) if (!setA.has(id)) diff++
  return diff
}

function insertEntry(
  root: GridNode,
  entry: RegionEntrySnapshot,
  counts: Map<GridBranchNode, InsertCounts>
): GridNode {
  const anchorPath =
    findLeafPath(root, (leaf) => leaf.views.includes(entry.anchorPanelId)) ??
    findCenterLeafPath(root)
  if (!anchorPath) return root

  const insertedNode = cloneJson(entry.node)

  // Candidate parent branches: ancestors of the anchor leaf whose
  // orientation matches the branch the entry was removed from.
  let best: { branch: GridBranchNode; childIndex: number; diff: number; depth: number } | null =
    null
  for (let depth = 0; depth < anchorPath.path.length; depth++) {
    const branch = nodeAtPath(root, anchorPath.path.slice(0, depth))
    if (!branch || branch.type !== 'branch') continue
    if (branch.orientation !== entry.parentOrientation) {
      continue
    }
    const diff = symmetricDifferenceSize(
      nodePanelIds(branch),
      entry.parentPanelIds
    )
    if (!best || diff < best.diff || (diff === best.diff && depth > best.depth)) {
      best = { branch, childIndex: anchorPath.path[depth], diff, depth }
    }
  }

  if (best) {
    const { branch, childIndex } = best
    const branchCounts = counts.get(branch) ?? { before: 0, after: 0 }
    let insertIndex: number | undefined
    if (entry.afterPanelIds) {
      const sig = panelSetSignature(entry.afterPanelIds)
      const k = branch.children.findIndex((child) => nodeSignature(child) === sig)
      if (k >= 0) insertIndex = k
    }
    if (insertIndex === undefined && entry.beforePanelIds) {
      const sig = panelSetSignature(entry.beforePanelIds)
      const k = branch.children.findIndex((child) => nodeSignature(child) === sig)
      if (k >= 0) insertIndex = k + 1
    }
    if (insertIndex === undefined) {
      insertIndex =
        entry.side === 'before'
          ? childIndex - branchCounts.before
          : childIndex + 1 + branchCounts.after
    }
    insertIndex = Math.max(0, Math.min(insertIndex, branch.children.length))
    const previousTotal = branch.children.reduce(
      (sum, child) => sum + child.size,
      0
    )
    const centerChild = branch.children[childIndex]
    branch.children.splice(insertIndex, 0, insertedNode)
    if (entry.side === 'before') branchCounts.before++
    else branchCounts.after++
    counts.set(branch, branchCounts)
    applyBranchSizes(
      branch,
      insertedNode,
      previousTotal,
      entry.branchChildSizes,
      centerChild
    )
    return root
  }

  // The parent branch collapsed while the region was hidden (or the
  // anchor territory was restructured): wrap the highest anchor-path
  // node that still fits inside the recorded parent territory.
  let wrapPath: number[] | null = null
  for (let depth = 0; depth <= anchorPath.path.length; depth++) {
    const candidate = nodeAtPath(root, anchorPath.path.slice(0, depth))
    if (!candidate) break
    const ids = nodePanelIds(candidate)
    if (ids.every((id) => entry.parentPanelIds.includes(id))) {
      wrapPath = anchorPath.path.slice(0, depth)
      break
    }
  }
  const targetPath = wrapPath ?? anchorPath.path
  const target = nodeAtPath(root, targetPath)
  if (!target) return root
  const previousTotal = target.size
  const wrapped: GridBranchNode = {
    type: 'branch',
    children:
      entry.side === 'before' ? [insertedNode, target] : [target, insertedNode],
    size: target.size,
    orientation: entry.parentOrientation
  }
  applyBranchSizes(
    wrapped,
    insertedNode,
    previousTotal,
    entry.branchChildSizes,
    target
  )
  if (targetPath.length === 0) return wrapped
  const parent = nodeAtPath(root, targetPath.slice(0, -1))
  if (!parent || parent.type !== 'branch') return root
  parent.children[targetPath[targetPath.length - 1]] = wrapped
  return root
}

/** Entry order for serialized insertion (deepest first). */
export function sortEntriesForInsert(
  entries: readonly RegionEntrySnapshot[]
): RegionEntrySnapshot[] {
  return [...entries].sort((a, b) => {
    if (b.depth !== a.depth) return b.depth - a.depth
    if (a.side === 'before' && b.side === 'before') {
      return b.indexInParent - a.indexInParent
    }
    if (a.side === 'after' && b.side === 'after') {
      return a.indexInParent - b.indexInParent
    }
    return a.side === 'before' ? -1 : 1
  })
}

/**
 * Merge a hidden region back into a serialized layout. The result
 * reproduces the pre-hide tree exactly when nothing else changed;
 * panels opened/closed/moved while hidden are preserved (the region
 * reinserts around them at its recorded anchors and sizes).
 */
export function insertRegionIntoLayout(
  layout: unknown,
  snapshot: RegionSnapshot
): SerializedDockview | null {
  const parsed = parseLayout(layout)
  if (!parsed) return null
  let root = parsed.root
  const counts = new Map<GridBranchNode, InsertCounts>()
  for (const entry of sortEntriesForInsert(snapshot.entries)) {
    root = insertEntry(root, entry, counts)
  }
  const entryPanelIds = new Set(
    snapshot.entries.flatMap((entry) => nodePanelIds(entry.node))
  )
  const panels = { ...parsed.panels }
  for (const id of entryPanelIds) {
    panels[id] =
      snapshot.panels[id] ?? { id, component: id, title: PANEL_DEFS[id].title }
  }
  let activeGroup = parsed.activeGroup
  if (snapshot.activePanelId) {
    const leaf = findLeafPath(root, (l) =>
      l.views.includes(snapshot.activePanelId as PanelId)
    )
    if (leaf) activeGroup = leaf.leaf.id
  }
  if (
    activeGroup &&
    !findLeafPath(root, (leaf) => leaf.id === activeGroup)
  ) {
    const center = findCenterLeafPath(root)
    activeGroup = center ? center.leaf.id : null
  }
  return buildSerialized({ ...parsed, root, panels, activeGroup })
}

/** Layout with every hidden region merged back (virtual show-all). */
export function mergeHiddenRegionsIntoLayout(
  layout: unknown,
  hidden: HiddenRegions
): SerializedDockview | null {
  let current: SerializedDockview | null =
    layout && typeof layout === 'object'
      ? (layout as SerializedDockview)
      : null
  if (!current) return null
  for (const region of DOCK_REGION_IDS) {
    const snapshot = hidden[region]
    if (!snapshot) continue
    const merged = insertRegionIntoLayout(current, snapshot)
    if (merged) current = merged
  }
  return current
}

// --- Imperative rebuild plan -------------------------------------------

export interface PanelBuildStep {
  panelId: PanelId
  referencePanelId: PanelId
  direction: 'left' | 'right' | 'above' | 'below' | 'within'
  inactive: boolean
  initialWidth?: number
  initialHeight?: number
}

export interface LeafTarget {
  views: PanelId[]
  activeView: PanelId
  width?: number
  height?: number
}

function collectLeaves(node: GridNode): GridLeafNode[] {
  if (node.type === 'leaf') return [node]
  return node.children.flatMap(collectLeaves)
}

function walkLeaves(
  node: GridNode,
  acc: { width?: number; height?: number },
  out: LeafTarget[]
): void {
  if (node.type === 'leaf') {
    out.push({
      views: [...node.views],
      activeView: node.activeView,
      width: acc.width,
      height: acc.height
    })
    return
  }
  for (const child of node.children) {
    walkLeaves(
      child,
      node.orientation === 'HORIZONTAL'
        ? { ...acc, width: child.size }
        : { ...acc, height: child.size },
      out
    )
  }
}

/** Per-group target sizes/active tabs for the imperative rebuild. */
export function leafTargets(entry: RegionEntrySnapshot): LeafTarget[] {
  const out: LeafTarget[] = []
  const acc =
    entry.parentOrientation === 'HORIZONTAL'
      ? { width: entry.node.size }
      : { height: entry.node.size }
  walkLeaves(entry.node, acc, out)
  return out
}

function buildNodeSteps(
  node: GridNode,
  referencePanelId: PanelId,
  direction: PanelBuildStep['direction'],
  acc: { width?: number; height?: number },
  steps: PanelBuildStep[]
): void {
  if (node.type === 'leaf') {
    node.views.forEach((view, index) => {
      steps.push({
        panelId: view,
        referencePanelId: index === 0 ? referencePanelId : node.views[0],
        direction: index === 0 ? direction : 'within',
        inactive: view !== node.activeView,
        initialWidth: index === 0 ? acc.width : undefined,
        initialHeight: index === 0 ? acc.height : undefined
      })
    })
    return
  }
  node.children.forEach((child, index) => {
    buildNodeSteps(
      child,
      index === 0 ? referencePanelId : firstPanelId(node.children[index - 1]),
      index === 0
        ? direction
        : node.orientation === 'HORIZONTAL'
          ? 'right'
          : 'below',
      node.orientation === 'HORIZONTAL'
        ? { ...acc, width: child.size }
        : { ...acc, height: child.size },
      steps
    )
  })
}

/**
 * Panel-by-panel rebuild plan for one entry: successive leaf splits
 * from the entry's anchor panel. The caller executes the steps with
 * `addPanel`, then applies `leafTargets` sizes and verifies with
 * `verifyRegionRestored`.
 */
export function flattenEntryBuild(entry: RegionEntrySnapshot): PanelBuildStep[] {
  const steps: PanelBuildStep[] = []
  const direction: PanelBuildStep['direction'] =
    entry.parentOrientation === 'HORIZONTAL'
      ? entry.side === 'before'
        ? 'left'
        : 'right'
      : entry.side === 'before'
        ? 'above'
        : 'below'
  const acc =
    entry.parentOrientation === 'HORIZONTAL'
      ? { width: entry.node.size }
      : { height: entry.node.size }
  buildNodeSteps(entry.node, entry.anchorPanelId, direction, acc, steps)
  return steps
}

/**
 * Entry order for the imperative rebuild: farthest-from-center
 * first, so each split lands between the anchor and previously
 * placed entries in the correct order.
 */
export function sortEntriesForBuild(
  entries: readonly RegionEntrySnapshot[]
): RegionEntrySnapshot[] {
  return [...entries].sort((a, b) => {
    if (b.depth !== a.depth) return b.depth - a.depth
    if (a.side === 'before' && b.side === 'before') {
      return a.indexInParent - b.indexInParent
    }
    if (a.side === 'after' && b.side === 'after') {
      return b.indexInParent - a.indexInParent
    }
    return a.side === 'before' ? -1 : 1
  })
}

/**
 * Structural verification: the layout's region matches the snapshot
 * (same subtrees by panel set, same tab order and active tabs).
 * Sizes are not compared — container resizes legitimately change
 * them; the rebuild restores recorded sizes on a best-effort basis
 * and dockview normalizes proportions.
 */
export function verifyRegionRestored(
  layout: unknown,
  snapshot: RegionSnapshot
): boolean {
  const parsed = parseLayout(layout)
  if (!parsed) return false
  const classification = classifyParsed(parsed)
  if (!classification) return false
  const actualSigs = classification.regions[snapshot.region]
    .map((entry) => nodeSignature(entry.node))
    .sort()
  const expectedSigs = snapshot.entries
    .map((entry) => nodeSignature(entry.node))
    .sort()
  if (JSON.stringify(actualSigs) !== JSON.stringify(expectedSigs)) {
    return false
  }
  for (const entry of snapshot.entries) {
    for (const leaf of collectLeaves(entry.node)) {
      const actual = findLeafPath(parsed.root, (l) =>
        l.views.includes(leaf.views[0])
      )
      if (!actual) return false
      if (JSON.stringify(actual.leaf.views) !== JSON.stringify(leaf.views)) {
        return false
      }
      if (actual.leaf.activeView !== leaf.activeView) return false
    }
  }
  return true
}

// --- Snapshot mutation / lookup ----------------------------------------

function pruneNodePanels(
  node: GridNode,
  remove: ReadonlySet<PanelId>
): GridNode | null {
  if (node.type === 'leaf') {
    const views = node.views.filter((view) => !remove.has(view))
    if (views.length === 0) return null
    return {
      ...node,
      views,
      activeView: views.includes(node.activeView) ? node.activeView : views[0]
    }
  }
  const children = node.children
    .map((child) => pruneNodePanels(child, remove))
    .filter((child): child is GridNode => child !== null)
  if (children.length === 0) return null
  if (children.length === 1) return { ...children[0], size: node.size }
  return { ...node, children }
}

/**
 * Remove one panel from a hidden snapshot (the panel was closed for
 * real while its group was hidden, or it reappeared in the visible
 * layout). Null when the snapshot has no panels left.
 */
export function removePanelFromSnapshot(
  snapshot: RegionSnapshot,
  panelId: PanelId
): RegionSnapshot | null {
  if (!snapshot.panelIds.includes(panelId)) return snapshot
  const remove = new Set<PanelId>([panelId])
  const entries = snapshot.entries
    .map((entry) => {
      const node = pruneNodePanels(cloneJson(entry.node), remove)
      return node ? { ...entry, node } : null
    })
    .filter((entry): entry is RegionEntrySnapshot => entry !== null)
  const panelIds = entries.flatMap((entry) => nodePanelIds(entry.node))
  if (panelIds.length === 0) return null
  const panels = { ...snapshot.panels }
  delete panels[panelId]
  return {
    ...snapshot,
    entries,
    panels,
    panelIds,
    activePanelId:
      snapshot.activePanelId === panelId ? null : snapshot.activePanelId
  }
}

/** Which hidden region (if any) currently holds a panel. */
export function findHiddenRegionForPanel(
  hidden: HiddenRegions,
  panelId: PanelId
): DockRegionId | null {
  for (const region of DOCK_REGION_IDS) {
    if (hidden[region]?.panelIds.includes(panelId)) return region
  }
  return null
}

/** Region a panel docks into by default (null = center group). */
export function regionForPanelDefault(panelId: PanelId): DockRegionId | null {
  switch (PANEL_DEFS[panelId].openDirection) {
    case 'left':
      return 'left'
    case 'right':
      return 'right'
    case 'below':
      return 'bottom'
    default:
      return null
  }
}

/**
 * Reconcile stored snapshots with a layout about to be restored:
 * panels already present in the layout leave their snapshots, and
 * when the layout already occupies a hidden region's territory the
 * snapshot merges back in (the region becomes visible). This keeps
 * reloads coherent even if the saved layout and snapshots were
 * written by different app versions. It is a recovery path: every
 * panel is preserved and visible afterwards, but merged panels
 * follow their pruned snapshot subtrees, so grouping may differ
 * from the original hide-time arrangement.
 */
export function reconcileHiddenRegions(
  layout: SerializedDockview,
  hidden: HiddenRegions
): { layout: SerializedDockview; hidden: HiddenRegions } {
  let current = layout
  const out: HiddenRegions = {}
  for (const region of DOCK_REGION_IDS) {
    let snapshot: RegionSnapshot | null = hidden[region] ?? null
    if (!snapshot) continue
    const present = new Set(layoutPanelIds(current))
    for (const panelId of [...snapshot.panelIds]) {
      if (present.has(panelId)) {
        snapshot = removePanelFromSnapshot(snapshot, panelId)
        if (!snapshot) break
      }
    }
    if (!snapshot) continue
    if (regionPanelIdsFromLayout(current, region).length > 0) {
      const merged = insertRegionIntoLayout(current, snapshot)
      if (merged) {
        current = merged
        continue
      }
    }
    out[region] = snapshot
  }
  return { layout: current, hidden: out }
}

// --- Persistence sanitizing ---------------------------------------------

function parseStoredNode(
  raw: unknown,
  orientation: GridOrientation
): GridNode | null {
  if (!isRecord(raw)) return null
  if (raw.type === 'leaf') {
    const views = Array.isArray(raw.views) ? raw.views.filter(isPanelId) : []
    if (views.length === 0) return null
    return {
      type: 'leaf',
      id: typeof raw.id === 'string' ? raw.id : '',
      views,
      activeView:
        isPanelId(raw.activeView) && views.includes(raw.activeView)
          ? raw.activeView
          : views[0],
      size: finiteNumber(raw.size) ?? 0,
      raw: isRecord(raw.raw) ? cloneJson(raw.raw) : undefined
    }
  }
  if (raw.type === 'branch') {
    const children = Array.isArray(raw.children)
      ? raw.children
          .map((child) => parseStoredNode(child, flipOrientation(orientation)))
          .filter((child): child is GridNode => child !== null)
      : []
    if (children.length === 0) return null
    const size = finiteNumber(raw.size)
    if (children.length === 1) {
      return { ...children[0], size: size ?? children[0].size }
    }
    return {
      type: 'branch',
      children,
      size: size ?? children.reduce((sum, child) => sum + child.size, 0),
      orientation:
        raw.orientation === 'VERTICAL' || raw.orientation === 'HORIZONTAL'
          ? raw.orientation
          : orientation,
      raw: isRecord(raw.raw) ? cloneJson(raw.raw) : undefined
    }
  }
  return null
}

function sanitizeEntry(raw: unknown): RegionEntrySnapshot | null {
  if (!isRecord(raw)) return null
  const parentOrientation: GridOrientation =
    raw.parentOrientation === 'VERTICAL' ? 'VERTICAL' : 'HORIZONTAL'
  const node = parseStoredNode(raw.node, flipOrientation(parentOrientation))
  if (!node) return null
  const panelList = (value: unknown): PanelId[] =>
    Array.isArray(value) ? value.filter(isPanelId) : []
  const branchChildSizes: Record<string, number> = {}
  if (isRecord(raw.branchChildSizes)) {
    for (const [sig, size] of Object.entries(raw.branchChildSizes)) {
      const n = finiteNumber(size)
      if (n !== null) branchChildSizes[sig] = n
    }
  }
  return {
    node,
    parentOrientation,
    side: raw.side === 'before' ? 'before' : 'after',
    depth: Math.max(0, Math.floor(finiteNumber(raw.depth) ?? 0)),
    indexInParent: Math.max(0, Math.floor(finiteNumber(raw.indexInParent) ?? 0)),
    parentPanelIds: panelList(raw.parentPanelIds),
    beforePanelIds: Array.isArray(raw.beforePanelIds)
      ? panelList(raw.beforePanelIds)
      : null,
    afterPanelIds: Array.isArray(raw.afterPanelIds)
      ? panelList(raw.afterPanelIds)
      : null,
    branchChildSizes,
    anchorPanelId: isPanelId(raw.anchorPanelId)
      ? raw.anchorPanelId
      : firstPanelId(node),
    path: Array.isArray(raw.path)
      ? raw.path.filter(
          (n): n is number => typeof n === 'number' && Number.isFinite(n)
        )
      : []
  }
}

/** Validate/normalize one stored snapshot; null when unusable. */
export function sanitizeRegionSnapshot(
  raw: unknown,
  region: DockRegionId
): RegionSnapshot | null {
  if (!isRecord(raw)) return null
  const entries = Array.isArray(raw.entries)
    ? raw.entries
        .map(sanitizeEntry)
        .filter((entry): entry is RegionEntrySnapshot => entry !== null)
    : []
  if (entries.length === 0) return null
  let panelIds = entries.flatMap((entry) => nodePanelIds(entry.node))
  // The graph is the center; it can never belong to a region.
  let snapshot: RegionSnapshot = {
    region,
    entries,
    panels: {},
    panelIds,
    activePanelId: null,
    centerPanelId: isPanelId(raw.centerPanelId) ? raw.centerPanelId : 'graph'
  }
  if (panelIds.includes('graph')) {
    const pruned = removePanelFromSnapshot(snapshot, 'graph')
    if (!pruned) return null
    snapshot = pruned
    panelIds = snapshot.panelIds
  }
  const storedPanels = isRecord(raw.panels) ? raw.panels : {}
  const panels: Record<string, unknown> = {}
  for (const id of panelIds) {
    panels[id] =
      storedPanels[id] ?? { id, component: id, title: PANEL_DEFS[id].title }
  }
  return {
    ...snapshot,
    panels,
    activePanelId:
      isPanelId(raw.activePanelId) && panelIds.includes(raw.activePanelId)
        ? raw.activePanelId
        : null
  }
}

/** Migrate persisted per-sketch hidden-region state. */
export function sanitizeHiddenRegions(
  raw: unknown
): Record<string, HiddenRegions> {
  const out: Record<string, HiddenRegions> = {}
  if (!isRecord(raw)) return out
  for (const [sketchId, value] of Object.entries(raw)) {
    if (!isRecord(value)) continue
    const hidden: HiddenRegions = {}
    for (const region of DOCK_REGION_IDS) {
      const snapshot = sanitizeRegionSnapshot(value[region], region)
      if (snapshot) hidden[region] = snapshot
    }
    if (Object.keys(hidden).length > 0) out[sketchId] = hidden
  }
  return out
}
