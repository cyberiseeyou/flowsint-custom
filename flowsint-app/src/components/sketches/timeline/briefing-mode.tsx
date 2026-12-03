import { useCallback, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams } from '@tanstack/react-router'
import { ChevronLeft, ChevronRight, ExternalLink, X } from 'lucide-react'
import { timelineService } from '@/api/timeline-service'
import { useCoordinationStore } from '@/stores/coordination-store'
import { focusEntities } from '@/lib/entity-focus'
import { openPanel } from '@/components/sketches/workspace/workspace-actions'
import { Button } from '@/components/ui/button'
import { formatDateLabel } from './timeline-utils'

/**
 * Briefing mode (Wave 3 F3, i2 pattern at v1 scale): step
 * through timeline highlights one card at a time — who, their
 * role/stated relationship, why it matters, and the evidence —
 * while the graph behind focuses each highlight's entities.
 * Arrow keys / Space step, Escape closes.
 */
export const BriefingMode = () => {
  const params = useParams({ strict: false }) as { id?: string }
  const sketchId = params.id
  const briefingOpen = useCoordinationStore((s) => s.briefingOpen)
  const briefingIndex = useCoordinationStore((s) => s.briefingIndex)
  const setBriefingIndex = useCoordinationStore((s) => s.setBriefingIndex)
  const closeBriefing = useCoordinationStore((s) => s.closeBriefing)

  const { data: timeline } = useQuery({
    queryKey: ['timeline', sketchId],
    queryFn: () => timelineService.getTimeline(sketchId as string),
    enabled: !!sketchId && briefingOpen,
    staleTime: 30_000
  })

  const highlights = timeline?.highlights ?? []
  const index = Math.min(briefingIndex, Math.max(0, highlights.length - 1))
  const highlight = highlights[index]

  const step = useCallback(
    (delta: number) => {
      if (highlights.length === 0) return
      setBriefingIndex(
        Math.min(highlights.length - 1, Math.max(0, index + delta))
      )
    },
    [highlights.length, index, setBriefingIndex]
  )

  // Focus the graph on the current highlight's entities.
  useEffect(() => {
    if (!briefingOpen || !highlight) return
    openPanel('graph')
    focusEntities({
      sketchId,
      nodeIds: highlight.entity_ids,
      edgeIds: highlight.edge_ids,
      focusNodeId: highlight.focus_node_id,
      inspectorTab: 'evidence',
      depth: 1,
      openPanels: false
    })
  }, [briefingOpen, highlight?.id, sketchId]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!briefingOpen) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        closeBriefing()
      } else if (e.key === 'ArrowRight' || e.key === 'PageDown' || e.key === ' ') {
        e.preventDefault()
        step(1)
      } else if (e.key === 'ArrowLeft' || e.key === 'PageUp') {
        e.preventDefault()
        step(-1)
      } else if (e.key === 'Home') {
        e.preventDefault()
        setBriefingIndex(0)
      } else if (e.key === 'End') {
        e.preventDefault()
        setBriefingIndex(Math.max(0, highlights.length - 1))
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [briefingOpen, step, closeBriefing, setBriefingIndex, highlights.length])

  if (!briefingOpen) return null

  return (
    <div className="absolute inset-0 z-50 flex items-end justify-center bg-background/35 p-4 backdrop-blur-[1px] sm:items-center">
      <div className="w-full max-w-2xl rounded-xl border bg-card shadow-2xl">
        {/* Header */}
        <div className="flex items-center gap-2 border-b px-4 py-2.5">
          <span className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Briefing
          </span>
          <span className="text-xs text-muted-foreground">
            {highlights.length === 0 ? '0 / 0' : `${index + 1} / ${highlights.length}`}
          </span>
          <div className="ml-auto flex items-center gap-1">
            <Button
              size="sm"
              variant="ghost"
              className="h-7 w-7 px-0"
              onClick={() => step(-1)}
              disabled={index <= 0}
              title="Previous highlight (←)"
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="h-7 w-7 px-0"
              onClick={() => step(1)}
              disabled={index >= highlights.length - 1}
              title="Next highlight (→)"
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="h-7 w-7 px-0"
              onClick={closeBriefing}
              title="Close briefing (Esc)"
            >
              <X className="h-4 w-4" />
            </Button>
          </div>
        </div>

        {highlight ? (
          <div className="space-y-3 px-5 py-4">
            <div>
              <div className="text-xs text-muted-foreground">
                {formatDateLabel(highlight.start)}
                {highlight.end !== highlight.start &&
                  ` – ${formatDateLabel(highlight.end)}`}
                {highlight.source && ` · ${highlight.source}`}
              </div>
              <h2 className="mt-1 text-xl font-semibold leading-snug">
                {highlight.title}
              </h2>
            </div>

            {highlight.who && (
              <div>
                <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                  Who
                </div>
                <p className="mt-0.5 text-sm">{highlight.who}</p>
                {highlight.relationship && (
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {highlight.relationship}
                  </p>
                )}
              </div>
            )}

            <div>
              <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                Why it matters
              </div>
              <p className="mt-0.5 text-sm text-muted-foreground">{highlight.why}</p>
            </div>

            <p className="text-sm text-muted-foreground">{highlight.event}</p>

            {highlight.evidence.length > 0 && (
              <div>
                <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                  Evidence
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {highlight.evidence.map((ev) => (
                    <span key={ev.node_uuid} className="inline-flex items-center gap-1">
                      <button
                        className="rounded-full border px-2.5 py-1 text-xs hover:bg-muted"
                        title="Focus this evidence on the graph"
                        onClick={() =>
                          focusEntities({
                            sketchId,
                            nodeIds: [ev.node_id, ...highlight.entity_ids],
                            edgeIds: highlight.edge_ids,
                            focusNodeId: ev.node_id,
                            inspectorTab: 'evidence',
                            openPanels: false
                          })
                        }
                      >
                        {ev.label}
                        {ev.source && (
                          <span className="text-muted-foreground"> · {ev.source}</span>
                        )}
                      </button>
                      {ev.url && (
                        <a
                          href={ev.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-muted-foreground hover:text-foreground"
                          title="Open source record"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </a>
                      )}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* Progress dots */}
            <div className="flex flex-wrap gap-1 pt-1">
              {highlights.map((h, i) => (
                <button
                  key={h.id}
                  className={
                    i === index
                      ? 'h-2 w-6 rounded-full bg-primary'
                      : 'h-2 w-2 rounded-full bg-muted-foreground/30 hover:bg-muted-foreground/60'
                  }
                  title={`${h.date} — ${h.title}`}
                  onClick={() => setBriefingIndex(i)}
                />
              ))}
            </div>
          </div>
        ) : (
          <div className="px-5 py-8 text-center text-sm text-muted-foreground">
            No briefing highlights yet. Highlights come from dated
            records — births, marriages, dissolutions, and court
            filings involving the subject.
          </div>
        )}
      </div>
    </div>
  )
}
