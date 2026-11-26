import type { GraphEdge, GraphNode } from '@/types'
import type { Collection, CollectionMember } from '@/api/collection-service'

/**
 * Collection graph projection (Advanced Collections, Phase 3).
 *
 * Pure functions that turn the full graph into the projected graph the
 * viewer renders: collapsed collections become one virtual node each,
 * edges are rewired to the virtual node (deduplicated), and an active
 * collection filter restricts the visible set. Nothing here mutates its
 * inputs and nothing here talks to the API, so it is unit-testable.
 */

export const VIRTUAL_NODE_ID_PREFIX = 'collection:'

export const virtualNodeId = (collectionId: string): string =>
  `${VIRTUAL_NODE_ID_PREFIX}${collectionId}`

export const isVirtualCollectionNode = (node: GraphNode): boolean =>
  node.id.startsWith(VIRTUAL_NODE_ID_PREFIX) ||
  node.nodeProperties?.__collectionVirtual === true

export const virtualNodeCollectionId = (node: GraphNode): string | null => {
  if (typeof node.nodeProperties?.collectionId === 'string') {
    return node.nodeProperties.collectionId
  }
  if (node.id.startsWith(VIRTUAL_NODE_ID_PREFIX)) {
    return node.id.slice(VIRTUAL_NODE_ID_PREFIX.length)
  }
  return null
}

export type ProjectedGraphEdge = GraphEdge & {
  /** Ids of the duplicate edges folded into this one by deduplication. */
  mergedEdgeIds?: string[]
}

export type ProjectedGraphNode = GraphNode

export interface CollectionTreeNode {
  collection: Collection
  children: CollectionTreeNode[]
}

/** Build a nested tree from the flat collection list (orphans become roots). */
export const buildCollectionTree = (collections: Collection[]): CollectionTreeNode[] => {
  const byId = new Map<string, CollectionTreeNode>()
  collections.forEach((collection) => {
    byId.set(collection.id, { collection, children: [] })
  })
  const roots: CollectionTreeNode[] = []
  collections.forEach((collection) => {
    const node = byId.get(collection.id)!
    if (collection.parent_collection_id && byId.has(collection.parent_collection_id)) {
      byId.get(collection.parent_collection_id)!.children.push(node)
    } else {
      roots.push(node)
    }
  })
  const sortTree = (nodes: CollectionTreeNode[]) => {
    nodes.sort((a, b) => a.collection.name.localeCompare(b.collection.name))
    nodes.forEach((n) => sortTree(n.children))
  }
  sortTree(roots)
  return roots
}

export interface ResolvedCollectionMember {
  uuid: string
  label: string
  type: string
}

export interface ResolvedCollectionMembers {
  /** Node members, resolved to labels, sorted by label. */
  members: ResolvedCollectionMember[]
  /** Node members grouped by type (label counts). */
  memberTypes: Record<string, number>
  /** Relationship members are not listable as nodes — count only. */
  relationshipCount: number
}

/**
 * Resolve a collection's members to displayable rows (Maltego-style hover
 * card): every node member with its label + type, plus a count of
 * relationship members. Members whose node is not in the graph (deleted
 * since it was added) fall back to a short uuid so the row still renders.
 * Pure and unit-tested; the graph viewer reads the stores with getState()
 * and calls this at hover time so no extra subscriptions are needed.
 */
export const resolveCollectionMembers = (
  collectionId: string,
  membersByCollection: Record<string, CollectionMember[]>,
  nodes: GraphNode[]
): ResolvedCollectionMembers => {
  const nodeByUuid = new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid!, n]))
  const members: ResolvedCollectionMember[] = []
  const memberTypes: Record<string, number> = {}
  let relationshipCount = 0
  ;(membersByCollection[collectionId] ?? []).forEach((m) => {
    if (m.member_type === 'relationship') {
      relationshipCount += 1
      return
    }
    const node = nodeByUuid.get(m.member_id)
    const type = node?.nodeType ?? 'unknown'
    memberTypes[type] = (memberTypes[type] ?? 0) + 1
    members.push({
      uuid: m.member_id,
      label: node?.nodeLabel ?? m.member_id.slice(0, 8),
      type
    })
  })
  members.sort((a, b) => a.label.localeCompare(b.label))
  return { members, memberTypes, relationshipCount }
}

export interface ProjectGraphDataParams {
  nodes: GraphNode[]
  edges: GraphEdge[]
  collections: Collection[]
  membersByCollection: Record<string, CollectionMember[]>
  /** Collection ids currently collapsed. */
  collapsedIds: Record<string, boolean>
  /** When set, only this collection's members (plus the endpoints of its member edges) are shown. */
  filterCollectionId: string | null
}

export interface ProjectedGraph {
  nodes: ProjectedGraphNode[]
  edges: ProjectedGraphEdge[]
}

const memberNodeUuids = (
  membersByCollection: Record<string, CollectionMember[]>,
  collectionId: string
): Set<string> =>
  new Set(
    (membersByCollection[collectionId] ?? [])
      .filter((m) => m.member_type === 'node')
      .map((m) => m.member_id)
  )

const memberEdgeUuids = (
  membersByCollection: Record<string, CollectionMember[]>,
  collectionId: string
): Set<string> =>
  new Set(
    (membersByCollection[collectionId] ?? [])
      .filter((m) => m.member_type === 'relationship')
      .map((m) => m.member_id)
  )

export const projectGraphData = ({
  nodes,
  edges,
  collections,
  membersByCollection,
  collapsedIds,
  filterCollectionId
}: ProjectGraphDataParams): ProjectedGraph => {
  const collectionById = new Map(collections.map((c) => [c.id, c]))

  // --- 1. Collection filter: restrict the visible set. ---
  let visibleNodes = nodes
  let visibleEdges = edges
  if (filterCollectionId && collectionById.has(filterCollectionId)) {
    const memberNodes = memberNodeUuids(membersByCollection, filterCollectionId)
    const memberEdges = memberEdgeUuids(membersByCollection, filterCollectionId)
    const edgeByUuid = new Map(edges.map((e) => [e.uuid, e]))
    const visibleUuids = new Set<string>(memberNodes)
    memberEdges.forEach((uuid) => {
      const edge = edgeByUuid.get(uuid)
      if (edge) {
        // Endpoints of member edges are shown so the edge renders with context.
        const source = nodes.find((n) => n.id === edge.source)
        const target = nodes.find((n) => n.id === edge.target)
        if (source?.uuid) visibleUuids.add(source.uuid)
        if (target?.uuid) visibleUuids.add(target.uuid)
      }
    })
    visibleNodes = nodes.filter((n) => n.uuid && visibleUuids.has(n.uuid))
    const visibleIds = new Set(visibleNodes.map((n) => n.id))
    visibleEdges = edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target))
  }

  // --- 2. Collapse: uuid -> collapsed collection (first match wins, by name). ---
  const collapsedCollections = collections
    .filter((c) => collapsedIds[c.id] && c.id !== filterCollectionId)
    .sort((a, b) => a.name.localeCompare(b.name))
  const collapsedNodeToCollection = new Map<string, Collection>()
  const collapsedEdgeUuids = new Set<string>()
  collapsedCollections.forEach((collection) => {
    memberNodeUuids(membersByCollection, collection.id).forEach((uuid) => {
      if (!collapsedNodeToCollection.has(uuid)) {
        collapsedNodeToCollection.set(uuid, collection)
      }
    })
    memberEdgeUuids(membersByCollection, collection.id).forEach((uuid) =>
      collapsedEdgeUuids.add(uuid)
    )
  })

  if (collapsedNodeToCollection.size === 0 && collapsedEdgeUuids.size === 0) {
    return { nodes: visibleNodes, edges: visibleEdges }
  }

  // --- 3. Virtual nodes (centroid of their visible members). ---
  const membersByCollapsed = new Map<string, GraphNode[]>()
  visibleNodes.forEach((node) => {
    if (!node.uuid) return
    const collection = collapsedNodeToCollection.get(node.uuid)
    if (collection) {
      const list = membersByCollapsed.get(collection.id) ?? []
      list.push(node)
      membersByCollapsed.set(collection.id, list)
    }
  })

  const virtualNodes: ProjectedGraphNode[] = []
  const nodeIdToVirtualId = new Map<string, string>()
  membersByCollapsed.forEach((members, collectionId) => {
    const collection = collectionById.get(collectionId)!
    const memberTypes: Record<string, number> = {}
    let x = 0
    let y = 0
    members.forEach((m) => {
      memberTypes[m.nodeType] = (memberTypes[m.nodeType] ?? 0) + 1
      x += m.x ?? 0
      y += m.y ?? 0
      nodeIdToVirtualId.set(m.id, virtualNodeId(collectionId))
    })
    const count = members.length
    virtualNodes.push({
      id: virtualNodeId(collectionId),
      nodeType: 'collection',
      nodeLabel: collection.name,
      nodeProperties: {
        __collectionVirtual: true,
        collectionId: collection.id,
        memberCount: count,
        memberTypes,
        memberUuids: members.map((m) => m.uuid).filter(Boolean)
      },
      nodeSize: 8,
      nodeColor: collection.color || '#8b5cf6',
      nodeIcon: 'Folder',
      nodeImage: null,
      nodeFlag: null,
      nodeShape: 'square',
      nodeMetadata: {},
      x: x / count,
      y: y / count
    })
  })

  const projectedNodes: ProjectedGraphNode[] = [
    ...visibleNodes.filter((n) => !(n.uuid && collapsedNodeToCollection.has(n.uuid))),
    ...virtualNodes
  ]

  // --- 4. Rewire edges, drop internal + collapsed-member edges, dedupe. ---
  const byDedupeKey = new Map<string, ProjectedGraphEdge>()
  const projectedEdges: ProjectedGraphEdge[] = []
  visibleEdges.forEach((edge) => {
    if (edge.uuid && collapsedEdgeUuids.has(edge.uuid)) return
    const source = nodeIdToVirtualId.get(edge.source) ?? edge.source
    const target = nodeIdToVirtualId.get(edge.target) ?? edge.target
    if (source === target) return
    const dedupeKey = `${source}→${target}::${edge.label ?? ''}`
    const existing = byDedupeKey.get(dedupeKey)
    if (existing) {
      existing.mergedEdgeIds = [...(existing.mergedEdgeIds ?? []), edge.id]
      return
    }
    const projected: ProjectedGraphEdge = { ...edge, source, target }
    byDedupeKey.set(dedupeKey, projected)
    projectedEdges.push(projected)
  })

  return { nodes: projectedNodes, edges: projectedEdges }
}
