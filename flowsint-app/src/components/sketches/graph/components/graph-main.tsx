import { useGraphStore } from '@/stores/graph-store'
import React, { useRef, useCallback, useMemo, useEffect, SetStateAction, Dispatch } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import GraphViewer from '../index'
import NodeContextMenu from '../context-menu/node-context-menu'
import ClusterContextMenu from '../context-menu/cluster-context-menu'
import BackgroundContextMenu from '../context-menu/background-context-menu'
import EdgeContextMenu from '../context-menu/edge-context-menu'
import { SaveViewDialog } from './save-view-dialog'
import { lineageService } from '@/api/lineage-service'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useDeclutterStore, useSketchDeclutter, type FocusDepth } from '@/stores/graph-declutter-store'
import {
  clusterNodeType,
  isClusterNode,
  projectClusters,
  subtreeCollapsedCount
} from '../utils/cluster-projection'
import { PathPanel } from '../actions/path-finder'
import { RolePromotionDialog } from '../role-promotion'
import { useParams } from '@tanstack/react-router'
import { type GraphNode, GraphEdge } from '@/types'
import { useLinkCreation } from '../hooks/use-link-creation'
import { useQuickAdd } from '../hooks/use-quick-add'
import { QuickAddOverlay } from './quick-add-overlay'
import { usePermissions } from '@/hooks/use-can'
import { useCollectionStore } from '@/stores/collection-store'
import {
  isVirtualCollectionNode,
  projectGraphData,
  virtualNodeCollectionId
} from '../utils/collection-graph-projection'

type BaseContextMenuProps = {
  rawTop: number
  rawLeft: number
  wrapperWidth: number
  wrapperHeight: number
  onClick: () => void
}

type NodeContextMenuProps = BaseContextMenuProps & {
  node: GraphNode
  setMenu: Dispatch<SetStateAction<NodeContextMenuProps | null>>
}

type EdgeContextMenuProps = BaseContextMenuProps & {
  edge?: GraphEdge
  edges?: GraphEdge[]
  setMenu: Dispatch<SetStateAction<EdgeContextMenuProps | null>>
  onSubmitNew?: (edgeId: string, label: string) => void
  onDismissNew?: (edgeId: string) => void
}

type ClusterContextMenuProps = BaseContextMenuProps & {
  node: GraphNode
  setMenu: Dispatch<SetStateAction<ClusterContextMenuProps | null>>
}

type BackgroundContextMenuProps = BaseContextMenuProps & {
  nodes: GraphNode[]
  setMenu: Dispatch<SetStateAction<BackgroundContextMenuProps | null>>
}

const GraphMain = () => {
  const { id: sketchId } = useParams({ strict: false })
  const { canEdit, canCreate } = usePermissions()
  const filteredNodes = useGraphStore((s) => s.filteredNodes)
  const filteredEdges = useGraphStore((s) => s.filteredEdges)
  const toggleNodeSelection = useGraphStore((s) => s.toggleNodeSelection)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)
  const clearSelectedNodes = useGraphStore((s) => s.clearSelectedNodes)
  const clearSelectedEdges = useGraphStore((s) => s.clearSelectedEdges)
  const setCurrentEdgeId = useGraphStore((s) => s.setCurrentEdgeId)
  const selectedNodes = useGraphStore((s) => s.selectedNodes)
  const selectedEdges = useGraphStore((s) => s.selectedEdges)

  const graphRef = useRef<any>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const [nodeMenu, setNodeMenu] = React.useState<NodeContextMenuProps | null>(null)
  const [clusterMenu, setClusterMenu] = React.useState<ClusterContextMenuProps | null>(null)
  const [edgeMenu, setEdgeMenu] = React.useState<EdgeContextMenuProps | null>(null)
  const [background, setBackgroundMenu] = React.useState<BackgroundContextMenuProps | null>(null)

  // --- Collections: load per sketch, project collapsed/filtered graph. ---
  // (Load lives here, not in GraphMain: the left-panel Collections tab
  // outlives the graph view, and GraphMain unmounts when the view
  // switches to Table/Map — its cleanup used to reset the store, which
  // emptied the sidebar's Collections tab on every view switch.)
  const collections = useCollectionStore((s) => s.collections)
  const membersByCollection = useCollectionStore((s) => s.membersByCollection)
  const collapsedIds = useCollectionStore((s) => s.collapsedIds)
  const filterCollectionId = useCollectionStore((s) => s.filterCollectionId)
  const selectCollection = useCollectionStore((s) => s.selectCollection)
  const toggleCollectionCollapse = useCollectionStore((s) => s.toggleCollapse)

  const projected = useMemo(
    () =>
      projectGraphData({
        nodes: filteredNodes,
        edges: filteredEdges,
        collections,
        membersByCollection,
        collapsedIds,
        filterCollectionId
      }),
    [filteredNodes, filteredEdges, collections, membersByCollection, collapsedIds, filterCollectionId]
  )

  // --- Declutter (Wave 2): lineage children + cluster projection. ---
  const declutter = useSketchDeclutter(sketchId)
  const setLineageChildren = useDeclutterStore((s) => s.setLineageChildren)
  const setRepresentatives = useDeclutterStore((s) => s.setRepresentatives)
  const setLineageParents = useGraphControls((s) => s.setLineageParents)
  const lineageChildren = useDeclutterStore((s) =>
    sketchId ? s.lineageChildrenBySketch[sketchId] : undefined
  )

  const { data: lineage } = useQuery({
    queryKey: ['lineage', sketchId],
    queryFn: () => lineageService.getLineage(sketchId!),
    enabled: !!sketchId,
    staleTime: 60_000
  })

  useEffect(() => {
    if (!sketchId || !lineage) return
    const idByUuid = new Map<string, string>()
    filteredNodes.forEach((n) => {
      if (n.uuid) idByUuid.set(n.uuid, n.id)
    })
    const children: Record<string, string[]> = {}
    const parents: Record<string, string | null> = {}
    Object.entries(lineage.nodes).forEach(([uuid, entry]) => {
      parents[uuid] = entry.parent_uuid
      const id = idByUuid.get(uuid)
      if (!id) return
      children[id] = entry.children
        .map((childUuid) => idByUuid.get(childUuid))
        .filter((v): v is string => !!v)
    })
    setLineageChildren(sketchId, children)
    setLineageParents(parents)
  }, [sketchId, lineage, filteredNodes, setLineageChildren, setLineageParents])

  const clusterProjected = useMemo(
    () =>
      projectClusters({
        nodes: projected.nodes,
        edges: projected.edges,
        collapsedTypes: declutter.collapsedTypes,
        collapsedSubtrees: declutter.collapsedSubtrees,
        lineageChildren: lineageChildren ?? {}
      }),
    [projected, declutter.collapsedTypes, declutter.collapsedSubtrees, lineageChildren]
  )

  useEffect(() => {
    if (sketchId) setRepresentatives(sketchId, clusterProjected.representativeOf)
  }, [sketchId, clusterProjected.representativeOf, setRepresentatives])

  const {
    linkCreation,
    shiftHeld,
    startLinking,
    completeLinking,
    cancelLinkCreation,
    submitNewEdge,
    dismissNewEdge
  } = useLinkCreation(sketchId)

  const { quickAdd, openQuickAdd, closeQuickAdd, setQuickAddText, submitQuickAdd } =
    useQuickAdd(sketchId)

  const lastCollectionClickRef = useRef<{ id: string | null; time: number }>({
    id: null,
    time: 0
  })

  const lastClusterClickRef = useRef<{ id: string | null; time: number }>({
    id: null,
    time: 0
  })

  const handleNodeClick = useCallback(
    (node: any, event: MouseEvent) => {
      // Cluster supernodes: single-click selects the cluster,
      // double-click expands it back into its member nodes.
      if (isClusterNode(node)) {
        const now = Date.now()
        if (
          lastClusterClickRef.current.id === node.id &&
          now - lastClusterClickRef.current.time < 400
        ) {
          lastClusterClickRef.current = { id: null, time: 0 }
          const type = clusterNodeType(node)
          if (sketchId && type) {
            useDeclutterStore.getState().toggleTypeCluster(sketchId, type)
          }
          useDeclutterStore.getState().setSelectedClusterId(null)
          return
        }
        lastClusterClickRef.current = { id: node.id, time: now }
        useDeclutterStore.getState().setSelectedClusterId(node.id)
        setCurrentNodeId(null)
        clearSelectedNodes()
        clearSelectedEdges()
        setCurrentEdgeId(null)
        return
      }
      useDeclutterStore.getState().setSelectedClusterId(null)

      // Subtree-collapsed root: double-click expands its descendants.
      if (sketchId && subtreeCollapsedCount(node) > 0) {
        const now = Date.now()
        if (
          lastClusterClickRef.current.id === node.id &&
          now - lastClusterClickRef.current.time < 400
        ) {
          lastClusterClickRef.current = { id: null, time: 0 }
          useDeclutterStore.getState().toggleSubtree(sketchId, node.id)
          return
        }
        lastClusterClickRef.current = { id: node.id, time: now }
      }

      // Virtual collection nodes are not graph nodes: single-click selects
      // the collection, double-click toggles its collapsed state.
      if (isVirtualCollectionNode(node)) {
        const collectionId = virtualNodeCollectionId(node)
        if (!collectionId) return
        const now = Date.now()
        if (
          lastCollectionClickRef.current.id === collectionId &&
          now - lastCollectionClickRef.current.time < 400
        ) {
          lastCollectionClickRef.current = { id: null, time: 0 }
          toggleCollectionCollapse(collectionId)
          return
        }
        lastCollectionClickRef.current = { id: collectionId, time: now }
        selectCollection(collectionId)
        setCurrentNodeId(null)
        clearSelectedNodes()
        clearSelectedEdges()
        setCurrentEdgeId(null)
        return
      }
      const isMultiSelect = event.ctrlKey || event.shiftKey
      if (isMultiSelect) {
        toggleNodeSelection(node, true)
      } else {
        setCurrentNodeId(node.id)
        clearSelectedNodes()
      }
    },
    [
      toggleNodeSelection,
      setCurrentNodeId,
      clearSelectedNodes,
      clearSelectedEdges,
      setCurrentEdgeId,
      selectCollection,
      toggleCollectionCollapse,
      sketchId
    ]
  )

  const lastBgClickRef = useRef(0)

  const handleBackgroundClick = useCallback(
    (event?: MouseEvent) => {
      // Double-click detection from consecutive onBackgroundClick calls
      const now = Date.now()
      if (event && now - lastBgClickRef.current < 400) {
        lastBgClickRef.current = 0
        if (canCreate && graphRef.current && containerRef.current) {
          const rect = containerRef.current.getBoundingClientRect()
          const sx = event.clientX - rect.left
          const sy = event.clientY - rect.top
          const gc = graphRef.current.screen2GraphCoords(sx, sy)
          openQuickAdd(sx, sy, gc.x, gc.y)
        }
        return
      }
      lastBgClickRef.current = now

      if (linkCreation.mode !== 'idle') {
        cancelLinkCreation()
        return
      }
      setCurrentNodeId(null)
      clearSelectedNodes()
      clearSelectedEdges()
      setCurrentEdgeId(null)
      setNodeMenu(null)
      setClusterMenu(null)
      setEdgeMenu(null)
      setBackgroundMenu(null)
      useDeclutterStore.getState().setSelectedClusterId(null)
    },
    [openQuickAdd, linkCreation.mode, cancelLinkCreation, setCurrentNodeId, clearSelectedNodes, clearSelectedEdges, setCurrentEdgeId]
  )

  // Stable ref so ForceGraph2D always calls the latest version
  const bgClickRef = useRef(handleBackgroundClick)
  bgClickRef.current = handleBackgroundClick
  const stableBackgroundClick = useCallback((event?: MouseEvent) => {
    bgClickRef.current(event)
  }, [])

  const onNodeContextMenu = useCallback(
    (node: any, event: MouseEvent) => {
      if (!containerRef.current || !node) return
      // Virtual collection nodes have no graph actions — no context menu.
      if (isVirtualCollectionNode(node)) return

      const pane = containerRef.current.getBoundingClientRect()
      const relativeX = event.clientX - pane.left
      const relativeY = event.clientY - pane.top

      // Cluster supernodes get their own small menu.
      if (isClusterNode(node)) {
        setClusterMenu({
          node,
          rawTop: relativeY,
          rawLeft: relativeX,
          wrapperWidth: pane.width,
          wrapperHeight: pane.height,
          setMenu: setClusterMenu,
          onClick: stableBackgroundClick
        })
        setNodeMenu(null)
        return
      }
      setClusterMenu(null)

      if (selectedNodes.length > 0) {
        setBackgroundMenu({
          nodes: selectedNodes,
          rawTop: relativeY,
          rawLeft: relativeX,
          wrapperWidth: pane.width,
          wrapperHeight: pane.height,
          setMenu: setBackgroundMenu,
          onClick: stableBackgroundClick
        })
        setNodeMenu(null)
        return
      }
      setNodeMenu({
        node,
        rawTop: relativeY,
        rawLeft: relativeX,
        wrapperWidth: pane.width,
        wrapperHeight: pane.height,
        setMenu: setNodeMenu,
        onClick: stableBackgroundClick
      })
    },
    [selectedNodes]
  )

  const onEdgeContextMenu = useCallback(
    (edge: any, event: MouseEvent) => {
      if (!containerRef.current || !edge) return

      const pane = containerRef.current.getBoundingClientRect()
      const relativeX = event.clientX - pane.left
      const relativeY = event.clientY - pane.top

      if (selectedEdges.length > 0) {
        setEdgeMenu({
          edges: selectedEdges,
          rawTop: relativeY,
          rawLeft: relativeX,
          wrapperWidth: pane.width,
          wrapperHeight: pane.height,
          setMenu: setEdgeMenu,
          onClick: stableBackgroundClick
        })
      } else {
        setEdgeMenu({
          edge,
          rawTop: relativeY,
          rawLeft: relativeX,
          wrapperWidth: pane.width,
          wrapperHeight: pane.height,
          setMenu: setEdgeMenu,
          onClick: stableBackgroundClick
        })
      }
      setNodeMenu(null)
      setBackgroundMenu(null)
    },
    [selectedEdges, handleBackgroundClick]
  )

  const onBackgroundContextMenu = useCallback((event: MouseEvent) => {
    if (!containerRef.current) return
    const pane = containerRef.current.getBoundingClientRect()
    const relativeX = event.clientX - pane.left
    const relativeY = event.clientY - pane.top

    setBackgroundMenu({
      nodes: selectedNodes,
      rawTop: relativeY,
      rawLeft: relativeX,
      wrapperWidth: pane.width,
      wrapperHeight: pane.height,
      setMenu: setBackgroundMenu,
      onClick: stableBackgroundClick
    })
  }, [])

  // On link creation complete: create edge in store, then open edge context menu
  const handleCompleteLinking = useCallback(
    (targetNode: GraphNode, screenX: number, screenY: number) => {
      const newEdge = completeLinking(targetNode)
      if (!newEdge || !containerRef.current) return

      const pane = containerRef.current.getBoundingClientRect()

      setEdgeMenu({
        edge: newEdge,
        rawTop: screenY,
        rawLeft: screenX,
        wrapperWidth: pane.width,
        wrapperHeight: pane.height,
        setMenu: setEdgeMenu,
        onClick: stableBackgroundClick,
        onSubmitNew: submitNewEdge,
        onDismissNew: dismissNewEdge
      })
    },
    [completeLinking, handleBackgroundClick, submitNewEdge, dismissNewEdge]
  )

  const linkCreationProp = useMemo(
    () => canCreate ? ({
      shiftHeld,
      sourceNode: linkCreation.sourceNode,
      onStartLinking: startLinking,
      onCompleteLinking: handleCompleteLinking,
      onCancel: cancelLinkCreation
    }) : undefined,
    [canCreate, shiftHeld, linkCreation.sourceNode, startLinking, handleCompleteLinking, cancelLinkCreation]
  )

  const handleGraphRef = useCallback((ref: any) => {
    graphRef.current = ref
  }, [])

  // --- Declutter overlays: focus chip + large-graph hint ---
  const focusNode = useMemo(() => {
    if (!declutter.focus) return null
    return (
      clusterProjected.nodes.find((n) => n.id === declutter.focus!.nodeId) ??
      filteredNodes.find((n) => n.id === declutter.focus!.nodeId) ??
      null
    )
  }, [declutter.focus, clusterProjected.nodes, filteredNodes])

  const showLargeGraphHint =
    filteredNodes.length > 150 &&
    declutter.collapsedTypes.length === 0 &&
    declutter.collapsedSubtrees.length === 0 &&
    !declutter.hintDismissed

  const clusterAllTypes = useCallback(() => {
    if (!sketchId) return
    const types = [...new Set(filteredNodes.map((n) => n.nodeType))]
    useDeclutterStore.getState().setCollapsedTypes(sketchId, types)
  }, [sketchId, filteredNodes])

  const temporalBrush = useDeclutterStore((s) =>
    sketchId ? s.temporalBySketch[sketchId] : null
  )

  return (
    <div ref={containerRef} className="relative h-full w-full bg-background">
      <GraphViewer
        nodes={clusterProjected.nodes}
        edges={clusterProjected.edges}
        onNodeClick={handleNodeClick}
        onNodeRightClick={onNodeContextMenu}
        onEdgeRightClick={onEdgeContextMenu}
        onBackgroundRightClick={onBackgroundContextMenu}
        onBackgroundClick={stableBackgroundClick}
        showLabels={true}
        showIcons={true}
        onGraphRef={handleGraphRef}
        enableNodeDrag={canEdit && !shiftHeld}
        allowLasso
        sketchId={sketchId}
        linkCreation={linkCreationProp}
      />
      <QuickAddOverlay
        active={quickAdd.active}
        position={quickAdd.position}
        text={quickAdd.text}
        detection={quickAdd.detection}
        loading={quickAdd.loading}
        onTextChange={setQuickAddText}
        onSubmit={submitQuickAdd}
        onCancel={closeQuickAdd}
      />
      <PathPanel />
      <RolePromotionDialog />
      {sketchId && <SaveViewDialog sketchId={sketchId} />}

      {/* Focus-mode chip: depth control + exit (Esc also exits). */}
      {declutter.focus && sketchId && (
        <div className="absolute bottom-3 left-1/2 -translate-x-1/2 z-50 flex items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 shadow-sm">
          <span className="text-xs">
            Focus: <span className="font-medium">{focusNode?.nodeLabel ?? 'node'}</span>
          </span>
          <div className="flex items-center gap-0.5">
            {([1, 2, 3] as FocusDepth[]).map((d) => (
              <Button
                key={d}
                size="sm"
                variant={declutter.focus!.depth === d ? 'secondary' : 'ghost'}
                className="h-6 w-6 px-0 text-xs"
                onClick={() => useDeclutterStore.getState().setFocusDepth(sketchId, d)}
              >
                {d}
              </Button>
            ))}
          </div>
          <span className="text-[11px] text-muted-foreground">hops</span>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 w-6 px-0"
            title="Exit focus (Esc)"
            onClick={() => useDeclutterStore.getState().setFocus(sketchId, null)}
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      )}

      {/* Timeline brush chip: window label + clear (temporal focus). */}
      {temporalBrush && sketchId && (
        <div className="absolute bottom-14 left-1/2 -translate-x-1/2 z-50 flex items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 shadow-sm">
          <span className="text-xs">
            Timeline: <span className="font-medium">{temporalBrush.label}</span>
          </span>
          <span className="text-[11px] text-muted-foreground">
            {temporalBrush.nodeIds.length} active
          </span>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 w-6 px-0"
            title="Clear timeline brush"
            onClick={() => useDeclutterStore.getState().setTemporalBrush(sketchId, null)}
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      )}

      {/* Large-graph hint: one-click type clustering (never forced). */}
      {showLargeGraphHint && sketchId && !declutter.focus && (
        <div className="absolute bottom-3 left-1/2 -translate-x-1/2 z-50 flex items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 shadow-sm">
          <span className="text-xs text-muted-foreground">
            {filteredNodes.length} nodes — declutter with type clusters
          </span>
          <Button size="sm" variant="secondary" className="h-6 text-xs" onClick={clusterAllTypes}>
            Cluster by type
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 w-6 px-0"
            title="Dismiss"
            onClick={() => useDeclutterStore.getState().dismissHint(sketchId)}
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      )}

      {nodeMenu && selectedNodes.length === 0 && <NodeContextMenu {...nodeMenu} />}
      {clusterMenu && sketchId && <ClusterContextMenu {...clusterMenu} sketchId={sketchId} />}
      {edgeMenu && <EdgeContextMenu {...edgeMenu} />}
      {background && <BackgroundContextMenu {...background} />}
      {!background && nodeMenu && selectedNodes.length > 0 && (
        <BackgroundContextMenu
          nodes={selectedNodes}
          rawTop={nodeMenu.rawTop}
          rawLeft={nodeMenu.rawLeft}
          wrapperWidth={nodeMenu.wrapperWidth}
          wrapperHeight={nodeMenu.wrapperHeight}
          setMenu={setBackgroundMenu}
          onClick={nodeMenu.onClick}
        />
      )}
    </div>
  )
}

export default GraphMain
