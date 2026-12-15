import { useState, useCallback, useRef } from 'react'
import { collectionBridgeForNode, roleBadgeForNode } from '../utils/epistemic'
import { TooltipData, TooltipState } from '../utils/types'

export const useTooltip = (graphRef: React.RefObject<any>) => {
  const [tooltip, setTooltip] = useState<TooltipState>({
    x: 0,
    y: 0,
    data: null,
    visible: false
  })
  // Grace period so the pointer can travel from node to the
  // interactive hover card (role promotion buttons) before it hides.
  const hideTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const cancelHide = useCallback(() => {
    if (hideTimer.current) {
      clearTimeout(hideTimer.current)
      hideTimer.current = null
    }
  }, [])

  const positionNearNode = useCallback(
    (node: any, width: number, height: number): { x: number; y: number } | null => {
      if (!node || !graphRef.current) return null
      try {
        const screenCoords = graphRef.current.graph2ScreenCoords(node.x, node.y)
        let x = screenCoords.x
        let y = screenCoords.y - 30
        if (x + width > window.innerWidth) {
          x = window.innerWidth - width - 10
        }
        if (x < 10) {
          x = 10
        }
        if (y < height + 10) {
          y = screenCoords.y + 100
        }
        return { x, y }
      } catch {
        return null
      }
    },
    [graphRef]
  )

  const showTooltip = useCallback(
    (node: any) => {
      if (!node || !graphRef.current) {
        setTooltip((prev) => ({ ...prev, visible: false }))
        return
      }

      const weight = node.neighbors?.length || 0
      const label = node.nodeLabel || node.label || node.id

      const pos = positionNearNode(node, 120, 60)
      if (!pos) {
        setTooltip((prev) => ({ ...prev, visible: false }))
        return
      }

      cancelHide()
      setTooltip({
        x: pos.x,
        y: pos.y,
        data: {
          label,
          type: node.nodeType || 'unknown',
          connections: weight.toString(),
          node,
          roleLabel: roleBadgeForNode(node)?.label,
          bridgeCollectionNames: collectionBridgeForNode(node)?.collectionNames
        },
        visible: true
      })
    },
    [graphRef, positionNearNode, cancelHide]
  )

  /**
   * Maltego-style grouped-node card: hovering a collapsed collection's
   * virtual node lists every member node (label + type) so the
   * investigator can see what is grouped inside without expanding.
   * Read-only — pointer-events-none, like the plain tooltip.
   */
  const showCollectionTooltip = useCallback(
    (
      node: any,
      collection: {
        name: string
        color?: string | null
        members: { label: string; type: string }[]
        memberTypes: Record<string, number>
        relationshipCount: number
      }
    ) => {
      if (!node || !graphRef.current) {
        setTooltip((prev) => ({ ...prev, visible: false }))
        return
      }
      // Card is wider/taller than the plain tooltip; clamp to viewport.
      const pos = positionNearNode(node, 280, 320)
      if (!pos) {
        setTooltip((prev) => ({ ...prev, visible: false }))
        return
      }
      const data: TooltipData = {
        label: collection.name,
        type: 'collection',
        connections: String(collection.members.length),
        collectionMembers: collection.members,
        collectionMemberCount: collection.members.length,
        collectionMemberTypes: collection.memberTypes,
        collectionRelationshipCount: collection.relationshipCount,
        collectionColor: collection.color ?? undefined
      }
      cancelHide()
      setTooltip({ x: pos.x, y: pos.y, data, visible: true })
    },
    [graphRef, positionNearNode, cancelHide]
  )

  const hideTooltip = useCallback(() => {
    cancelHide()
    hideTimer.current = setTimeout(() => {
      setTooltip((prev) => ({ ...prev, visible: false }))
    }, 350)
  }, [cancelHide])

  const hideTooltipNow = useCallback(() => {
    cancelHide()
    setTooltip((prev) => ({ ...prev, visible: false }))
  }, [cancelHide])

  return {
    tooltip,
    showTooltip,
    showCollectionTooltip,
    hideTooltip,
    hideTooltipNow,
    cancelHide
  }
}
