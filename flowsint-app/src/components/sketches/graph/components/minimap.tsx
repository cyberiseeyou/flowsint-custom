import { useEffect, useRef } from 'react'
import { GraphNode } from '@/types'

interface MinimapCanvasProps {
  nodes: GraphNode[]
  width?: number
  height?: number
  graphRef: React.RefObject<any>
  canvasWidth: number
  canvasHeight: number
  /** Focus ego set: nodes outside render faint. */
  egoNodeIds?: Set<string>
  /** Focus->primary path nodes: rendered with an accent ring. */
  pathNodeIds?: Set<string>
}

interface MinimapProjection {
  worldMinX: number
  worldMinY: number
  scale: number
  offsetX: number
  offsetY: number
}

const MinimapCanvas = ({
  nodes,
  width = 160,
  height = 120,
  graphRef,
  canvasWidth,
  canvasHeight,
  egoNodeIds,
  pathNodeIds
}: MinimapCanvasProps) => {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const animationFrameRef = useRef<number | null>(null)
  const projectionRef = useRef<MinimapProjection | null>(null)
  const draggingRef = useRef(false)

  useEffect(() => {
    const canvas = canvasRef.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return

    // Calculate bounding box of all nodes
    const getBounds = () => {
      const validNodes = nodes.filter((n) => typeof n.x === 'number' && typeof n.y === 'number')
      if (validNodes.length === 0) return null

      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity

      for (const node of validNodes) {
        if (node.x && node.x < minX) minX = node.x
        if (node.x && node.x > maxX) maxX = node.x
        if (node.y && node.y < minY) minY = node.y
        if (node.y && node.y > maxY) maxY = node.y
      }

      return { minX, minY, maxX, maxY }
    }

    const renderMinimap = () => {
      if (!graphRef.current) return

      const bounds = getBounds()
      if (!bounds) return

      const { minX, minY, maxX, maxY } = bounds

      try {
        // Check if required methods exist
        if (typeof graphRef.current.graph2ScreenCoords !== 'function' ||
          typeof graphRef.current.zoom !== 'function') {
          return
        }

        // Get the current zoom state from the graph
        const k = graphRef.current.zoom() || 1

        // Calculate viewport bounds in world coordinates
        const invScale = 1 / k
        const viewportWidth = canvasWidth * invScale
        const viewportHeight = canvasHeight * invScale

        // Get center position - use centerAt if available, otherwise default to origin
        let centerX = 0
        let centerY = 0

        if (typeof graphRef.current.centerAt === 'function') {
          const center = graphRef.current.centerAt()
          centerX = center?.x ?? 0
          centerY = center?.y ?? 0
        }

        const viewportX1 = centerX - viewportWidth / 2
        const viewportY1 = centerY - viewportHeight / 2
        const viewportX2 = centerX + viewportWidth / 2
        const viewportY2 = centerY + viewportHeight / 2

        // Expand bounds to include viewport
        const worldMinX = Math.min(minX, viewportX1)
        const worldMinY = Math.min(minY, viewportY1)
        const worldMaxX = Math.max(maxX, viewportX2)
        const worldMaxY = Math.max(maxY, viewportY2)

        const worldWidth = worldMaxX - worldMinX || 1
        const worldHeight = worldMaxY - worldMinY || 1

        // Scale to fit in minimap
        const scaleX = width / worldWidth
        const scaleY = height / worldHeight
        const scale = Math.min(scaleX, scaleY) * 0.9 // 0.9 for padding

        // Center content
        const offsetX = (width - worldWidth * scale) / 2
        const offsetY = (height - worldHeight * scale) / 2

        // Project function
        const project = (x: number, y: number): [number, number] => [
          (x - worldMinX) * scale + offsetX,
          (y - worldMinY) * scale + offsetY
        ]
        projectionRef.current = { worldMinX, worldMinY, scale, offsetX, offsetY }

        // Clear canvas
        ctx.clearRect(0, 0, width, height)

        // Draw nodes (cluster supernodes bigger; focus-dimmed faint)
        for (const node of nodes) {
          if (typeof node.x !== 'number' || typeof node.y !== 'number') continue

          const [cx, cy] = project(node.x, node.y)
          const isCluster = node.nodeProperties?.__clusterVirtual === true
          const isDimmed =
            egoNodeIds && !egoNodeIds.has(node.id) && !pathNodeIds?.has(node.id)

          ctx.beginPath()
          ctx.arc(cx, cy, isCluster ? 2.6 : 0.75, 0, 2 * Math.PI)
          ctx.fillStyle = node.nodeColor || '#888'
          ctx.globalAlpha = isDimmed ? 0.25 : 1
          ctx.fill()
          ctx.globalAlpha = 1

          if (isCluster || pathNodeIds?.has(node.id)) {
            ctx.beginPath()
            ctx.arc(cx, cy, isCluster ? 3.6 : 2.2, 0, 2 * Math.PI)
            ctx.strokeStyle = 'rgba(255, 115, 0, 0.9)'
            ctx.lineWidth = 1
            ctx.stroke()
          }
        }

        // Draw viewport rectangle
        const [vx1, vy1] = project(viewportX1, viewportY1)
        const [vx2, vy2] = project(viewportX2, viewportY2)

        const rectWidth = Math.abs(vx2 - vx1)
        const rectHeight = Math.abs(vy2 - vy1)
        const rectX = Math.min(vx1, vx2)
        const rectY = Math.min(vy1, vy2)

        ctx.strokeStyle = 'rgba(255, 115, 0, 0.8)'
        ctx.fillStyle = 'rgba(255, 115, 0, 0.1)'
        ctx.lineWidth = 1.4
        ctx.beginPath()
        ctx.roundRect(rectX, rectY, rectWidth, rectHeight, 2)
        ctx.fill()
        ctx.stroke()

      } catch (error) {
        // Silent fail if graph not ready
        return
      }
    }

    // Render loop
    const animate = () => {
      renderMinimap()
      animationFrameRef.current = requestAnimationFrame(animate)
    }

    animate()

    return () => {
      if (animationFrameRef.current) {
        cancelAnimationFrame(animationFrameRef.current)
      }
    }
  }, [nodes, width, height, graphRef, canvasWidth, canvasHeight, egoNodeIds, pathNodeIds])

  // Click / drag on the minimap jumps the main viewport to that spot.
  const jumpTo = (event: React.PointerEvent<HTMLCanvasElement>, animate: boolean) => {
    const projection = projectionRef.current
    const canvas = canvasRef.current
    if (!projection || !canvas || !graphRef.current?.centerAt) return
    const rect = canvas.getBoundingClientRect()
    const px = event.clientX - rect.left
    const py = event.clientY - rect.top
    const worldX = (px - projection.offsetX) / projection.scale + projection.worldMinX
    const worldY = (py - projection.offsetY) / projection.scale + projection.worldMinY
    graphRef.current.centerAt(worldX, worldY, animate ? 250 : 0)
  }

  return (
    <div
      style={{ width, height }}
      className="absolute bottom-3 right-3 bg-background/90 backdrop-blur-sm overflow-hidden border border-border rounded-lg"
      title="Minimap — click or drag to jump"
    >
      <canvas
        ref={canvasRef}
        width={width}
        height={height}
        className="bg-transparent cursor-pointer touch-none"
        onPointerDown={(e) => {
          draggingRef.current = true
          e.currentTarget.setPointerCapture(e.pointerId)
          jumpTo(e, true)
        }}
        onPointerMove={(e) => {
          if (draggingRef.current) jumpTo(e, false)
        }}
        onPointerUp={(e) => {
          draggingRef.current = false
          e.currentTarget.releasePointerCapture(e.pointerId)
        }}
        onPointerCancel={() => {
          draggingRef.current = false
        }}
      />
    </div>
  )
}

export default MinimapCanvas
