import { useMemo, useState } from 'react'
import { CalendarRange } from 'lucide-react'
import { useGraphStore } from '@/stores/graph-store'
import { useNodesDisplaySettings, type ItemType } from '@/stores/node-display-settings'
import { MapFromAddress } from './map'
import { dateExtent, extractLocationPoints, filterByDateWindow } from './map-timeline'

/**
 * Map panel with geospatial timeline (review P4.11): all
 * address/imagery nodes on the map, with a date-window slider over
 * their provenance dates (reported/captured/collected). Undated
 * points are shown only on request — they cannot be placed on the
 * timeline honestly.
 */
const MapPanel = () => {
  const nodes = useGraphStore((state) => state.nodes)
  const nodeColors = useNodesDisplaySettings((s) => s.colors)

  const points = useMemo(
    () =>
      extractLocationPoints(
        nodes,
        (node) => node.nodeColor || nodeColors[node.nodeType as ItemType] || null
      ),
    [nodes, nodeColors]
  )
  const extent = useMemo(() => dateExtent(points), [points])

  // Window as fractions of the extent so slider state survives
  // extent changes when the graph reloads.
  const [windowFrac, setWindowFrac] = useState<[number, number]>([0, 1])
  const [includeUndated, setIncludeUndated] = useState(true)

  const fromMs = extent ? extent.minMs + windowFrac[0] * (extent.maxMs - extent.minMs) : 0
  const toMs = extent ? extent.minMs + windowFrac[1] * (extent.maxMs - extent.minMs) : 0
  const visible = useMemo(
    () =>
      extent ? filterByDateWindow(points, fromMs, toMs, includeUndated) : points,
    [points, extent, fromMs, toMs, includeUndated]
  )

  const fmt = (ms: number) => new Date(ms).toISOString().slice(0, 10)

  return (
    <div className="w-full grow h-full flex flex-col min-h-0">
      {extent && extent.datedCount > 1 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 border-b text-[11px] text-muted-foreground shrink-0">
          <span className="flex items-center gap-1 font-medium text-foreground">
            <CalendarRange className="h-3.5 w-3.5" /> Timeline
          </span>
          <span className="font-mono">{fmt(fromMs)}</span>
          <input
            type="range"
            min={0}
            max={1000}
            value={Math.round(windowFrac[0] * 1000)}
            aria-label="Timeline start"
            className="w-28 accent-primary"
            onChange={(e) => {
              const v = Number(e.target.value) / 1000
              setWindowFrac([Math.min(v, windowFrac[1]), windowFrac[1]])
            }}
          />
          <input
            type="range"
            min={0}
            max={1000}
            value={Math.round(windowFrac[1] * 1000)}
            aria-label="Timeline end"
            className="w-28 accent-primary"
            onChange={(e) => {
              const v = Number(e.target.value) / 1000
              setWindowFrac([windowFrac[0], Math.max(v, windowFrac[0])])
            }}
          />
          <span className="font-mono">{fmt(toMs)}</span>
          <label className="flex items-center gap-1 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={includeUndated}
              onChange={(e) => setIncludeUndated(e.target.checked)}
              className="accent-primary"
            />
            Undated ({extent.undatedCount})
          </label>
          <span className="ml-auto">
            {visible.length} of {points.length} places
          </span>
          {(windowFrac[0] > 0 || windowFrac[1] < 1) && (
            <button
              className="underline underline-offset-2 hover:text-foreground"
              onClick={() => setWindowFrac([0, 1])}
            >
              Reset
            </button>
          )}
        </div>
      )}
      <div className="flex-1 min-h-0">
        <MapFromAddress locations={visible} />
      </div>
    </div>
  )
}

export default MapPanel
