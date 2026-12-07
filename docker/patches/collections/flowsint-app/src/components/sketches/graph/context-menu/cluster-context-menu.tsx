import { memo } from 'react'
import { Expand, Focus, ListChecks } from 'lucide-react'
import { Button } from '@/components/ui/button'
import BaseContextMenu from '@/components/xyflow/context-menu'
import { useGraphStore } from '@/stores/graph-store'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
import { clusterMemberIds, clusterNodeType } from '../utils/cluster-projection'
import type { GraphNode } from '@/types'

interface ClusterContextMenuProps {
  node: GraphNode
  sketchId: string
  top?: number
  left?: number
  right?: number
  bottom?: number
  wrapperWidth: number
  wrapperHeight: number
  setMenu: (menu: any | null) => void
  [key: string]: any
}

/**
 * Context menu for cluster supernodes (Wave 2 declutter): expand the
 * cluster, select its members, or focus the ego network on it.
 */
const ClusterContextMenu = memo(function ClusterContextMenu({
  node,
  sketchId,
  top,
  left,
  right,
  bottom,
  wrapperWidth,
  wrapperHeight,
  setMenu,
  ...props
}: ClusterContextMenuProps) {
  const type = clusterNodeType(node) ?? node.nodeType
  const memberIds = clusterMemberIds(node)

  const expand = () => {
    if (type) useDeclutterStore.getState().toggleTypeCluster(sketchId, type)
    useDeclutterStore.getState().setSelectedClusterId(null)
    setMenu(null)
  }

  const selectMembers = () => {
    const graphState = useGraphStore.getState()
    const byId = new Map(graphState.nodes.map((n) => [n.id, n]))
    const members = memberIds.map((id) => byId.get(id)).filter(Boolean) as GraphNode[]
    graphState.setSelectedNodes(members)
    if (members[0]) graphState.setCurrentNodeId(members[0].id)
    setMenu(null)
  }

  const focusCluster = () => {
    useDeclutterStore.getState().setFocus(sketchId, { nodeId: node.id, depth: 2 })
    setMenu(null)
  }

  return (
    <BaseContextMenu
      top={top}
      left={left}
      right={right}
      bottom={bottom}
      wrapperWidth={wrapperWidth}
      wrapperHeight={wrapperHeight}
      {...props}
    >
      <div className="px-3 py-1.5 border-b border-border shrink-0">
        <div className="text-xs font-medium truncate">
          {memberIds.length} {type} nodes
        </div>
        <div className="text-[11px] text-muted-foreground">Cluster supernode</div>
      </div>
      <div className="p-1 flex flex-col">
        <Button variant="ghost" size="sm" className="justify-start h-7 text-xs" onClick={expand}>
          <Expand className="h-3.5 w-3.5 mr-2" /> Expand cluster
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="justify-start h-7 text-xs"
          onClick={selectMembers}
        >
          <ListChecks className="h-3.5 w-3.5 mr-2" /> Select members
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="justify-start h-7 text-xs"
          onClick={focusCluster}
        >
          <Focus className="h-3.5 w-3.5 mr-2" /> Focus cluster
        </Button>
      </div>
    </BaseContextMenu>
  )
})

export default ClusterContextMenu
