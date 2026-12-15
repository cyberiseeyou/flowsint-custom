import { memo } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  AlertTriangle,
  Check,
  GitMerge,
  Loader2,
  Play,
  Sparkles,
  Split
} from 'lucide-react'
import { AgeBadge } from './triage-mode'
import { SectionTitle, contradictionKey } from './review-shared'
import type {
  Contradiction,
  ContradictionAiReview
} from '@/api/investigation-records-service'

/** Contradictions section: AI review + investigator resolution. */

const VERDICT_LABELS: Record<ContradictionAiReview['verdict'], string> = {
  accept_value: 'Accept value',
  ambiguous: 'Ambiguous',
  same_person: 'Same person',
  different_people: 'Different people'
}

export const ContradictionCard = memo(
  ({
    contradiction,
    reviewBusy,
    actionBusy,
    reviewAllBusy,
    canEdit,
    onAiReview,
    onResolve,
    onRunEnricher
  }: {
    contradiction: Contradiction
    reviewBusy: boolean
    actionBusy: boolean
    reviewAllBusy: boolean
    canEdit: boolean
    onAiReview: (c: Contradiction) => void
    onResolve: (
      c: Contradiction,
      action: 'accept_value' | 'propose_merge' | 'mark_distinct',
      value?: string
    ) => void
    onRunEnricher: (c: Contradiction) => void
  }) => {
    const c = contradiction
    const review = c.ai_review ?? null
    // Backend: resolution object + resolved boolean (false again if a
    // later enrichment overwrote the accepted value).
    const resolved = c.resolved === false ? null : (c.resolution ?? null)
    const key = contradictionKey(c)
    const busy = reviewBusy || actionBusy || reviewAllBusy
    const recommendedValue =
      review?.verdict === 'accept_value' ? review.recommended_value : null
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          {c.kind === 'conflicting_values' ? (
            <p className="text-sm font-medium">{c.property} conflicts</p>
          ) : (
            <p className="text-sm font-medium">
              {c.node_a_label} vs {c.node_b_label}
            </p>
          )}
          {resolved && (
            <Badge
              variant="outline"
              className="text-[10px] px-1.5 py-0 shrink-0 bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/30"
            >
              <Check className="h-3 w-3 mr-1" /> Resolved
            </Badge>
          )}
          <AgeBadge firstSeenAt={c.first_seen_at ?? null} />
        </div>
        {c.kind === 'conflicting_values' ? (
          (c.values ?? []).map((v) => {
            const isRecommended = recommendedValue != null && v.value === recommendedValue
            return (
              <p
                key={v.value}
                className={`text-[11px] leading-relaxed ${
                  isRecommended
                    ? 'rounded bg-emerald-500/10 px-1.5 py-0.5 font-medium'
                    : 'text-muted-foreground'
                }`}
              >
                {v.value} — {v.sources.join(', ')}
                {isRecommended && (
                  <Badge
                    variant="outline"
                    className="ml-1.5 text-[10px] px-1.5 py-0 bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/30"
                  >
                    recommended
                  </Badge>
                )}
              </p>
            )
          })
        ) : (
          <p className="text-[11px] text-muted-foreground">
            Share {(c.shared_identifiers ?? []).map((x) => `${x.type} ${x.label}`).join(', ')}
            {c.birth_conflict ? ' · birth dates conflict' : ''}
            {c.name_conflict ? ' · names conflict' : ''}
          </p>
        )}
        {resolved && (
          <p className="text-[11px] text-muted-foreground leading-relaxed">
            Resolved · {resolved.action.split('_').join(' ')}
            {resolved.value ? `: ${resolved.value}` : ''}
          </p>
        )}
        {review && (
          <div className="rounded-md bg-muted/50 p-2 space-y-1">
            <div className="flex items-center gap-1.5">
              <Sparkles className="h-3 w-3 text-muted-foreground" />
              <span className="text-[11px] font-medium">
                AI verdict: {VERDICT_LABELS[review.verdict]}
              </span>
              <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                {Math.round(review.confidence * 100)}%
              </Badge>
            </div>
            {review.reasoning && (
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                {review.reasoning}
              </p>
            )}
            {review.note && (
              <p className="text-[11px] text-muted-foreground leading-relaxed">{review.note}</p>
            )}
            {(review.model || review.reviewed_at) && (
              <p className="text-[10px] text-muted-foreground/70">
                {[review.model, review.reviewed_at].filter(Boolean).join(' · ')}
              </p>
            )}
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={!canEdit || busy || !key}
            onClick={() => onAiReview(c)}
          >
            {reviewBusy ? (
              <Loader2 className="h-3 w-3 mr-1 animate-spin" />
            ) : (
              <Sparkles className="h-3 w-3 mr-1" />
            )}
            AI review
          </Button>
          {canEdit && review && !resolved && review.recommended_action === 'accept_value' && (
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy || !review.recommended_value}
              onClick={() => onResolve(c, 'accept_value', review.recommended_value ?? undefined)}
            >
              {actionBusy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <Check className="h-3 w-3 mr-1" />
              )}
              Accept recommended value
            </Button>
          )}
          {canEdit && review && !resolved && review.recommended_action === 'propose_merge' && (
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onResolve(c, 'propose_merge')}
            >
              {actionBusy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <GitMerge className="h-3 w-3 mr-1" />
              )}
              Propose merge
            </Button>
          )}
          {canEdit && review && !resolved && review.recommended_action === 'mark_distinct' && (
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onResolve(c, 'mark_distinct')}
            >
              {actionBusy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <Split className="h-3 w-3 mr-1" />
              )}
              Mark distinct
            </Button>
          )}
          {canEdit &&
            review &&
            !resolved &&
            review.recommended_action === 'run_enricher' &&
            review.suggested_enricher && (
              <Button
                size="sm"
                className="h-7 text-xs"
                disabled={busy}
                onClick={() => onRunEnricher(c)}
              >
                {actionBusy ? (
                  <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                ) : (
                  <Play className="h-3 w-3 mr-1" />
                )}
                Run {review.suggested_enricher}
              </Button>
            )}
        </div>
      </div>
    )
  }
)

export const ContradictionsSection = memo(function ContradictionsSection({
  contradictions,
  busy,
  busyReviews,
  busyContradictionActions,
  reviewAllBusy,
  canEdit,
  focusedKey,
  onReviewAll,
  onAiReview,
  onResolve,
  onRunEnricher
}: {
  contradictions: Contradiction[]
  busy: boolean
  busyReviews: Record<string, boolean>
  busyContradictionActions: Record<string, boolean>
  reviewAllBusy: boolean
  canEdit: boolean
  focusedKey: string | null
  onReviewAll: () => void
  onAiReview: (c: Contradiction) => void
  onResolve: (
    c: Contradiction,
    action: 'accept_value' | 'propose_merge' | 'mark_distinct',
    value?: string
  ) => void
  onRunEnricher: (c: Contradiction) => void
}) {
  return (
    <>
      <SectionTitle
        id="review-contradictions"
        icon={<AlertTriangle className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Contradictions"
        count={contradictions.length}
        action={
          contradictions.length > 0 ? (
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={!canEdit || reviewAllBusy}
              onClick={onReviewAll}
            >
              {reviewAllBusy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <Sparkles className="h-3 w-3 mr-1" />
              )}
              Review all (AI)
            </Button>
          ) : undefined
        }
      />
      {contradictions.map((c, i) => {
        const key = contradictionKey(c) ?? `contradiction-${i}`
        return (
          <div
            key={key}
            id={`review-item-contradiction:${key}`}
            className={
              focusedKey === `contradiction:${key}` ? 'rounded-lg ring-2 ring-primary' : undefined
            }
          >
            <ContradictionCard
              contradiction={c}
              reviewBusy={!!busyReviews[key]}
              actionBusy={busy || !!busyContradictionActions[key]}
              reviewAllBusy={reviewAllBusy}
              canEdit={canEdit}
              onAiReview={onAiReview}
              onResolve={onResolve}
              onRunEnricher={onRunEnricher}
            />
          </div>
        )
      })}
      {contradictions.length === 0 && (
        <p className="text-[11px] text-muted-foreground">No contradictions detected.</p>
      )}
    </>
  )
})
