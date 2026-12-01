/**
 * Pure layout functions for the command-palette "Reorganize graph" actions.
 * Each takes raw graph nodes/edges (the `nds`/`rls` payload shape) and
 * returns positions to persist via sketchService.updateNodePositions.
 * Coordinates are centered near the origin; the force graph pins nodes
 * with fx/fy from these x/y values.
 */

export interface LayoutNode {
  id: string
  nodeType: string
  nodeLabel?: string
  nodeProperties?: Record<string, unknown>
  x?: number
  y?: number
}

export interface LayoutEdge {
  source: string | { id: string }
  target: string | { id: string }
  label?: string
  type?: string
  caption?: string
  properties?: Record<string, unknown>
}

export interface NodePosition {
  nodeId: string
  x: number
  y: number
}

export type LayoutKind = 'clusters' | 'family_tree' | 'radial' | 'timeline' | 'grid'

const SPACING = 110

const edgeEndId = (end: string | { id: string }): string =>
  typeof end === 'string' ? end : end.id

const nodeLabel = (node: LayoutNode): string =>
  node.nodeLabel || String(node.nodeProperties?.label ?? node.id)

/**
 * Display order for node types in type-grouped layouts. Types not
 * listed sort after the listed ones, alphabetically.
 */
const TYPE_ORDER = [
  'individual',
  'phone',
  'email',
  'username',
  'location',
  'document',
  'image',
  'file',
  'courtcase',
  'socialaccount',
  'website',
  'organization',
  'domain',
  'ip'
]

const typeRank = (nodeType: string): number => {
  const rank = TYPE_ORDER.indexOf(nodeType.toLowerCase())
  return rank === -1 ? TYPE_ORDER.length : rank
}

const byTypeOrder = (a: string, b: string): number =>
  typeRank(a) - typeRank(b) || a.localeCompare(b)

const byTypeThenLabel = (a: LayoutNode, b: LayoutNode): number =>
  byTypeOrder(a.nodeType, b.nodeType) || nodeLabel(a).localeCompare(nodeLabel(b))

/** Undirected adjacency over the given edges. */
const buildAdjacency = (
  nodes: LayoutNode[],
  edges: LayoutEdge[],
  predicate?: (edge: LayoutEdge) => boolean
): Map<string, Set<string>> => {
  const adjacency = new Map<string, Set<string>>()
  nodes.forEach((n) => adjacency.set(n.id, new Set()))
  edges.forEach((edge) => {
    if (predicate && !predicate(edge)) return
    const a = edgeEndId(edge.source)
    const b = edgeEndId(edge.target)
    if (!adjacency.has(a) || !adjacency.has(b)) return
    adjacency.get(a)!.add(b)
    adjacency.get(b)!.add(a)
  })
  return adjacency
}

const primarySubjectIds = (nodes: LayoutNode[]): string[] =>
  nodes
    .filter((n) => n.nodeProperties?.investigation_role === 'primary_subject')
    .map((n) => n.id)

/** BFS depths from the given roots; unreached nodes get depth = maxDepth + 1. */
const bfsDepths = (
  adjacency: Map<string, Set<string>>,
  roots: string[]
): Map<string, number> => {
  const depth = new Map<string, number>()
  const queue: string[] = []
  roots.forEach((r) => {
    if (adjacency.has(r) && !depth.has(r)) {
      depth.set(r, 0)
      queue.push(r)
    }
  })
  while (queue.length > 0) {
    const current = queue.shift()!
    const d = depth.get(current)!
    adjacency.get(current)?.forEach((next) => {
      if (!depth.has(next)) {
        depth.set(next, d + 1)
        queue.push(next)
      }
    })
  }
  const maxDepth = depth.size > 0 ? Math.max(...depth.values()) : 0
  adjacency.forEach((_neighbors, id) => {
    if (!depth.has(id)) depth.set(id, maxDepth + 1)
  })
  return depth
}

/** Lay nodes out in a centered grid block with its top-left at (originX, originY). */
const gridBlock = (
  nodes: LayoutNode[],
  originX: number,
  originY: number,
  spacing = SPACING
): NodePosition[] => {
  if (nodes.length === 0) return []
  const cols = Math.ceil(Math.sqrt(nodes.length))
  return nodes.map((node, i) => ({
    nodeId: node.id,
    x: originX + (i % cols) * spacing,
    y: originY + Math.floor(i / cols) * spacing
  }))
}

/** Group nodes into one grid cluster per node type, clusters tiled in a grid. */
export const layoutClusters = (nodes: LayoutNode[]): NodePosition[] => {
  const groups = new Map<string, LayoutNode[]>()
  ;[...nodes].sort(byTypeThenLabel).forEach((node) => {
    const group = groups.get(node.nodeType) ?? []
    group.push(node)
    groups.set(node.nodeType, group)
  })
  const groupList = [...groups.entries()].sort((a, b) => byTypeOrder(a[0], b[0]))
  const clusterCols = Math.max(1, Math.ceil(Math.sqrt(groupList.length)))
  const positions: NodePosition[] = []
  let rowY = 0
  for (let row = 0; row * clusterCols < groupList.length; row++) {
    let rowX = 0
    let rowHeight = 0
    for (let col = 0; col < clusterCols; col++) {
      const entry = groupList[row * clusterCols + col]
      if (!entry) break
      const members = entry[1]
      const blockCols = Math.ceil(Math.sqrt(members.length))
      const blockRows = Math.ceil(members.length / blockCols)
      positions.push(...gridBlock(members, rowX, rowY))
      rowX += blockCols * SPACING + SPACING * 1.5
      rowHeight = Math.max(rowHeight, blockRows * SPACING)
    }
    rowY += rowHeight + SPACING * 1.5
  }
  return positions
}

const isRelatedEdge = (edge: LayoutEdge): boolean => {
  const text = `${edge.label ?? ''} ${edge.type ?? ''} ${edge.caption ?? ''}`.toUpperCase()
  return text.includes('RELATED')
}

const isSpouseEdge = (edge: LayoutEdge): boolean => {
  const relationship = String(edge.properties?.relationship ?? '').toLowerCase()
  const text = `${relationship} ${edge.caption ?? ''}`.toLowerCase()
  return ['spouse', 'wife', 'husband', 'married', 'partner'].some((w) => text.includes(w))
}

/**
 * Family tree: BFS layers from the primary subjects over RELATED_TO edges.
 * Spouses are pulled onto their partner's layer. Non-Individual nodes go
 * into a cluster row beneath the tree.
 */
export const layoutFamilyTree = (nodes: LayoutNode[], edges: LayoutEdge[]): NodePosition[] => {
  const individuals = nodes.filter((n) => n.nodeType.toLowerCase() === 'individual')
  const others = nodes.filter((n) => n.nodeType.toLowerCase() !== 'individual')
  const adjacency = buildAdjacency(individuals, edges, isRelatedEdge)
  const roots = primarySubjectIds(individuals)
  const depth = bfsDepths(adjacency, roots.length > 0 ? roots : individuals.slice(0, 1).map((n) => n.id))

  // Spouses share a layer: align each spouse pair to the shallower depth.
  edges.filter(isSpouseEdge).forEach((edge) => {
    const a = edgeEndId(edge.source)
    const b = edgeEndId(edge.target)
    if (depth.has(a) && depth.has(b)) {
      const shared = Math.min(depth.get(a)!, depth.get(b)!)
      depth.set(a, shared)
      depth.set(b, shared)
    }
  })

  const layers = new Map<number, LayoutNode[]>()
  individuals.forEach((node) => {
    const d = depth.get(node.id) ?? 0
    const layer = layers.get(d) ?? []
    layer.push(node)
    layers.set(d, layer)
  })

  const positions: NodePosition[] = []
  const sortedDepths = [...layers.keys()].sort((a, b) => a - b)
  sortedDepths.forEach((d) => {
    const layer = layers.get(d)!.sort((a, b) => nodeLabel(a).localeCompare(nodeLabel(b)))
    const width = (layer.length - 1) * SPACING * 1.4
    layer.forEach((node, i) => {
      positions.push({ nodeId: node.id, x: i * SPACING * 1.4 - width / 2, y: d * SPACING * 1.6 })
    })
  })

  if (others.length > 0) {
    const bottomY = (sortedDepths.length > 0 ? Math.max(...sortedDepths) + 2 : 2) * SPACING * 1.6
    const sorted = [...others].sort(byTypeThenLabel)
    const cols = Math.min(sorted.length, 10)
    const width = (cols - 1) * SPACING
    sorted.forEach((node, i) => {
      positions.push({
        nodeId: node.id,
        x: (i % cols) * SPACING - width / 2,
        y: bottomY + Math.floor(i / cols) * SPACING
      })
    })
  }
  return positions
}

/** Concentric rings around the primary subject(s), BFS depth = ring. */
export const layoutRadial = (nodes: LayoutNode[], edges: LayoutEdge[]): NodePosition[] => {
  const adjacency = buildAdjacency(nodes, edges)
  const roots = primarySubjectIds(nodes)
  const depth = bfsDepths(adjacency, roots.length > 0 ? roots : nodes.slice(0, 1).map((n) => n.id))
  const rings = new Map<number, LayoutNode[]>()
  nodes.forEach((node) => {
    const d = depth.get(node.id) ?? 0
    const ring = rings.get(d) ?? []
    ring.push(node)
    rings.set(d, ring)
  })
  const positions: NodePosition[] = []
  rings.forEach((ring, d) => {
    const sorted = ring.sort(byTypeThenLabel)
    if (d === 0) {
      sorted.forEach((node, i) => {
        positions.push({ nodeId: node.id, x: i * SPACING - ((sorted.length - 1) * SPACING) / 2, y: 0 })
      })
      return
    }
    const radius = d * SPACING * 1.8
    sorted.forEach((node, i) => {
      const angle = (i / sorted.length) * Math.PI * 2 - Math.PI / 2
      positions.push({ nodeId: node.id, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius })
    })
  })
  return positions
}

const extractYear = (node: LayoutNode): number | null => {
  const props = node.nodeProperties ?? {}
  const candidates: unknown[] = [
    props.birth_date,
    props.date_of_birth,
    props.birth_year,
    props.year,
    props.collected_at,
    props.addresses,
    props.address,
    props.notes
  ]
  for (const candidate of candidates) {
    const text = Array.isArray(candidate) ? candidate.join(' ') : String(candidate ?? '')
    const match = text.match(/\b(19|20)\d{2}\b/)
    if (match) return parseInt(match[0], 10)
  }
  return null
}

/**
 * Timeline: x by earliest year found in node properties, y by node-type row.
 * Nodes without a year sit at the right end of their type row.
 */
export const layoutTimeline = (nodes: LayoutNode[]): NodePosition[] => {
  const types = [...new Set(nodes.map((n) => n.nodeType))].sort(byTypeOrder)
  const years = nodes.map(extractYear).filter((y): y is number => y !== null)
  const minYear = years.length > 0 ? Math.min(...years) : 2000
  const maxYear = years.length > 0 ? Math.max(...years) : minYear
  const yearSpan = Math.max(1, maxYear - minYear)
  const pxPerYear = Math.max(30, 1600 / yearSpan)
  const undatedCount = new Map<string, number>()
  return [...nodes].sort(byTypeThenLabel).map((node) => {
    const row = types.indexOf(node.nodeType)
    const year = extractYear(node)
    let x: number
    if (year !== null) {
      x = (year - minYear) * pxPerYear
    } else {
      const offset = undatedCount.get(node.nodeType) ?? 0
      undatedCount.set(node.nodeType, offset + 1)
      x = (yearSpan + 2) * pxPerYear + offset * SPACING
    }
    return { nodeId: node.id, x, y: row * SPACING * 1.4 }
  })
}

/** Plain sorted grid. */
export const layoutGrid = (nodes: LayoutNode[]): NodePosition[] =>
  gridBlock([...nodes].sort(byTypeThenLabel), 0, 0)

export const computeLayout = (
  kind: LayoutKind,
  nodes: LayoutNode[],
  edges: LayoutEdge[]
): NodePosition[] => {
  switch (kind) {
    case 'clusters':
      return layoutClusters(nodes)
    case 'family_tree':
      return layoutFamilyTree(nodes, edges)
    case 'radial':
      return layoutRadial(nodes, edges)
    case 'timeline':
      return layoutTimeline(nodes)
    case 'grid':
      return layoutGrid(nodes)
  }
}
