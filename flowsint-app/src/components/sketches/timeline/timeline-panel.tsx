import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams } from '@tanstack/react-router'
import {
  CalendarRange,
  ChevronLeft,
  ChevronRight,
  List,
  Presentation,
  RefreshCw,
  Rows3,
  X
} from 'lucide-react'
import { timelineService, type TimelineEvent } from '@/api/timeline-service'
import { useGraphStore } from '@/stores/graph-store'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
import { useCoordinationStore } from '@/stores/coordination-store'
import { focusEntities } from '@/lib/entity-focus'
import { Button } from '@/components/ui/button'
import { cn, isMac } from '@/lib/utils'
import { SHORTCUTS, matchesShortcut } from '@/lib/keyboard-shortcuts'
import {
  buildTimeScale,
  computeTemporalBrush,
  eventsBounds,
  formatDateLabel,
  visibleEvents
} from './timeline-utils'

/**
 * Coordinated timeline panel (Wave 3 F3): chronological events in
 * entity swimlanes (primary + family first). Dragging a brush on
 * the axis dims the graph to the entities/edges active in that
 * window; clicking an event focuses its entity and opens the
 * provenance History tab. ``[`` / ``]`` step through events.
 */

const KIND_COLORS: Record<string, string> = {
  birth: '#22c55e',
  death: '#6b7280',
  address: '#3b82f6',
  court_case: '#f59e0b',
  dissolution: '#ef4444',
  court_decision: '#a855f7',
  marriage_license: '#ec4899',
  license: '#14b8a6',
  document: '#64748b',
  relationship: '#ec4899',
  observation: '#0ea5e9',
  dated_record: '#94a3b8'
}

const kindColor = (kind: string): string => KIND_COLORS[kind] ?? '#94a3b8'

const isTypingTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false
  return (
    target.tagName === 'INPUT' ||
    target.tagName === 'TEXTAREA' ||
    target.tagName === 'SELECT' ||
    target.isContentEditable
  )
}

export const TimelinePanel = () => {
  const params = useParams({ strict: false }) as { id?: string }
  const sketchId = params.id
  const graphEdges = useGraphStore((s) => s.edges)
  const setTemporalBrush = useDeclutterStore((s) => s.setTemporalBrush)
  const temporalBrush = useDeclutterStore((s) =>
    sketchId ? s.temporalBySketch[sketchId] : null
  )
  const focusedEventId = useCoordinationStore((s) => s.focusedEventId)
  const setFocusedEventId = useCoordinationStore((s) => s.setFocusedEventId)
  const openBriefing = useCoordinationStore((s) => s.openBriefing)
  const briefingOpen = useCoordinationStore((s) => s.briefingOpen)

  const [includeRecords, setIncludeRecords] = useState(false)
  const [view, setView] = useState<'lanes' | 'list'>('lanes')
  const [drag, setDrag] = useState<{ start: number; current: number } | null>(null)
  const axisRef = useRef<HTMLDivElement | null>(null)

  const {
    data: timeline,
    isLoading,
    isError,
    refetch,
    isFetching
  } = useQuery({
    queryKey: ['timeline', sketchId],
    queryFn: () => timelineService.getTimeline(sketchId as string),
    enabled: !!sketchId,
    staleTime: 30_000
  })

  const events = useMemo(
    () => (timeline ? visibleEvents(timeline, includeRecords) : []),
    [timeline, includeRecords]
  )
  const bounds = useMemo(
    () => eventsBounds(events) ?? timeline?.bounds ?? null,
    [events, timeline]
  )
  const scale = useMemo(() => (bounds ? buildTimeScale(bounds) : null), [bounds])

  const lanes = useMemo(() => {
    if (!timeline) return []
    const byLane = new Map<string, TimelineEvent[]>()
    events.forEach((event) => {
      const list = byLane.get(event.lane_id) ?? []
      list.push(event)
      byLane.set(event.lane_id, list)
    })
    return timeline.lanes
      .filter((lane) => byLane.has(lane.id))
      .map((lane) => ({ lane, events: byLane.get(lane.id) ?? [] }))
  }, [timeline, events])

  const selectedEvent = useMemo(
    () => events.find((e) => e.id === focusedEventId) ?? null,
    [events, focusedEventId]
  )

  const focusEvent = useCallback(
    (event: TimelineEvent) => {
      setFocusedEventId(event.id)
      focusEntities({
        sketchId,
        nodeIds: event.entity_ids,
        edgeIds: event.edge_ids,
        focusNodeId: event.focus_node_id,
        inspectorTab: 'history',
        depth: 1
      })
    },
    [setFocusedEventId, sketchId]
  )

  const stepEvent = useCallback(
    (delta: number) => {
      if (events.length === 0) return
      const currentIndex = events.findIndex((e) => e.id === focusedEventId)
      const nextIndex =
        currentIndex === -1
          ? delta > 0
            ? 0
            : events.length - 1
          : Math.min(events.length - 1, Math.max(0, currentIndex + delta))
      focusEvent(events[nextIndex])
    },
    [events, focusedEventId, focusEvent]
  )

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (briefingOpen || isTypingTarget(e.target)) return
      if (matchesShortcut(e, SHORTCUTS.timelinePrevious.spec, isMac)) {
        e.preventDefault()
        stepEvent(-1)
      } else if (matchesShortcut(e, SHORTCUTS.timelineNext.spec, isMac)) {
        e.preventDefault()
        stepEvent(1)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [stepEvent, briefingOpen])

  const applyBrush = useCallback(
    (startIso: string, endIso: string) => {
      if (!timeline || !sketchId) return
      const [start, end] = startIso <= endIso ? [startIso, endIso] : [endIso, startIso]
      const brush = computeTemporalBrush(
        timeline,
        start,
        end,
        graphEdges.map((e) => ({ id: e.id, source: e.source, target: e.target }))
      )
      setTemporalBrush(sketchId, brush)
    },
    [timeline, sketchId, graphEdges, setTemporalBrush]
  )

  const axisFraction = (clientX: number): number => {
    const rect = axisRef.current?.getBoundingClientRect()
    if (!rect || rect.width === 0) return 0
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
  }

  const onAxisPointerDown = (e: React.PointerEvent) => {
    if (!scale) return
    ;(e.target as HTMLElement).setPointerCapture?.(e.pointerId)
    const f = axisFraction(e.clientX)
    setDrag({ start: f, current: f })
  }
  const onAxisPointerMove = (e: React.PointerEvent) => {
    if (!drag) return
    setDrag({ ...drag, current: axisFraction(e.clientX) })
  }
  const onAxisPointerUp = (e: React.PointerEvent) => {
    if (!drag || !scale) return
    const end = axisFraction(e.clientX)
    const width = Math.abs(end - drag.start)
    setDrag(null)
    if (width < 0.004) return
    applyBrush(scale.dateAt(drag.start), scale.dateAt(end))
  }

  const brushOverlay = useMemo(() => {
    if (!scale) return null
    if (drag) {
      const left = Math.min(drag.start, drag.current)
      const width = Math.abs(drag.current - drag.start)
      return { left: `${left * 100}%`, width: `${width * 100}%` }
    }
    if (temporalBrush) {
      const left = scale.fraction(temporalBrush.start)
      const width = Math.max(0.004, scale.fraction(temporalBrush.end) - left)
      return { left: `${left * 100}%`, width: `${width * 100}%` }
    }
    return null
  }, [drag, scale, temporalBrush])

  if (!sketchId) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-sm text-muted-foreground">
        Open a sketch to see its timeline.
      </div>
    )
  }
  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-sm text-muted-foreground">
        Building timeline…
      </div>
    )
  }
  if (isError || !timeline) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-sm text-muted-foreground">
        <span>Timeline unavailable.</span>
        <Button size="sm" variant="outline" onClick={() => refetch()}>
          Retry
        </Button>
      </div>
    )
  }

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-background">
      {/* Header */}
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-2">
        <CalendarRange className="h-4 w-4 text-muted-foreground" />
        <span className="text-sm font-medium">Timeline</span>
        <span className="text-xs text-muted-foreground">
          {events.length} events · {timeline.counts.highlights} highlights
        </span>
        <div className="ml-auto flex items-center gap-1">
          <label className="mr-1 flex items-center gap-1 text-xs text-muted-foreground">
            <input
              type="checkbox"
              checked={includeRecords}
              onChange={(e) => setIncludeRecords(e.target.checked)}
              className="h-3.5 w-3.5"
            />
            Collection records
          </label>
          <Button
            size="sm"
            variant={view === 'lanes' ? 'secondary' : 'ghost'}
            className="h-7 px-2 text-xs"
            onClick={() => setView('lanes')}
            title="Swimlane view"
          >
            <Rows3 className="h-3.5 w-3.5" />
          </Button>
          <Button
            size="sm"
            variant={view === 'list' ? 'secondary' : 'ghost'}
            className="h-7 px-2 text-xs"
            onClick={() => setView('list')}
            title="Chronological list"
          >
            <List className="h-3.5 w-3.5" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs"
            onClick={() => openBriefing(0)}
            disabled={timeline.highlights.length === 0}
            title="Briefing mode"
          >
            <Presentation className="mr-1 h-3.5 w-3.5" /> Briefing
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-7 w-7 px-0"
            onClick={() => refetch()}
            title="Refresh timeline"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', isFetching && 'animate-spin')} />
          </Button>
        </div>
      </div>

      {/* Brush axis */}
      {scale && (
        <div className="shrink-0 border-b px-3 pb-1 pt-2">
          <div
            ref={axisRef}
            className="relative h-10 cursor-crosshair select-none touch-none"
            onPointerDown={onAxisPointerDown}
            onPointerMove={onAxisPointerMove}
            onPointerUp={onAxisPointerUp}
            title="Drag to brush a time window — the graph dims to that era"
          >
            <div className="absolute inset-x-0 top-4 h-px bg-border" />
            {scale.yearTicks.map((tick) => (
              <div
                key={tick.year}
                className="absolute top-0 -translate-x-1/2 text-center"
                style={{ left: `${tick.fraction * 100}%` }}
              >
                <div className="mx-auto h-2 w-px bg-muted-foreground/50" />
                <div className="text-[10px] text-muted-foreground">{tick.year}</div>
              </div>
            ))}
            {events.map((event) => (
              <div
                key={event.id}
                className="absolute top-[15px] h-2 w-[3px] rounded-full"
                style={{
                  left: `${scale.fraction(event.start) * 100}%`,
                  backgroundColor: kindColor(event.kind),
                  opacity: event.id === focusedEventId ? 1 : 0.55
                }}
              />
            ))}
            {brushOverlay && (
              <div
                className="absolute top-1 h-8 rounded border border-primary/60 bg-primary/15"
                style={brushOverlay}
              />
            )}
          </div>
          <div className="flex items-center gap-2 pb-1 text-[11px] text-muted-foreground">
            {temporalBrush ? (
              <>
                <span>
                  Brushed <span className="font-medium text-foreground">{temporalBrush.label}</span>{' '}
                  · {temporalBrush.nodeIds.length} entities active
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-5 px-1 text-[11px]"
                  onClick={() => setTemporalBrush(sketchId, null)}
                >
                  <X className="mr-0.5 h-3 w-3" /> Clear
                </Button>
              </>
            ) : (
              <span>Drag on the axis to brush an era · [ ] step events</span>
            )}
            <span className="ml-auto flex items-center gap-1">
              <Button size="sm" variant="ghost" className="h-5 w-5 px-0" onClick={() => stepEvent(-1)} title="Previous event ( [ )">
                <ChevronLeft className="h-3.5 w-3.5" />
              </Button>
              <Button size="sm" variant="ghost" className="h-5 w-5 px-0" onClick={() => stepEvent(1)} title="Next event ( ] )">
                <ChevronRight className="h-3.5 w-3.5" />
              </Button>
            </span>
          </div>
        </div>
      )}

      {/* Swimlanes / list */}
      <div className="min-h-0 flex-1 overflow-y-auto">
        {events.length === 0 ? (
          <div className="flex h-full items-center justify-center p-6 text-center text-sm text-muted-foreground">
            No dated events yet. Run enrichers that surface dated records
            (court cases, licenses, addresses) to build the timeline.
          </div>
        ) : view === 'lanes' && scale ? (
          <div className="py-1">
            {lanes.map(({ lane, events: laneEvents }) => (
              <div key={lane.id} className="flex items-stretch border-b border-border/40">
                <button
                  className="w-40 shrink-0 truncate px-3 py-2 text-left"
                  title={`${lane.label}${lane.role ? ` — ${lane.role.replace(/_/g, ' ')}` : ''}`}
                  onClick={() =>
                    focusEntities({
                      sketchId,
                      nodeIds: [lane.node_id],
                      inspectorTab: 'history'
                    })
                  }
                >
                  <span className="block truncate text-xs font-medium">{lane.label}</span>
                  <span className="block truncate text-[10px] text-muted-foreground">
                    {lane.role ? lane.role.replace(/_/g, ' ') : lane.type} · {lane.event_count}
                  </span>
                </button>
                <div className="relative min-h-[36px] flex-1">
                  <div className="absolute inset-x-0 top-1/2 h-px bg-border/60" />
                  {laneEvents.map((event) => {
                    const left = scale.fraction(event.start)
                    const width = Math.max(0.006, scale.fraction(event.end) - left)
                    const selected = event.id === focusedEventId
                    return (
                      <button
                        key={event.id}
                        className={cn(
                          'absolute top-1/2 -translate-y-1/2 rounded-full border',
                          selected
                            ? 'z-10 h-3.5 border-foreground ring-2 ring-primary/50'
                            : 'h-2.5 border-background hover:z-10 hover:h-3.5'
                        )}
                        style={{
                          left: `${left * 100}%`,
                          width: event.precision === 'day' ? undefined : `${width * 100}%`,
                          minWidth: 10,
                          backgroundColor: kindColor(event.kind)
                        }}
                        title={`${event.date} — ${event.title}`}
                        onClick={() => focusEvent(event)}
                      />
                    )
                  })}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="py-1">
            {events.map((event) => (
              <button
                key={event.id}
                className={cn(
                  'flex w-full items-baseline gap-2 px-3 py-1.5 text-left hover:bg-muted/50',
                  event.id === focusedEventId && 'bg-muted'
                )}
                onClick={() => focusEvent(event)}
              >
                <span
                  className="mt-0.5 h-2 w-2 shrink-0 rounded-full"
                  style={{ backgroundColor: kindColor(event.kind) }}
                />
                <span className="w-24 shrink-0 text-xs text-muted-foreground">
                  {event.date}
                </span>
                <span className="min-w-0 flex-1 truncate text-xs">{event.title}</span>
                <span className="shrink-0 text-[10px] text-muted-foreground">
                  {event.lane_label}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Selected event detail */}
      {selectedEvent && (
        <div className="max-h-36 shrink-0 overflow-y-auto border-t bg-card/60 px-3 py-2">
          <div className="flex items-baseline gap-2">
            <span
              className="h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: kindColor(selectedEvent.kind) }}
            />
            <span className="text-xs font-medium">{selectedEvent.title}</span>
            <span className="text-[11px] text-muted-foreground">
              {formatDateLabel(selectedEvent.start)}
              {selectedEvent.end !== selectedEvent.start &&
                ` – ${formatDateLabel(selectedEvent.end)}`}{' '}
              ({selectedEvent.precision})
            </span>
            {selectedEvent.source && (
              <span className="text-[11px] text-muted-foreground">
                · {selectedEvent.source}
              </span>
            )}
          </div>
          {selectedEvent.who && (
            <p className="mt-1 text-xs text-muted-foreground">
              <span className="font-medium text-foreground">Who:</span> {selectedEvent.who}
            </p>
          )}
          <p className="mt-0.5 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Why it matters:</span>{' '}
            {selectedEvent.why}
          </p>
          {selectedEvent.evidence.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {selectedEvent.evidence.map((ev) => (
                <button
                  key={ev.node_uuid}
                  className="rounded-full border px-2 py-0.5 text-[11px] hover:bg-muted"
                  title="Focus evidence"
                  onClick={() =>
                    focusEntities({
                      sketchId,
                      nodeIds: [ev.node_id, ...selectedEvent.entity_ids],
                      edgeIds: selectedEvent.edge_ids,
                      focusNodeId: ev.node_id,
                      inspectorTab: 'evidence'
                    })
                  }
                >
                  {ev.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
