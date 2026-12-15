import { fetchWithAuth } from './api'
import type { GraphNode, Path } from '@/types'

/**
 * Backend pathfinding (review P3.9): K-shortest simple paths and
 * shared neighbors over one sketch graph, undirected traversal.
 *   GET /api/sketches/{id}/pathfinding/paths?from_uuid=&to_uuid=&k=&max_hops=
 *   GET /api/sketches/{id}/pathfinding/shared-neighbors?a=&b=
 * Node identity on the wire is the durable uuid; the graph viewer
 * highlights by element id, so results are mapped back through the
 * loaded nodes.
 */

export interface BackendPath {
  node_uuids: string[]
  node_labels: (string | null)[]
  hops: { from: string; to: string; label: string }[]
}

export interface PathsResponse {
  sketch_id: string
  from_uuid: string
  to_uuid: string
  paths: BackendPath[]
}

export interface SharedNeighbor {
  node_id: string
  label: string | null
  labels_from_a: string[]
  labels_from_b: string[]
}

export interface SharedNeighborsResponse {
  sketch_id: string
  a: string
  b: string
  shared: SharedNeighbor[]
}

export const pathfindingService = {
  findPaths: async (
    sketchId: string,
    fromUuid: string,
    toUuid: string,
    k = 3,
    maxHops = 6
  ): Promise<PathsResponse> => {
    const params = new URLSearchParams({
      from_uuid: fromUuid,
      to_uuid: toUuid,
      k: String(k),
      max_hops: String(maxHops)
    })
    return fetchWithAuth(`/api/sketches/${sketchId}/pathfinding/paths?${params}`, {
      method: 'GET'
    })
  },
  sharedNeighbors: async (
    sketchId: string,
    aUuid: string,
    bUuid: string
  ): Promise<SharedNeighborsResponse> => {
    const params = new URLSearchParams({ a: aUuid, b: bUuid })
    return fetchWithAuth(
      `/api/sketches/${sketchId}/pathfinding/shared-neighbors?${params}`,
      { method: 'GET' }
    )
  }
}

/** uuid -> graph node lookup for mapping backend results to viewer ids. */
export const nodesByUuid = (nodes: GraphNode[]): Map<string, GraphNode> =>
  new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid!, n]))

/**
 * Map one backend path to the viewer's Path shape (element ids).
 * Nodes missing from the loaded graph (filtered out) keep their uuid
 * as id and the backend label, so the panel still reads correctly.
 */
export const mapBackendPath = (
  backendPath: BackendPath,
  byUuid: Map<string, GraphNode>
): Path => {
  const ids = backendPath.node_uuids.map((uuid) => byUuid.get(uuid)?.id ?? uuid)
  return {
    ids,
    nodes: backendPath.node_uuids.map((uuid, i) => {
      const node = byUuid.get(uuid)
      return {
        id: ids[i],
        label: node?.nodeLabel ?? backendPath.node_labels[i] ?? uuid.slice(0, 8),
        node_type: node?.nodeType ?? 'unknown'
      }
    }),
    edges: backendPath.hops.map((hop, i) => ({
      id: `path-hop-${i}-${hop.from}-${hop.to}`,
      source: ids[i],
      target: ids[i + 1],
      label: hop.label
    }))
  }
}

/** Shared neighbor with viewer id resolved (uuid fallback as above). */
export interface ResolvedSharedNeighbor extends SharedNeighbor {
  graphNodeId: string
  nodeType: string
}

export const resolveSharedNeighbors = (
  shared: SharedNeighbor[],
  byUuid: Map<string, GraphNode>
): ResolvedSharedNeighbor[] =>
  shared.map((entry) => {
    const node = byUuid.get(entry.node_id)
    return {
      ...entry,
      label: node?.nodeLabel ?? entry.label,
      graphNodeId: node?.id ?? entry.node_id,
      nodeType: node?.nodeType ?? 'unknown'
    }
  })
