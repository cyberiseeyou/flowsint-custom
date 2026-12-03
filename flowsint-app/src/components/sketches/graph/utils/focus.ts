/**
 * Focus-mode set computation (UI redesign Wave 2 — graph declutter).
 *
 * Focus mode shows the N-hop ego network around a node at full
 * strength and dims (never hides) everything else. Within the ego
 * network, the shortest path(s) from the focus node to the primary
 * subject(s) are highlighted so the investigator always sees how the
 * focused entity connects back to the investigation's center.
 *
 * Pure functions over id/endpoint lists — unit-testable, no React.
 */

export interface FocusSets {
  /** Node ids inside the ego network (focus node included). */
  egoNodes: Set<string>
  /** Link keys (`${a}-${b}`, both directions) with both ends in the ego network. */
  egoLinks: Set<string>
  /** Node ids on a shortest path from the focus node to a primary subject. */
  pathNodes: Set<string>
  /** Link keys (both directions) on those paths. */
  pathLinks: Set<string>
  /** The node the ego network was actually computed from (after representative resolution). */
  rootId: string | null
}

export const linkKey = (a: string, b: string): string => `${a}-${b}`

const addLinkBothWays = (set: Set<string>, a: string, b: string) => {
  set.add(linkKey(a, b))
  set.add(linkKey(b, a))
}

interface FocusEdge {
  source: string | { id: string }
  target: string | { id: string }
}

const endId = (end: string | { id: string }): string =>
  typeof end === 'string' ? end : end.id

const buildAdjacency = (
  nodeIds: Set<string>,
  edges: FocusEdge[]
): Map<string, Set<string>> => {
  const adjacency = new Map<string, Set<string>>()
  nodeIds.forEach((id) => adjacency.set(id, new Set()))
  edges.forEach((edge) => {
    const a = endId(edge.source)
    const b = endId(edge.target)
    if (!adjacency.has(a) || !adjacency.has(b) || a === b) return
    adjacency.get(a)!.add(b)
    adjacency.get(b)!.add(a)
  })
  return adjacency
}

/**
 * Compute ego + primary-path sets for a focus root.
 *
 * `representativeOf` maps hidden (clustered) node ids to their visible
 * representative, so focusing a node folded inside a cluster focuses
 * the supernode instead of silently doing nothing.
 */
export const computeFocusSets = (
  nodes: { id: string }[],
  edges: FocusEdge[],
  focusId: string,
  depth: number,
  primaryIds: string[],
  representativeOf: Record<string, string> = {}
): FocusSets => {
  const nodeIds = new Set(nodes.map((n) => n.id))
  const empty: FocusSets = {
    egoNodes: new Set(),
    egoLinks: new Set(),
    pathNodes: new Set(),
    pathLinks: new Set(),
    rootId: null
  }

  let rootId = focusId
  const seen = new Set<string>()
  while (!nodeIds.has(rootId) && representativeOf[rootId] && !seen.has(rootId)) {
    seen.add(rootId)
    rootId = representativeOf[rootId]
  }
  if (!nodeIds.has(rootId)) return empty

  const adjacency = buildAdjacency(nodeIds, edges)

  // BFS from the root: distances + parents (for path reconstruction).
  const distance = new Map<string, number>([[rootId, 0]])
  const parent = new Map<string, string>()
  const queue: string[] = [rootId]
  while (queue.length > 0) {
    const current = queue.shift()!
    const d = distance.get(current)!
    adjacency.get(current)?.forEach((next) => {
      if (!distance.has(next)) {
        distance.set(next, d + 1)
        parent.set(next, current)
        queue.push(next)
      }
    })
  }

  const egoNodes = new Set<string>()
  distance.forEach((d, id) => {
    if (d <= depth) egoNodes.add(id)
  })

  const egoLinks = new Set<string>()
  edges.forEach((edge) => {
    const a = endId(edge.source)
    const b = endId(edge.target)
    if (egoNodes.has(a) && egoNodes.has(b)) addLinkBothWays(egoLinks, a, b)
  })

  // Shortest paths root -> each reachable primary subject. Primaries
  // hidden inside clusters resolve through representatives too.
  const pathNodes = new Set<string>()
  const pathLinks = new Set<string>()
  const resolvedPrimaries = new Set<string>()
  primaryIds.forEach((pid) => {
    let current = pid
    const guard = new Set<string>()
    while (!nodeIds.has(current) && representativeOf[current] && !guard.has(current)) {
      guard.add(current)
      current = representativeOf[current]
    }
    if (nodeIds.has(current)) resolvedPrimaries.add(current)
  })

  resolvedPrimaries.forEach((primaryId) => {
    if (!distance.has(primaryId)) return
    let current: string | undefined = primaryId
    const guard = new Set<string>()
    while (current && !guard.has(current)) {
      guard.add(current)
      pathNodes.add(current)
      const p = parent.get(current)
      if (p) addLinkBothWays(pathLinks, p, current)
      current = p
    }
  })

  return { egoNodes, egoLinks, pathNodes, pathLinks, rootId }
}
