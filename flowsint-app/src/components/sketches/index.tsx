import { useLoaderData } from '@tanstack/react-router'
import { useEffect, memo } from 'react'
import { useGraphStore } from '@/stores/graph-store'
import { CreateRelationDialog } from './create-relation'
import GraphLoader from './graph/components/graph-loader'
import NewActions from './add-item-dialog'
import Settings, { KeyboardShortcuts } from './settings/settings'
import { type GraphNode, type GraphEdge } from '@/types'
import { MergeDialog } from './graph/actions/merge-nodes'
import { useCollectionStore } from '@/stores/collection-store'
import { useGraphRefresh } from '@/hooks/use-graph-refresh'
import { DockWorkspace } from './workspace/dock-workspace'

interface GraphPanelProps {
  graphData: { nds: GraphNode[]; rls: GraphEdge[] } | null
  isLoading: boolean
  isRefetching: boolean
}

/**
 * Sketch page: data loading + workspace-level dialogs around the
 * dockable workspace. Graph/Table/Map/Relationships and every side
 * panel are dock panels (see workspace/panels.tsx); dialogs stay at
 * this level so they survive panel moves.
 */
const GraphPanel = ({ graphData, isLoading }: GraphPanelProps) => {
  const updateGraphData = useGraphStore((s) => s.updateGraphData)
  const setFilters = useGraphStore((s) => s.setFilters)
  const filters = useGraphStore((s) => s.filters)

  const { params, sketch } = useLoaderData({
    from: '/_auth/dashboard/investigations/$investigationId/$type/$id'
  })

  // Dedicated hook for graph refresh on transform completion
  useGraphRefresh(params.id)

  // Collections are sketch-scoped and the Collections panel outlives
  // the graph view: load here (this component stays mounted across
  // panel moves) rather than in GraphMain, whose unmount used to
  // reset the store and empty the sidebar on Table view.
  const loadCollections = useCollectionStore((s) => s.load)
  const resetCollections = useCollectionStore((s) => s.reset)
  useEffect(() => {
    if (!params.id) return
    loadCollections(params.id)
    return () => resetCollections()
  }, [params.id, loadCollections, resetCollections])

  useEffect(() => {
    if (graphData?.nds && graphData?.rls) {
      updateGraphData(graphData.nds, graphData.rls)
      const types = new Set(graphData.nds.map((n) => n.nodeType))
      setFilters({
        ...filters,
        types: Array.from(types).map((t) => ({
          type: t,
          checked: true
        }))
      })
    }
  }, [graphData?.nds, graphData?.rls, setFilters])

  if (isLoading) {
    return <GraphLoader />
  }

  if (!sketch || !graphData) {
    return (
      <div className="h-full w-full flex items-center justify-center">
        <div className="text-center">
          <h2 className="text-lg font-semibold text-destructive mb-2">Error loading graph</h2>
          <p className="text-muted-foreground">Could not load graph data. Please try again.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="h-full w-full flex flex-col relative bg-background overflow-clip">
      <DockWorkspace sketchId={params.id} isLoading={isLoading} />
      <NewActions />
      <CreateRelationDialog />
      <MergeDialog />
      <Settings />
      <KeyboardShortcuts />
    </div>
  )
}

export default memo(GraphPanel)
