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
  /** Synthetic membership edge: shared-collection bridge node -> virtual node. */
  bridge?: boolean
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

/** Collection id plus every descendant collection id (recursive, cycle-safe). */
export const collectionSubtreeIds = (
  collections: Collection[],
  rootId: string
): Set<string> => {
  const childrenByParent = new Map<string, string[]>()
  collections.forEach((c) => {
    if (c.parent_collection_id) {
      const list = childrenByParent.get(c.parent_collection_id) ?? []
      list.push(c.id)
      childrenByParent.set(c.parent_collection_id, list)
    }
  })
  const result = new Set<string>()
  const stack = [rootId]
  while (stack.length > 0) {
    const id = stack.pop()!
    if (result.has(id)) continue
    result.add(id)
    ;(childrenByParent.get(id) ?? []).forEach((child) => stack.push(child))
  }
  return result
}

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
  // Recursive: filtering a parent collection includes members (and
  // member edges) of every descendant collection.
  let visibleNodes = nodes
  let visibleEdges = edges
  if (filterCollectionId && collectionById.has(filterCollectionId)) {
    const subtreeIds = collectionSubtreeIds(collections, filterCollectionId)
    const memberNodes = new Set<string>()
    const memberEdges = new Set<string>()
    subtreeIds.forEach((id) => {
      memberNodeUuids(membersByCollection, id).forEach((u) => memberNodes.add(u))
      memberEdgeUuids(membersByCollection, id).forEach((u) => memberEdges.add(u))
    })
    const edgeByUuid = new Map(edges.map((e) => [e.uuid, e]))
    const nodeById = new Map(nodes.map((n) => [n.id, n]))
    const visibleUuids = new Set<string>(memberNodes)
    memberEdges.forEach((uuid) => {
      const edge = edgeByUuid.get(uuid)
      if (edge) {
        // Endpoints of member edges are shown so the edge renders with context.
        const source = nodeById.get(edge.source)
        const target = nodeById.get(edge.target)
        if (source?.uuid) visibleUuids.add(source.uuid)
        if (target?.uuid) visibleUuids.add(target.uuid)
      }
    })
    visibleNodes = nodes.filter((n) => n.uuid && visibleUuids.has(n.uuid))
    const visibleIds = new Set(visibleNodes.map((n) => n.id))
    visibleEdges = edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target))
  }

  // --- 2. Collapse: shared members stay visible as bridges. ---
  // A collapsed collection folds its whole subtree (recursive
  // members); a collapsed descendant of a collapsed ancestor is
  // subsumed by the ancestor (no duplicate virtual node). A node in
  // two or more surviving collapsed collections is NOT swallowed by
  // the first: it stays visible as a bridge node annotated with all
  // of them, linked to each virtual node by a synthetic membership
  // edge, and counted in each virtual node's member list.
  const collapsedRaw = collections
    .filter((c) => collapsedIds[c.id] && c.id !== filterCollectionId)
    .sort((a, b) => a.name.localeCompare(b.name))
  const collapsedSubtrees = new Map(
    collapsedRaw.map((c) => [c.id, collectionSubtreeIds(collections, c.id)])
  )
  const collapsedCollections = collapsedRaw.filter(
    (c) =>
      !collapsedRaw.some(
        (other) => other.id !== c.id && collapsedSubtrees.get(other.id)!.has(c.id)
      )
  )
  /** uuid -> every surviving collapsed collection containing it. */
  const collapsedMemberships = new Map<string, Collection[]>()
  const collapsedEdgeUuids = new Set<string>()
  collapsedCollections.forEach((collection) => {
    collapsedSubtrees.get(collection.id)!.forEach((subId) => {
      memberNodeUuids(membersByCollection, subId).forEach((uuid) => {
        const list = collapsedMemberships.get(uuid) ?? []
        if (!list.some((c) => c.id === collection.id)) list.push(collection)
        collapsedMemberships.set(uuid, list)
      })
      memberEdgeUuids(membersByCollection, subId).forEach((uuid) =>
        collapsedEdgeUuids.add(uuid)
      )
    })
  })
  const collapsedNodeToCollection = new Map<string, Collection>()
  const bridgeMemberships = new Map<string, Collection[]>()
  collapsedMemberships.forEach((list, uuid) => {
    if (list.length === 1) collapsedNodeToCollection.set(uuid, list[0])
    else bridgeMemberships.set(uuid, list)
  })

  if (
    collapsedNodeToCollection.size === 0 &&
    bridgeMemberships.size === 0 &&
    collapsedEdgeUuids.size === 0
  ) {
    return { nodes: visibleNodes, edges: visibleEdges }
  }

  // --- 3. Virtual nodes (centroid of their visible members). ---
  // Bridge members count toward every collection they belong to.
  const membersByCollapsed = new Map<string, GraphNode[]>()
  const addMember = (collectionId: string, node: GraphNode) => {
    const list = membersByCollapsed.get(collectionId) ?? []
    if (!list.some((n) => n.id === node.id)) list.push(node)
    membersByCollapsed.set(collectionId, list)
  }
  visibleNodes.forEach((node) => {
    if (!node.uuid) return
    const folded = collapsedNodeToCollection.get(node.uuid)
    if (folded) addMember(folded.id, node)
    bridgeMemberships.get(node.uuid)?.forEach((c) => addMember(c.id, node))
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
      // Only folded members rewire to the virtual node; bridges keep
      // their own identity and real edges.
      if (m.uuid && collapsedNodeToCollection.get(m.uuid)?.id === collectionId) {
        nodeIdToVirtualId.set(m.id, virtualNodeId(collectionId))
      }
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
        memberUuids: members.map((m) => m.uuid).filter(Boolean),
        bridgeMemberUuids: members
          .filter((m) => m.uuid && bridgeMemberships.has(m.uuid))
          .map((m) => m.uuid)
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
    ...visibleNodes
      .filter((n) => !(n.uuid && collapsedNodeToCollection.has(n.uuid)))
      .map((n) => {
        const bridge = n.uuid ? bridgeMemberships.get(n.uuid) : undefined
        if (!bridge) return n
        return {
          ...n,
          nodeProperties: {
            ...n.nodeProperties,
            __collectionBridge: {
              collectionIds: bridge.map((c) => c.id),
              collectionNames: bridge.map((c) => c.name)
            }
          }
        }
      }),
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

  // Synthetic membership edges: bridge node -> each virtual node it
  // belongs to, so shared membership is visible, not just badged.
  const virtualIds = new Set(virtualNodes.map((n) => n.id))
  projectedNodes.forEach((node) => {
    if (!node.uuid) return
    bridgeMemberships.get(node.uuid)?.forEach((collection) => {
      const target = virtualNodeId(collection.id)
      if (!virtualIds.has(target)) return
      projectedEdges.push({
        id: `bridge:${node.uuid}:${collection.id}`,
        source: node.id,
        target,
        label: 'MEMBER_OF',
        bridge: true
      })
    })
  })

  return { nodes: projectedNodes, edges: projectedEdges }
}
