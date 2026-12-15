import { GraphNode, GraphEdge } from '@/types'

export interface GraphViewerProps {
  nodes: GraphNode[]
  edges: GraphEdge[]
  onNodeClick?: (node: GraphNode, event: MouseEvent) => void
  onNodeRightClick?: (node: GraphNode, event: MouseEvent) => void
  onEdgeRightClick?: (edge: GraphEdge, event: MouseEvent) => void
  onBackgroundClick?: (event?: MouseEvent) => void
  onBackgroundRightClick?: (event: MouseEvent) => void
  showLabels?: boolean
  showIcons?: boolean
  backgroundColor?: string
  className?: string
  style?: React.CSSProperties
  onGraphRef?: (ref: any) => void
  instanceId?: string
  allowLasso?: boolean
  sketchId?: string
  allowForces?: boolean
  autoZoomOnNode?: boolean
  showMinimalControls?: boolean
  showMinimap?: boolean
  enableNodeDrag?: boolean
  linkCreation?: {
    shiftHeld: boolean
    sourceNode: GraphNode | null
    onStartLinking: (node: GraphNode) => void
    onCompleteLinking: (node: GraphNode, screenX: number, screenY: number) => void
    onCancel: () => void
  }
}

export interface CollectionHoverMember {
  label: string
  type: string
}

export interface TooltipData {
  label: string
  connections: string
  type: string
  /** Set for collapsed collection (virtual) nodes: Maltego-style member list. */
  collectionMembers?: CollectionHoverMember[]
  /** Total node members in the collection. */
  collectionMemberCount?: number
  /** Node members grouped by type. */
  collectionMemberTypes?: Record<string, number>
  /** Relationship members are counted, not listed. */
  collectionRelationshipCount?: number
  /** Accent color of the collection. */
  collectionColor?: string
  /** Hovered graph node (plain card): enables role promotion buttons. */
  node?: GraphNode
  /** Investigation role label, e.g. "Primary subject". */
  roleLabel?: string
  /** Collapsed collections this bridge node is shared between. */
  bridgeCollectionNames?: string[]
}

export interface TooltipState {
  x: number
  y: number
  data: TooltipData | null
  visible: boolean
}

export interface TransformedNode extends GraphNode {
  nodeLabel: string
  nodeColor: string
  nodeSize: number
  nodeType: string
  val: number
  neighbors: any[]
  links: any[]
  fx?: number
  fy?: number
}

export interface TransformedEdge extends GraphEdge {
  edgeLabel?: string
  curvature: number
  groupIndex: number
  groupSize: number
}

export interface GraphData {
  nodes: TransformedNode[]
  links: TransformedEdge[]
}
