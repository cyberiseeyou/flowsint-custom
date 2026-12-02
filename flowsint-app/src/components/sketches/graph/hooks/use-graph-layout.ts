import { useState, useCallback } from 'react'
import { useLayout } from '@/hooks/use-layout'
import { lineageService } from '@/api/lineage-service'
import { layoutFlow } from '@/components/sketches/graph/utils/layouts'
import { useGraphControls } from '@/stores/graph-controls-store'

interface UseGraphLayoutParams {
  forceSettings: any
  containerSize: { width: number; height: number }
  saveAllNodePositions: (nodes: any[], force?: boolean) => void
  graphRef: React.RefObject<any>
  graphData: any
  sketchId?: string
}

export const useGraphLayout = ({
  forceSettings,
  containerSize,
  saveAllNodePositions,
  graphRef,
  graphData,
  sketchId
}: UseGraphLayoutParams) => {
  const [isRegeneratingLayout, setIsRegeneratingLayout] = useState(false)

  const { applyLayout } = useLayout({
    forceSettings,
    containerSize,
    saveAllNodePositions,
    onProgress: (progress) => {
      // Keep loading state active while worker is running
      if (progress < 100) {
        setIsRegeneratingLayout(true)
      }
    }
  })

  const setLineageParents = useGraphControls((s) => s.setLineageParents)

  const regenerateLayout = useCallback(async (layoutType: 'force' | 'hierarchy' | 'flow') => {
    if (!graphRef.current || !graphData?.nodes) {
      console.warn('Cannot regenerate layout: graph not ready')
      return
    }

    setIsRegeneratingLayout(true)

    try {
      if (layoutType === 'flow') {
        // Flow: layered top-down layout from backend lineage
        // (primary at top, derived nodes below their parent).
        const lineage = sketchId
          ? await lineageService.getLineage(sketchId).catch(() => null)
          : null
        const nodes = graphData.nodes
        const positions = layoutFlow(
          nodes,
          graphData.links,
          lineage
        )
        const byId = new Map(positions.map((p) => [p.nodeId, p]))
        for (const node of nodes) {
          const pos = byId.get(node.id)
          if (pos) {
            node.x = pos.x
            node.y = pos.y
            node.fx = pos.x
            node.fy = pos.y
          }
        }
        if (lineage) {
          const parents: Record<string, string | null> = {}
          for (const [uuid, entry] of Object.entries(lineage.nodes)) {
            parents[uuid] = entry.parent_uuid
          }
          setLineageParents(parents)
        }
        saveAllNodePositions(nodes, true)
      } else {
        setLineageParents({})
        await applyLayout({
          layoutType,
          nodes: graphData.nodes,
          edges: graphData.links
        })
      }

      // Wait a bit for positions to be applied, then zoom to fit
      setTimeout(() => {
        if (graphRef.current?.zoomToFit) {
          graphRef.current.zoomToFit(400)
        }
      }, 100)
    } catch (error) {
      console.error('Layout calculation failed:', error)
    } finally {
      // Keep overlay visible for smooth transition
      setTimeout(() => {
        setIsRegeneratingLayout(false)
      }, 600)
    }
  }, [applyLayout, graphRef, graphData, sketchId, saveAllNodePositions, setLineageParents])

  return {
    isRegeneratingLayout,
    regenerateLayout
  }
}
