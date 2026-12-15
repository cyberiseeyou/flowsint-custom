import { useCallback, useState } from 'react'
import { Route, X, Loader2, Users } from 'lucide-react'
import { toast } from 'sonner'
import { useParams } from '@tanstack/react-router'
import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePathfinder } from '@/hooks/use-pathfinder'
import {
  mapBackendPath,
  nodesByUuid,
  pathfindingService,
  resolveSharedNeighbors
} from '@/api/pathfinding-service'
import { ToolbarButton } from '../../toolbar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ResizableContainer } from '@/components/ui/resizable-container'
import { useNodesDisplaySettings } from '@/stores/node-display-settings'

/**
 * Pathfinding between two selected nodes (review P3.9): backend
 * K-shortest paths + shared neighbors first; the client BFS worker
 * is the fallback when the API is unreachable or nodes lack uuids
 * (the panel says which source answered).
 */
export function PathFinder() {
  const [isLoading, setIsLoading] = useState(false)
  const { findPath } = usePathfinder()
  const { id: sketchId } = useParams({ strict: false })

  const selectedNodes = useGraphStore((s) => s.selectedNodes)
  const nodes = useGraphStore((s) => s.filteredNodes)
  const edges = useGraphStore((s) => s.filteredEdges)
  const setHighlightedNodes = useGraphStore((s) => s.setHighlightedNodes)
  const setPath = useGraphStore((s) => s.setPath)
  const setPathfinding = useGraphStore((s) => s.setPathfinding)
  const zoomToSelection = useGraphControls((s) => s.zoomToSelection)

  const areExactlyTwoSelected = selectedNodes.length === 2

  const handleFindPath = useCallback(async () => {
    if (!areExactlyTwoSelected) return
    const [source, target] = selectedNodes
    setIsLoading(true)
    try {
      if (sketchId && source.uuid && target.uuid) {
        try {
          const [pathsRes, sharedRes] = await Promise.all([
            pathfindingService.findPaths(sketchId, source.uuid, target.uuid, 3),
            pathfindingService.sharedNeighbors(sketchId, source.uuid, target.uuid)
          ])
          const byUuid = nodesByUuid(nodes)
          const paths = pathsRes.paths.map((p) => mapBackendPath(p, byUuid))
          const shared = resolveSharedNeighbors(sharedRes.shared, byUuid).map((entry) => ({
            graphNodeId: entry.graphNodeId,
            label: entry.label,
            nodeType: entry.nodeType,
            labelsFromA: entry.labels_from_a,
            labelsFromB: entry.labels_from_b
          }))
          setPathfinding({
            fromLabel: source.nodeLabel,
            toLabel: target.nodeLabel,
            paths,
            shared,
            source: 'backend'
          })
          if (paths.length > 0) {
            setPath(paths[0])
            setHighlightedNodes(paths[0].ids)
            zoomToSelection()
          } else {
            setPath(null)
            setHighlightedNodes([source.id, target.id, ...shared.map((s) => s.graphNodeId)])
            toast.info(
              shared.length > 0
                ? `No path within 6 hops — ${shared.length} shared neighbor${shared.length === 1 ? '' : 's'} found`
                : 'No path found between these nodes'
            )
          }
          return
        } catch {
          toast.warning('Pathfinding API unavailable — using local search')
        }
      }
      const result = await findPath(nodes, edges, source.id, target.id)
      if (result) {
        setPathfinding({
          fromLabel: source.nodeLabel,
          toLabel: target.nodeLabel,
          paths: [result],
          shared: [],
          source: 'client'
        })
        setPath(result)
        setHighlightedNodes(result.ids)
        zoomToSelection()
      } else {
        toast.info('No path found between these nodes')
      }
    } catch {
      toast.error('Failed to find path')
    } finally {
      setIsLoading(false)
    }
  }, [
    areExactlyTwoSelected,
    selectedNodes,
    nodes,
    edges,
    sketchId,
    findPath,
    setPath,
    setPathfinding,
    setHighlightedNodes,
    zoomToSelection
  ])

  return (
    <ToolbarButton
      icon={
        isLoading ? (
          <Loader2 className="h-4 w-4 opacity-70 animate-spin" />
        ) : (
          <Route className="h-4 w-4 opacity-70" />
        )
      }
      tooltip="Find paths + shared neighbors (select 2 nodes)"
      onClick={handleFindPath}
      disabled={!areExactlyTwoSelected || isLoading}
      badge={areExactlyTwoSelected ? 2 : null}
    />
  )
}

export function PathPanel() {
  const path = useGraphStore((s) => s.path)
  const pathfinding = useGraphStore((s) => s.pathfinding)
  const setPath = useGraphStore((s) => s.setPath)
  const setPathfinding = useGraphStore((s) => s.setPathfinding)
  const setHighlightedNodes = useGraphStore((s) => s.setHighlightedNodes)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)
  const nodesMapping = useGraphStore((s) => s.nodesMapping)
  const nodeColors = useNodesDisplaySettings((s) => s.colors)

  const handleClose = useCallback(() => {
    setPath(null)
    setPathfinding(null)
    setHighlightedNodes([])
  }, [setPath, setPathfinding, setHighlightedNodes])

  const handleNodeClick = useCallback(
    (nodeId: string) => {
      setCurrentNodeId(nodeId)
    },
    [setCurrentNodeId]
  )

  if (!path && !pathfinding) return null
  const activePath = path ?? pathfinding?.paths[0] ?? null
  const alternatePaths = (pathfinding?.paths ?? []).filter((p) => p !== activePath)
  const shared = pathfinding?.shared ?? []

  return (
    <div className="absolute top-2 right-2 z-50">
      <ResizableContainer
        defaultWidth={280}
        defaultHeight={380}
        minWidth={200}
        minHeight={160}
        maxWidth={500}
        maxHeight={640}
        handles={['se', 'sw']}
        storageKey="resizable-path-panel"
        className="rounded-xl border bg-card shadow-lg"
      >
        <div className="flex flex-col h-full">
          <div className="flex items-center justify-between px-3 py-2 border-b shrink-0">
            <span className="text-sm font-medium truncate">
              {pathfinding
                ? `${pathfinding.fromLabel} ↔ ${pathfinding.toLabel}`
                : `Path (${activePath?.nodes.length ?? 0} nodes)`}
            </span>
            {pathfinding && (
              <Badge variant="outline" className="text-[10px] px-1.5 py-0 shrink-0">
                {pathfinding.source === 'backend' ? 'server' : 'local'}
              </Badge>
            )}
            <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" onClick={handleClose}>
              <X className="h-3.5 w-3.5" />
            </Button>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden">
            <div className="p-2 space-y-1">
              {activePath ? (
                activePath.nodes.map((node, index) => {
                  const edge = index < activePath.edges.length ? activePath.edges[index] : null
                  const graphNode = nodesMapping.get(node.id)
                  const color =
                    graphNode?.nodeColor ||
                    nodeColors[node.node_type as keyof typeof nodeColors] ||
                    '#888'
                  return (
                    <div key={`${node.id}-${index}`} className="overflow-hidden">
                      <button
                        onClick={() => handleNodeClick(node.id)}
                        className="w-full text-left px-2 py-1.5 rounded hover:bg-muted flex items-center gap-2 overflow-hidden"
                      >
                        <div
                          className="w-2 h-2 rounded-full shrink-0"
                          style={{ backgroundColor: color }}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="text-sm truncate">{node.label}</div>
                          <Badge variant="secondary" className="px-1 max-w-full truncate block">
                            {node.node_type}
                          </Badge>
                        </div>
                      </button>
                      {edge && (
                        <div className="flex items-center gap-2 px-2 py-0.5 ml-3 overflow-hidden">
                          <div className="w-px h-4 bg-border shrink-0" />
                          <span className="text-[10px] text-muted-foreground truncate block min-w-0">
                            {edge.label}
                          </span>
                        </div>
                      )}
                    </div>
                  )
                })
              ) : (
                <p className="text-xs text-muted-foreground px-1 py-2">
                  No path within the hop limit.
                </p>
              )}

              {alternatePaths.length > 0 && (
                <div className="pt-2">
                  <p className="text-[11px] font-medium text-muted-foreground px-1 pb-1">
                    Alternate paths
                  </p>
                  {alternatePaths.map((alt, i) => (
                    <button
                      key={i}
                      onClick={() => {
                        setPath(alt)
                        setHighlightedNodes(alt.ids)
                      }}
                      className="w-full text-left px-2 py-1.5 rounded hover:bg-muted text-xs"
                    >
                      <span className="font-medium">{alt.edges.length} hops:</span>{' '}
                      <span className="text-muted-foreground">
                        {alt.nodes.map((n) => n.label).join(' → ')}
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {shared.length > 0 && (
                <div className="pt-2">
                  <p className="flex items-center gap-1 text-[11px] font-medium text-muted-foreground px-1 pb-1">
                    <Users className="h-3 w-3" /> Shared neighbors ({shared.length})
                  </p>
                  {shared.map((entry) => (
                    <button
                      key={entry.graphNodeId}
                      onClick={() => handleNodeClick(entry.graphNodeId)}
                      className="w-full text-left px-2 py-1.5 rounded hover:bg-muted overflow-hidden"
                    >
                      <div className="text-sm truncate">{entry.label ?? entry.graphNodeId}</div>
                      <div className="text-[10px] text-muted-foreground truncate">
                        {entry.nodeType}
                        {entry.labelsFromA.length > 0 &&
                          ` · ${entry.labelsFromA.join(', ')}`}
                        {entry.labelsFromB.length > 0 &&
                          ` · ${entry.labelsFromB.join(', ')}`}
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </ResizableContainer>
    </div>
  )
}
