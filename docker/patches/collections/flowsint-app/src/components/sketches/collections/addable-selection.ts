import type { GraphEdge, GraphNode } from '@/types'

/**
 * What the Collections sidebar can offer as "Add selected" for one
 * collection (bug fix 2026-11-26).
 *
 * Single-clicking a node/edge in the graph sets the inspector's
 * currentNodeId/currentEdgeId and CLEARS the graph-store multi-selection
 * (graph-main.tsx handleNodeClick / use-graph-events handleEdgeClick), so
 * reading selectedNodes/selectedEdges alone never shows the button for
 * the most common flow — click one person, add them to a collection.
 * The addable set is therefore the union of the multi-selection AND the
 * inspector-selected node/edge, deduplicated, restricted to items with a
 * durable uuid, and excluding items already in the collection.
 */
export const computeAddableItems = (
  selectedNodes: GraphNode[],
  selectedEdges: GraphEdge[],
  currentNode: GraphNode | null,
  currentEdge: GraphEdge | null,
  memberIds: Set<string>
): { addableNodes: GraphNode[]; addableEdges: GraphEdge[] } => {
  const nodeById = new Map<string, GraphNode>()
  selectedNodes.forEach((n) => nodeById.set(n.id, n))
  if (currentNode) nodeById.set(currentNode.id, currentNode)
  const addableNodes = Array.from(nodeById.values()).filter(
    (n) => n.uuid && !memberIds.has(`node:${n.uuid}`)
  )

  const edgeById = new Map<string, GraphEdge>()
  selectedEdges.forEach((e) => edgeById.set(e.id, e))
  if (currentEdge) edgeById.set(currentEdge.id, currentEdge)
  const addableEdges = Array.from(edgeById.values()).filter(
    (e) => e.uuid && !memberIds.has(`relationship:${e.uuid}`)
  )

  return { addableNodes, addableEdges }
}
