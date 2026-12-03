import type { GraphEdge, GraphNode } from '@/types'
import { isVirtualCollectionNode } from './collection-graph-projection'

/**
 * Cluster graph projection (UI redesign Wave 2 — graph declutter).
 *
 * Pure functions that fold the visible graph into a decluttered display
 * graph, applied after the collection projection:
 *
 * 1. **Subtree collapse** — a node's lineage descendants (from the
 *    backend lineage computation) are hidden and their edges rewired
 *    to the subtree root, which stays visible with a `+N` badge count.
 * 2. **Type clusters** — all visible nodes of a collapsed type fold
 *    into one hexagonal supernode at their centroid, with a count
 *    badge; edges rewire to the supernode and deduplicate.
 *
 * Member positions are never mutated: expanding restores the exact
 * prior layout. Nothing here talks to the API, so it is unit-testable.
 */

export const CLUSTER_NODE_ID_PREFIX = 'cluster:'

export const clusterNodeId = (type: string): string => `${CLUSTER_NODE_ID_PREFIX}type:${type}`

export const isClusterNode = (node: GraphNode): boolean =>
  node.id.startsWith(CLUSTER_NODE_ID_PREFIX) ||
  node.nodeProperties?.__clusterVirtual === true

export const clusterNodeType = (node: GraphNode): string | null => {
  const fromProps = node.nodeProperties?.clusterType
  if (typeof fromProps === 'string') return fromProps
  if (node.id.startsWith(`${CLUSTER_NODE_ID_PREFIX}type:`)) {
    return node.id.slice(`${CLUSTER_NODE_ID_PREFIX}type:`.length)
  }
  return null
}

export const clusterMemberIds = (node: GraphNode): string[] => {
  const ids = node.nodeProperties?.memberIds
  return Array.isArray(ids) ? ids.filter((v): v is string => typeof v === 'string') : []
}

export const subtreeCollapsedCount = (node: GraphNode): number => {
  const count = node.nodeProperties?.__subtreeCollapsedCount
  return typeof count === 'number' ? count : 0
}

/** All lineage descendants of a node (transitive, cycle-safe). */
export const descendantsOf = (
  rootId: string,
  lineageChildren: Record<string, string[]>
): Set<string> => {
  const result = new Set<string>()
  const queue = [...(lineageChildren[rootId] ?? [])]
  while (queue.length > 0) {
    const current = queue.shift()!
    if (current === rootId || result.has(current)) continue
    result.add(current)
    queue.push(...(lineageChildren[current] ?? []))
  }
  return result
}

export interface ClusterProjectionParams {
  nodes: GraphNode[]
  edges: GraphEdge[]
  /** Node types to fold into supernodes (types with <2 visible members are skipped). */
  collapsedTypes: ReadonlySet<string> | string[]
  /** Node ids whose lineage descendants are hidden. */
  collapsedSubtrees: string[]
  /** Lineage children by graph node id. */
  lineageChildren: Record<string, string[]>
}

export interface ClusterProjectionResult {
  nodes: GraphNode[]
  edges: GraphEdge[]
  /** Every node id hidden by clustering. */
  hiddenNodeIds: Set<string>
  /** Hidden node id -> visible representative (supernode id or subtree root id). */
  representativeOf: Record<string, string>
  /** Subtree root id -> number of descendants hidden under it. */
  subtreeCounts: Record<string, number>
}

type ProjectedEdge = GraphEdge & { mergedEdgeIds?: string[] }

export const projectClusters = ({
  nodes,
  edges,
  collapsedTypes,
  collapsedSubtrees,
  lineageChildren
}: ClusterProjectionParams): ClusterProjectionResult => {
  const collapsedTypeSet =
    collapsedTypes instanceof Set ? collapsedTypes : new Set(collapsedTypes)
  const visibleIds = new Set(nodes.map((n) => n.id))
  const representativeOf: Record<string, string> = {}
  const subtreeCounts: Record<string, number> = {}

  if (collapsedTypeSet.size === 0 && collapsedSubtrees.length === 0) {
    return { nodes, edges, hiddenNodeIds: new Set(), representativeOf, subtreeCounts }
  }

  // --- 1. Subtree collapse. Outermost roots win: process roots with
  // the largest descendant sets first; a root already hidden under
  // another root is skipped. ---
  const rootDescendants = collapsedSubtrees
    .filter((rootId) => visibleIds.has(rootId))
    .map((rootId) => ({ rootId, descendants: descendantsOf(rootId, lineageChildren) }))
    .sort((a, b) => b.descendants.size - a.descendants.size)

  const hiddenBySubtree = new Map<string, string>()
  const activeRoots = new Set<string>()
  rootDescendants.forEach(({ rootId, descendants }) => {
    if (hiddenBySubtree.has(rootId)) return
    let hidden = 0
    descendants.forEach((descendantId) => {
      if (!visibleIds.has(descendantId) || hiddenBySubtree.has(descendantId)) return
      hiddenBySubtree.set(descendantId, rootId)
      representativeOf[descendantId] = rootId
      hidden += 1
    })
    if (hidden > 0) {
      activeRoots.add(rootId)
      subtreeCounts[rootId] = hidden
    }
  })

  // --- 2. Type clusters over the nodes still visible. Collection
  // virtual nodes are excluded (they are already supernodes). ---
  const membersByType = new Map<string, GraphNode[]>()
  nodes.forEach((node) => {
    if (hiddenBySubtree.has(node.id)) return
    if (isVirtualCollectionNode(node)) return
    if (!collapsedTypeSet.has(node.nodeType)) return
    const list = membersByType.get(node.nodeType) ?? []
    list.push(node)
    membersByType.set(node.nodeType, list)
  })

  const hiddenByType = new Map<string, string>()
  const clusterNodes: GraphNode[] = []
  membersByType.forEach((members, type) => {
    if (members.length < 2) return
    const id = clusterNodeId(type)
    let x = 0
    let y = 0
    members.forEach((m) => {
      hiddenByType.set(m.id, id)
      representativeOf[m.id] = id
      x += m.x ?? 0
      y += m.y ?? 0
    })
    const count = members.length
    clusterNodes.push({
      id,
      nodeType: type,
      nodeLabel: type,
      nodeProperties: {
        __clusterVirtual: true,
        clusterType: type,
        memberCount: count,
        memberIds: members.map((m) => m.id),
        memberUuids: members.map((m) => m.uuid).filter(Boolean)
      },
      nodeSize: 7 + Math.min(9, Math.sqrt(count) * 1.6),
      nodeColor: members.find((m) => m.nodeColor)?.nodeColor,
      nodeIcon: null,
      nodeImage: null,
      nodeFlag: null,
      nodeShape: 'hexagon',
      nodeMetadata: {},
      x: x / count,
      y: y / count
    } as GraphNode)
  })

  // A subtree root folded into a type cluster: its hidden descendants
  // now report to the supernode.
  hiddenBySubtree.forEach((rootId, descendantId) => {
    const clusterId = hiddenByType.get(rootId)
    if (clusterId) representativeOf[descendantId] = clusterId
  })

  const hiddenNodeIds = new Set<string>([
    ...hiddenBySubtree.keys(),
    ...hiddenByType.keys()
  ])

  if (hiddenNodeIds.size === 0) {
    return { nodes, edges, hiddenNodeIds, representativeOf: {}, subtreeCounts: {} }
  }

  // --- 3. Projected nodes: survivors (roots annotated with their
  // hidden-descendant count) + cluster supernodes. ---
  const projectedNodes: GraphNode[] = [
    ...nodes
      .filter((n) => !hiddenNodeIds.has(n.id))
      .map((n) =>
        activeRoots.has(n.id)
          ? {
              ...n,
              nodeProperties: {
                ...(n.nodeProperties ?? {}),
                __subtreeCollapsedCount: subtreeCounts[n.id]
              }
            }
          : n
      ),
    ...clusterNodes
  ]

  // --- 4. Rewire edges through representatives; drop internal edges;
  // dedupe folded parallels (same shape as the collection projection). ---
  const resolve = (id: string): string => {
    let current = id
    const seen = new Set<string>()
    while (representativeOf[current] && !seen.has(current)) {
      seen.add(current)
      current = representativeOf[current]
    }
    return current
  }

  const byDedupeKey = new Map<string, ProjectedEdge>()
  const projectedEdges: ProjectedEdge[] = []
  edges.forEach((edge) => {
    const source = resolve(edge.source)
    const target = resolve(edge.target)
    if (source === target) return
    const dedupeKey = `${source}→${target}::${edge.label ?? ''}`
    const existing = byDedupeKey.get(dedupeKey)
    if (existing) {
      existing.mergedEdgeIds = [...(existing.mergedEdgeIds ?? []), edge.id]
      return
    }
    const projected: ProjectedEdge = { ...edge, source, target }
    byDedupeKey.set(dedupeKey, projected)
    projectedEdges.push(projected)
  })

  return { nodes: projectedNodes, edges: projectedEdges, hiddenNodeIds, representativeOf, subtreeCounts }
}
