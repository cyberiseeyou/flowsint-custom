import { memo } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Check, GitMerge, RotateCcw, X } from 'lucide-react'
import { ExcludeWrongPersonButton } from '../exclude-wrong-person'
import { AgeBadge } from './triage-mode'
import { SectionTitle, identifierText } from './review-shared'
import { LOW_CONFIDENCE_THRESHOLD, lowConfidenceCandidates } from './review-keyboard'
import type { MergeCandidate } from '@/api/investigation-records-service'
import { executionWarnings } from './merge-candidate-warnings'

/** Merge candidates section: approve/reject/retry + batch dismiss. */

export const CandidateCard = memo(
  ({
    candidate,
    busy,
    canEdit,
    sketchId,
    onDecide,
    onRetry,
    onExcluded
  }: {
    candidate: MergeCandidate
    busy: boolean
    canEdit: boolean
    sketchId: string | null
    onDecide: (id: string, approve: boolean) => void
    onRetry: (id: string) => void
    onExcluded: () => void
  }) => {
    const failed = candidate.status === 'failed' || candidate.status === 'partial_failure'
    const warnings = executionWarnings(candidate)
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">
            {candidate.node_a_label ?? 'Unknown'} ↔ {candidate.node_b_label ?? 'Unknown'}
          </p>
          {candidate.confidence != null && (
            <Badge variant="outline" className="text-[10px] px-1.5 py-0 shrink-0">
              {Math.round(candidate.confidence * 100)}%
            </Badge>
          )}
          <AgeBadge firstSeenAt={candidate.first_seen_at ?? candidate.created_at} />
        </div>
        {candidate.matching_identifiers.length > 0 && (
          <div className="text-[11px] leading-relaxed">
            <span className="text-muted-foreground">Matching: </span>
            {candidate.matching_identifiers.map(identifierText).join(' · ')}
          </div>
        )}
        {candidate.conflicting_identifiers.length > 0 && (
          <div className="text-[11px] leading-relaxed text-destructive">
            <span>Conflicting: </span>
            {candidate.conflicting_identifiers.map(identifierText).join(' · ')}
          </div>
        )}
        {candidate.reasons.length > 0 && (
          <p className="text-[11px] text-muted-foreground leading-relaxed">
            {candidate.reasons.join(' ')}
          </p>
        )}
        {failed && (
          <p className="text-[11px] text-destructive">
            Execution {candidate.status.replace('_', ' ')} — retry re-runs the merge.
          </p>
        )}
        {warnings.length > 0 && (
          <ul className="list-disc pl-4 space-y-0.5">
            {warnings.map((warning, index) => (
              <li key={index} className="text-[11px] text-destructive leading-relaxed">
                {warning}
              </li>
            ))}
          </ul>
        )}
        {canEdit && candidate.status === 'proposed' && (
          <div className="flex gap-2 pt-1">
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDecide(candidate.id, true)}
            >
              <Check className="h-3 w-3 mr-1" /> Approve merge
            </Button>
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDecide(candidate.id, false)}
            >
              <X className="h-3 w-3 mr-1" /> Reject
            </Button>
          </div>
        )}
        {canEdit && failed && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onRetry(candidate.id)}
          >
            <RotateCcw className="h-3 w-3 mr-1" /> Retry merge
          </Button>
        )}
        {canEdit && sketchId && candidate.status === 'proposed' && (
          <div className="flex flex-wrap gap-1.5 pt-1">
            <ExcludeWrongPersonButton
              sketchId={sketchId}
              nodeId={candidate.node_a_uuid}
              personLabel={candidate.node_a_label ?? 'Person A'}
              onExcluded={onExcluded}
              compact
            />
            <ExcludeWrongPersonButton
              sketchId={sketchId}
              nodeId={candidate.node_b_uuid}
              personLabel={candidate.node_b_label ?? 'Person B'}
              onExcluded={onExcluded}
              compact
            />
          </div>
        )}
      </div>
    )
  }
)

export const MergeCandidatesSection = memo(function MergeCandidatesSection({
  candidates,
  busy,
  canEdit,
  sketchId,
  focusedKey,
  onDecide,
  onRetry,
  onExcluded,
  onBatchDismissLowConfidence
}: {
  candidates: MergeCandidate[]
  busy: boolean
  canEdit: boolean
  sketchId: string | null
  focusedKey: string | null
  onDecide: (id: string, approve: boolean) => void
  onRetry: (id: string) => void
  onExcluded: () => void
  onBatchDismissLowConfidence: (ids: string[]) => void
}) {
  const low = lowConfidenceCandidates(candidates)
  return (
    <>
      <SectionTitle
        id="review-merges"
        icon={<GitMerge className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Merge candidates"
        count={candidates.length}
        action={
          canEdit && low.length > 0 ? (
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={busy}
              title={`Reject every proposed candidate below ${Math.round(LOW_CONFIDENCE_THRESHOLD * 100)}% confidence`}
              onClick={() => onBatchDismissLowConfidence(low.map((c) => c.id))}
            >
              <X className="h-3 w-3 mr-1" /> Dismiss {low.length} low-confidence
            </Button>
          ) : undefined
        }
      />
      {candidates.length === 0 && (
        <p className="text-[11px] text-muted-foreground">No candidates awaiting a decision.</p>
      )}
      {candidates.map((c) => (
        <div
          key={c.id}
          id={`review-item-merge:${c.id}`}
          className={focusedKey === `merge:${c.id}` ? 'rounded-lg ring-2 ring-primary' : undefined}
        >
          <CandidateCard
            candidate={c}
            busy={busy}
            canEdit={canEdit}
            sketchId={sketchId}
            onDecide={onDecide}
            onRetry={onRetry}
            onExcluded={onExcluded}
          />
        </div>
      ))}
    </>
  )
})
