import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useDeclutterStore, type FocusDepth } from '@/stores/graph-declutter-store'
import {
  useCoordinationStore,
  type InspectorTab
} from '@/stores/coordination-store'
import { openPanel } from '@/components/sketches/workspace/workspace-actions'
import type { GraphNode } from '@/types'

/**
 * Coordinated entity focusing (Wave 3 F3): timeline events,
 * dossier claims, mentions, and briefing highlights all land on
 * the graph through here — selection, declutter focus, camera,
 * and the provenance inspector tab move together.
 */

export interface FocusEntitiesOptions {
  sketchId: string | undefined
  /** Frontend node ids (element ids) or durable uuids. */
  nodeIds: string[]
  /** Frontend edge ids or durable uuids to select as evidence. */
  edgeIds?: string[]
  /** Node that becomes current (defaults to the first resolved). */
  focusNodeId?: string | null
  /** Inspector tab to surface (default: evidence). */
  inspectorTab?: InspectorTab
  /** Declutter focus depth around the focus node (default 1). */
  depth?: FocusDepth
  /** Open graph + details panels (default true). */
  openPanels?: boolean
}

const resolveNode = (idOrUuid: string): GraphNode | undefined => {
  const { nodes, nodesMapping } = useGraphStore.getState()
  return (
    nodesMapping.get(idOrUuid) ??
    nodes.find((n) => n.uuid === idOrUuid || n.id === idOrUuid)
  )
}

/** Resolve ids/uuids to graph nodes, order preserved, deduped. */
export const resolveGraphNodes = (ids: string[]): GraphNode[] => {
  const seen = new Set<string>()
  const out: GraphNode[] = []
  ids.forEach((id) => {
    const node = resolveNode(id)
    if (node && !seen.has(node.id)) {
      seen.add(node.id)
      out.push(node)
    }
  })
  return out
}

/**
 * Focus a set of entities on the graph: select them, make the
 * focus node current, engage declutter focus, center the camera,
 * select evidence edges, and open the inspector tab.
 *
 * Returns the resolved nodes (empty when nothing matched).
 */
export const focusEntities = (options: FocusEntitiesOptions): GraphNode[] => {
  const {
    sketchId,
    nodeIds,
    edgeIds = [],
    focusNodeId,
    inspectorTab = 'evidence',
    depth = 1,
    openPanels = true
  } = options
  const nodes = resolveGraphNodes(nodeIds)
  if (nodes.length === 0) return []

  const graph = useGraphStore.getState()
  const focusNode =
    (focusNodeId ? resolveNode(focusNodeId) : undefined) ?? nodes[0]

  graph.setSelectedNodes(nodes)
  graph.setCurrentNodeId(focusNode.id)
  graph.setHighlightedNodes(nodes.map((n) => n.id))

  if (edgeIds.length > 0) {
    const wanted = new Set(edgeIds)
    const edges = graph.edges.filter(
      (e) => wanted.has(e.id) || (e.uuid ? wanted.has(e.uuid) : false)
    )
    if (edges.length > 0) {
      graph.setSelectedEdges(edges)
      graph.setCurrentEdgeId(edges[0].id)
    } else {
      graph.setCurrentEdgeId(null)
    }
  } else {
    graph.setCurrentEdgeId(null)
  }

  if (sketchId) {
    useDeclutterStore.getState().setFocus(sketchId, {
      nodeId: focusNode.id,
      depth
    })
  }

  useCoordinationStore.getState().setInspectorTab(inspectorTab)

  if (openPanels) {
    openPanel('graph')
    openPanel('details')
  }

  if (typeof focusNode.x === 'number' && typeof focusNode.y === 'number') {
    window.setTimeout(() => {
      useGraphControls.getState().centerOnNode(focusNode.x!, focusNode.y!)
    }, 150)
  }

  return nodes
}

/** Evidence-ish edge labels/types for claim highlighting. */
const EVIDENCE_NODE_TYPES = new Set(['document', 'courtcase', 'license', 'image'])

/**
 * Edge ids that evidence a claim about ``nodeIds``: edges between
 * claimed entities plus edges from a claimed entity to an
 * evidence-bearing node (case, license, document, image).
 */
export const evidenceEdgeIdsFor = (nodeIds: string[]): string[] => {
  const claimed = new Set(resolveGraphNodes(nodeIds).map((n) => n.id))
  if (claimed.size === 0) return []
  const { edges, nodesMapping } = useGraphStore.getState()
  const out: string[] = []
  edges.forEach((edge) => {
    const sourceClaimed = claimed.has(edge.source)
    const targetClaimed = claimed.has(edge.target)
    if (sourceClaimed && targetClaimed) {
      out.push(edge.id)
      return
    }
    if (sourceClaimed || targetClaimed) {
      const other = nodesMapping.get(sourceClaimed ? edge.target : edge.source)
      if (other && EVIDENCE_NODE_TYPES.has((other.nodeType ?? '').toLowerCase())) {
        out.push(edge.id)
      }
    }
  })
  return out
}
