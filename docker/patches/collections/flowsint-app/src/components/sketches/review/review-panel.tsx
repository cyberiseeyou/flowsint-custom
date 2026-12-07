import { memo, useCallback, useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { toast } from 'sonner'
import {
  AlertTriangle,
  Check,
  Eye,
  EyeOff,
  GitMerge,
  Keyboard,
  Link2,
  ListChecks,
  Loader2,
  MessageSquare,
  Play,
  RefreshCw,
  RotateCcw,
  Share2,
  Sparkles,
  Split,
  Star,
  UserPlus,
  X
} from 'lucide-react'
import { useCollectionStore } from '@/stores/collection-store'
import { useLayoutStore } from '@/stores/layout-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePermissions } from '@/hooks/use-can'
import { enricherService } from '@/api/enricher-service'
import { sketchService } from '@/api/sketch-service'
import { ExcludeWrongPersonButton } from '../exclude-wrong-person'
import { AgeBadge, TriageMode } from './triage-mode'
import {
  investigationRecordsService,
  type Contradiction,
  type ContradictionAiReview,
  type EnrichmentJob,
  type IdentifierEvidence,
  type MergeCandidate,
  type NextStep,
  type RelationshipSuggestion,
  type ReviewQueue,
  type SharedIdentifierItem
} from '@/api/investigation-records-service'

const identifierText = (entry: IdentifierEvidence): string => {
  if (entry.shared && entry.shared.length > 0) {
    return `${entry.field}: ${entry.shared.map(String).join(', ')}`
  }
  return `${entry.field}: ${String(entry.a ?? '?')} vs ${String(entry.b ?? '?')}`
}

const SectionTitle = ({
  icon,
  title,
  count,
  id,
  action
}: {
  icon: React.ReactNode
  title: string
  count: number
  id?: string
  action?: React.ReactNode
}) => (
  <div id={id} className="flex items-center gap-1.5 pt-3 pb-1 scroll-mt-2">
    {icon}
    <span className="text-xs font-medium">{title}</span>
    <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
      {count}
    </Badge>
    {action && <span className="ml-auto">{action}</span>}
  </div>
)

const CandidateCard = memo(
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

const JobRow = memo(
  ({
    job,
    busy,
    busyPrerequisite,
    canEdit,
    executedPairs,
    onRetry,
    onRunPrerequisite
  }: {
    job: EnrichmentJob
    busy: boolean
    busyPrerequisite: string | null
    canEdit: boolean
    /** `${enricher}|${targetUuid}` pairs with any execution record. */
    executedPairs: Set<string>
    onRetry: (id: string) => void
    onRunPrerequisite: (job: EnrichmentJob, enricher: string) => void
  }) => {
    const incomplete = job.status === 'incomplete'
    const variant =
      job.status === 'succeeded'
        ? 'secondary'
        : job.status === 'failed'
          ? 'destructive'
          : 'outline'
    const changes =
      job.nodes_before != null && job.nodes_after != null
        ? ` · +${job.nodes_after - job.nodes_before} nodes, +${(job.edges_after ?? 0) - (job.edges_before ?? 0)} edges`
        : ''
    const outcome = job.outcome ?? null
    const prerequisites = outcome?.suggested_prerequisites ?? []
    return (
      <div className="rounded-lg border bg-card p-3 space-y-1">
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm font-medium truncate">{job.enricher_name}</p>
          <Badge
            variant={variant}
            className={`text-[10px] px-1.5 py-0 shrink-0 ${
              incomplete
                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/30'
                : ''
            }`}
          >
            {job.status}
          </Badge>
        </div>
        <p className="text-[11px] text-muted-foreground leading-relaxed">
          {(job.target_labels ?? []).filter(Boolean).join(', ') || 'graph'}
          {job.records_returned != null && ` · ${job.records_returned} records`}
          {changes}
        </p>
        {incomplete && outcome && (
          <div className="space-y-1.5">
            {outcome.reason && (
              <p className="text-[11px] leading-relaxed">{outcome.reason}</p>
            )}
            {(outcome.sources_unchecked ?? []).length > 0 && (
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                Not checked: {(outcome.sources_unchecked ?? []).join(', ')}
              </p>
            )}
            {prerequisites.length > 0 && (
              <>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  Suggested next tools: {prerequisites.join(', ')}. This
                  pair is settled and will not re-run — suggested tools
                  run once, on their own merits.
                </p>
                {canEdit && (
                  <div className="flex flex-wrap gap-2">
                    {prerequisites.map((enricher) => {
                      const alreadyExecuted = (job.target_node_uuids ?? []).some(
                        (uuid) => executedPairs.has(`${enricher}|${uuid}`)
                      )
                      return (
                        <Button
                          key={enricher}
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          disabled={
                            busy || busyPrerequisite !== null || alreadyExecuted
                          }
                          title={
                            alreadyExecuted
                              ? 'Already executed on this target — executed pairs never re-run.'
                              : undefined
                          }
                          onClick={() => onRunPrerequisite(job, enricher)}
                        >
                          {busyPrerequisite === enricher ? (
                            <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                          ) : (
                            <Play className="h-3 w-3 mr-1" />
                          )}
                          {alreadyExecuted
                            ? `${enricher} — Executed`
                            : `Run ${enricher}`}
                        </Button>
                      )
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        )}
        {job.error && (
          <p className="text-[11px] text-destructive leading-relaxed break-words">
            {job.error.slice(0, 240)}
          </p>
        )}
        {/* Retry is investigator-only and failed-only (no-rerun rule). */}
        {canEdit && job.status === 'failed' && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onRetry(job.id)}
          >
            <Play className="h-3 w-3 mr-1" /> Retry
          </Button>
        )}
      </div>
    )
  }
)

const PRIORITY_STYLES: Record<number, string> = {
  1: 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/30',
  2: 'bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/30',
  3: 'bg-yellow-500/15 text-yellow-600 dark:text-yellow-400 border-yellow-500/30',
  4: 'bg-blue-500/15 text-blue-600 dark:text-blue-400 border-blue-500/30',
  5: 'bg-muted text-muted-foreground border-border'
}

const NextStepCard = memo(
  ({
    step,
    busy,
    canEdit,
    onLaunch,
    onPromote,
    onRetryJob,
    onOpenReview
  }: {
    step: NextStep
    busy: boolean
    canEdit: boolean
    onLaunch: (step: NextStep) => void
    onPromote: (step: NextStep, role: string) => void
    onRetryJob: (jobId: string) => void
    onOpenReview: (section: 'merges' | 'contradictions') => void
  }) => {
    const action = step.action
    const title =
      step.title ?? step.label ?? step.enricher ?? step.kind.split('_').join(' ')
    const priority = step.priority != null ? Math.min(5, Math.max(1, step.priority)) : null
    const launchEnricher =
      action?.type === 'launch_enricher' ? action.enricher : step.enricher
    const launchNodeId = action?.type === 'launch_enricher' ? action.node_id : step.node_id
    const promoteUuid = action?.type === 'promote' ? action.node_uuid : step.node_uuid
    const retryJobId = action?.type === 'retry_job' ? action.job_id : step.job_id
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">{title}</p>
          {priority != null && (
            <Badge
              variant="outline"
              className={`text-[10px] px-1.5 py-0 shrink-0 ${PRIORITY_STYLES[priority]}`}
            >
              P{priority}
            </Badge>
          )}
          <AgeBadge firstSeenAt={step.first_seen_at ?? null} />
        </div>
        {step.detail && (
          <p className="text-[11px] text-muted-foreground leading-relaxed">{step.detail}</p>
        )}
        {step.phase === 2 && step.link_strength != null && (
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
              <Link2 className="h-3 w-3 mr-1" />
              {step.link_strength} link{step.link_strength === 1 ? '' : 's'} to primary
            </Badge>
            {(step.link_evidence ?? []).map((evidence) => (
              <Badge
                key={evidence}
                variant="outline"
                className="text-[10px] px-1.5 py-0 font-normal"
              >
                {evidence}
              </Badge>
            ))}
          </div>
        )}
        {launchEnricher && launchNodeId && (
          <Button
            size="sm"
            className="h-7 text-xs"
            disabled={!canEdit || busy}
            onClick={() => onLaunch(step)}
          >
            {busy ? (
              <Loader2 className="h-3 w-3 mr-1 animate-spin" />
            ) : (
              <Play className="h-3 w-3 mr-1" />
            )}
            Run {launchEnricher}
          </Button>
        )}
        {action?.type === 'promote' && promoteUuid && (
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={!canEdit || busy}
              onClick={() => onPromote(step, 'family_member')}
            >
              {busy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <UserPlus className="h-3 w-3 mr-1" />
              )}
              Family member
            </Button>
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={!canEdit || busy}
              onClick={() => onPromote(step, 'primary_subject')}
            >
              {busy ? (
                <Loader2 className="h-3 w-3 mr-1 animate-spin" />
              ) : (
                <Star className="h-3 w-3 mr-1" />
              )}
              Primary subject
            </Button>
          </div>
        )}
        {action?.type === 'retry_job' && retryJobId && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={!canEdit || busy}
            onClick={() => onRetryJob(retryJobId)}
          >
            {busy ? (
              <Loader2 className="h-3 w-3 mr-1 animate-spin" />
            ) : (
              <RotateCcw className="h-3 w-3 mr-1" />
            )}
            Retry
          </Button>
        )}
        {action?.type === 'open_review' && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            onClick={() => onOpenReview(action.section)}
          >
            <Eye className="h-3 w-3 mr-1" /> Review
          </Button>
        )}
      </div>
    )
  }
)

const VERDICT_LABELS: Record<ContradictionAiReview['verdict'], string> = {
  accept_value: 'Accept value',
  ambiguous: 'Ambiguous',
  same_person: 'Same person',
  different_people: 'Different people'
}

const contradictionKey = (c: Contradiction): string | null =>
  c.key ??
  (c.kind === 'conflicting_values'
    ? c.node_uuid && c.property
      ? `conflicting_values:${c.node_uuid}:${c.property}`
      : null
    : c.node_a_uuid && c.node_b_uuid
      ? `identity_conflict:${c.node_a_uuid}:${c.node_b_uuid}`
      : null)

const ContradictionCard = memo(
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

const VERDICT_BADGE: Record<string, { label: string; className: string }> = {
  temporal_overlap: {
    label: 'Timelines overlap — review',
    className: 'bg-amber-500/15 text-amber-700 dark:text-amber-400 border-amber-500/40'
  },
  non_overlapping: {
    label: 'No overlap — reuse',
    className: 'bg-muted text-muted-foreground border-border'
  },
  temporal_unknown: {
    label: 'Timing unknown',
    className: 'bg-background text-muted-foreground border-border'
  }
}

const SharedIdentifierCard = memo(
  ({
    item,
    busy,
    canEdit,
    onDismiss,
    onDiscuss,
    onPromote
  }: {
    item: SharedIdentifierItem
    busy: boolean
    canEdit: boolean
    onDismiss: (item: SharedIdentifierItem) => void
    onDiscuss: (item: SharedIdentifierItem) => void
    onPromote: (holderUuid: string, holderLabel: string) => void
  }) => {
    const badge = VERDICT_BADGE[item.verdict] ?? VERDICT_BADGE.temporal_unknown
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">
            {item.identifier.type} {item.identifier.label}
          </p>
          <Badge variant="outline" className={`text-[10px] px-1.5 py-0 shrink-0 ${badge.className}`}>
            {badge.label}
          </Badge>
          <AgeBadge firstSeenAt={item.first_seen_at ?? null} />
        </div>
        <div className="space-y-1">
          {item.holders.map((h) => (
            <div key={h.uuid} className="flex items-center gap-1.5 text-[11px] leading-relaxed">
              <span className="font-medium">{h.label}</span>
              <span className="text-muted-foreground">
                {h.role.replace('_', ' ')}
                {h.holder_kind ? ` · ${h.holder_kind} holder` : ''}
                {h.last_reported ? ` · reported ${h.last_reported}` : ''}
              </span>
              {canEdit &&
                h.temporal_relevance !== 'reference' &&
                h.role !== 'primary_subject' &&
                h.role !== 'family_member' && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-5 px-1.5 text-[10px] ml-auto"
                    disabled={busy}
                    onClick={() => onPromote(h.uuid, h.label)}
                  >
                    <UserPlus className="h-3 w-3 mr-0.5" /> Promote
                  </Button>
                )}
            </div>
          ))}
        </div>
        <p className="text-[11px] text-muted-foreground leading-relaxed">{item.evidence}</p>
        <p className="text-[11px] text-muted-foreground">
          Each person links to this {item.identifier.type.toLowerCase()} node — no direct
          person-to-person edge is proposed.
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onDiscuss(item)}
          >
            <MessageSquare className="h-3 w-3 mr-1" /> Discuss with AI
          </Button>
          {canEdit && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDismiss(item)}
            >
              <EyeOff className="h-3 w-3 mr-1" /> Ignore
            </Button>
          )}
        </div>
      </div>
    )
  }
)

const RELATIONSHIP_LABELS = [
  'ASSOCIATED_WITH',
  'RELATED_TO',
  'SPOUSE_OF',
  'SIBLING_OF',
  'PARENT_OF',
  'CHILD_OF',
  'ROOMMATE_OF'
]

const RelationshipSuggestionCard = memo(
  ({
    suggestion,
    busy,
    canEdit,
    onAccept,
    onDismiss,
    onDiscuss
  }: {
    suggestion: RelationshipSuggestion
    busy: boolean
    canEdit: boolean
    onAccept: (suggestion: RelationshipSuggestion, label: string) => void
    onDismiss: (suggestion: RelationshipSuggestion) => void
    onDiscuss: (suggestion: RelationshipSuggestion) => void
  }) => {
    const [label, setLabel] = useState(suggestion.proposed_label)
    const [customLabel, setCustomLabel] = useState('')
    const effectiveLabel =
      label === 'CUSTOM'
        ? customLabel.trim().toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '')
        : label
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">
            {suggestion.node_a_label} ↔ {suggestion.node_b_label}
          </p>
          <AgeBadge firstSeenAt={suggestion.first_seen_at ?? null} />
        </div>
        {(suggestion.shared_identifiers?.length ?? 0) > 0 && (
          <p className="text-[11px] text-muted-foreground">
            Shared:{' '}
            {suggestion.shared_identifiers
              ?.map((i) => `${i.type.toLowerCase()} ${i.label}`)
              .join(', ')}
          </p>
        )}
        <p className="text-[11px] text-muted-foreground leading-relaxed">{suggestion.evidence}</p>
        {canEdit && (
          <div className="flex items-center gap-2">
            <label className="text-[11px] text-muted-foreground shrink-0">Relationship</label>
            <select
              className="h-7 text-xs rounded-md border bg-background px-1.5"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            >
              {RELATIONSHIP_LABELS.map((l) => (
                <option key={l} value={l}>
                  {l.replace(/_/g, ' ')}
                </option>
              ))}
              <option value="CUSTOM">Custom…</option>
            </select>
            {label === 'CUSTOM' && (
              <input
                className="h-7 text-xs rounded-md border bg-background px-1.5 flex-1 min-w-0"
                placeholder="e.g. EMPLOYED_BY"
                value={customLabel}
                onChange={(e) => setCustomLabel(e.target.value)}
              />
            )}
          </div>
        )}
        <div className="flex flex-wrap gap-2 pt-1">
          {canEdit && (
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy || !effectiveLabel}
              onClick={() => onAccept(suggestion, effectiveLabel)}
            >
              <Check className="h-3 w-3 mr-1" /> Accept as reported
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onDiscuss(suggestion)}
          >
            <MessageSquare className="h-3 w-3 mr-1" /> Discuss with AI
          </Button>
          {canEdit && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDismiss(suggestion)}
            >
              <EyeOff className="h-3 w-3 mr-1" /> Ignore
            </Button>
          )}
        </div>
      </div>
    )
  }
)

/**
 * Review tab: everything awaiting an investigator decision — merge
 * candidates (approve/reject/retry), relationship suggestions,
 * contradictions, flagged nodes, enrichment jobs, and next steps.
 * Backed by /review-queue + /jobs + /merge-candidates.
 */
export const ReviewPanel = memo(function ReviewPanel() {
  const { canEdit } = usePermissions()
  const sketchId = useCollectionStore((s) => s.sketchId)
  const refreshGraph = useGraphControls((s) => s.refetchGraph)
  const [mode, setMode] = useState<'list' | 'triage'>('list')
  const [queue, setQueue] = useState<ReviewQueue | null>(null)
  const [candidates, setCandidates] = useState<MergeCandidate[]>([])
  const [jobs, setJobs] = useState<EnrichmentJob[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [busySteps, setBusySteps] = useState<Record<string, boolean>>({})
  const [busyReviews, setBusyReviews] = useState<Record<string, boolean>>({})
  const [busyContradictionActions, setBusyContradictionActions] = useState<
    Record<string, boolean>
  >({})
  const [reviewAllBusy, setReviewAllBusy] = useState(false)
  const [busyPrerequisites, setBusyPrerequisites] = useState<Record<string, string | null>>({})

  const stepKey = (step: NextStep, index: number): string => step.id ?? `step-${index}`

  const setStepBusy = (key: string, value: boolean) =>
    setBusySteps((prev) => ({ ...prev, [key]: value }))

  const scrollToSection = (section: 'merges' | 'contradictions') => {
    document
      .getElementById(section === 'merges' ? 'review-merges' : 'review-contradictions')
      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const load = useCallback(async () => {
    if (!sketchId) return
    setLoading(true)
    try {
      const [q, c, j] = await Promise.all([
        investigationRecordsService.getReviewQueue(sketchId),
        investigationRecordsService.listMergeCandidates(sketchId),
        investigationRecordsService.listJobs(sketchId)
      ])
      setQueue(q)
      setCandidates(c.filter((x) => x.status !== 'rejected' && x.status !== 'executed'))
      setJobs(j)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to load review queue.')
    } finally {
      setLoading(false)
    }
  }, [sketchId])

  useEffect(() => {
    load()
  }, [load])

  const launchStep = async (step: NextStep, index: number) => {
    if (!sketchId) return
    const enricher =
      step.action?.type === 'launch_enricher' ? step.action.enricher : step.enricher
    const nodeId = step.action?.type === 'launch_enricher' ? step.action.node_id : step.node_id
    if (!enricher || !nodeId) return
    const key = stepKey(step, index)
    setStepBusy(key, true)
    try {
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: [nodeId], sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setStepBusy(key, false)
    }
  }

  const promoteStep = async (step: NextStep, index: number, role: string) => {
    if (!sketchId) return
    const nodeUuid =
      step.action?.type === 'promote' ? step.action.node_uuid : step.node_uuid
    if (!nodeUuid) return
    const key = stepKey(step, index)
    setStepBusy(key, true)
    try {
      await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: nodeUuid,
        role,
        notes: 'Promoted from review next steps'
      })
      toast.success(
        role === 'primary_subject'
          ? 'Designated as primary subject.'
          : 'Designated as family member.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Designation failed.')
    } finally {
      setStepBusy(key, false)
    }
  }

  const decide = async (id: string, approve: boolean) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.decideMergeCandidate(sketchId, id, approve)
      if (approve && result.status === 'executed') {
        toast.success('Merge executed.')
        refreshGraph?.()
      } else if (approve) {
        toast.warning(`Merge ${result.status.replace('_', ' ')} — see the candidate for details.`)
      } else {
        toast.success('Candidate rejected.')
      }
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Decision failed.')
    } finally {
      setBusy(false)
    }
  }

  const retryCandidate = async (id: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.retryMergeCandidate(sketchId, id)
      toast[result.status === 'executed' ? 'success' : 'warning'](
        `Merge ${result.status.replace('_', ' ')}.`
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Retry failed.')
    } finally {
      setBusy(false)
    }
  }

  // Settled pairs from the job ledger (any status settles).
  const executedPairs = new Set<string>()
  for (const j of jobs) {
    for (const uuid of j.target_node_uuids ?? []) {
      executedPairs.add(`${j.enricher_name}|${uuid}`)
    }
  }

  const retryJob = async (id: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.retryJob(sketchId, id)
      toast.success('Enrichment re-launched.')
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Retry failed.')
    } finally {
      setBusy(false)
    }
  }

  const acceptRelationship = async (s: RelationshipSuggestion, label: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.acceptRelationshipSuggestion(
        sketchId,
        s.node_a_uuid,
        s.node_b_uuid,
        label
      )
      toast.success(`Relationship created as ${label.replace(/_/g, ' ')} (reported, unverified).`)
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Accept failed.')
    } finally {
      setBusy(false)
    }
  }

  const dismissSuggestion = async (
    key: string,
    kind: 'relationship' | 'shared_identifier'
  ) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.dismissSuggestion(sketchId, key, kind)
      toast.success(
        result.possible_connection_edges_removed > 0
          ? 'Ignored — possible-connection annotation removed.'
          : 'Ignored. It will not reappear.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Dismiss failed.')
    } finally {
      setBusy(false)
    }
  }

  const promoteHolder = async (holderUuid: string, holderLabel: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: holderUuid,
        role: 'family_member',
        notes: 'Promoted from shared-identifier review'
      })
      toast.success(`${holderLabel} designated as family member.`)
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Promotion failed.')
    } finally {
      setBusy(false)
    }
  }

  const discussWithAi = (prompt: string) => {
    try {
      sessionStorage.setItem('flowsint:chat-prefill', prompt)
    } catch {
      // Storage unavailable; the event below still carries it.
    }
    useLayoutStore.getState().openChat()
    window.dispatchEvent(new CustomEvent('flowsint:chat-prefill', { detail: prompt }))
    toast.success('Opened the AI assistant with this item loaded.')
  }

  const discussSharedIdentifier = (item: SharedIdentifierItem) => {
    const holders = item.holders
      .map(
        (h) =>
          `${h.label} (uuid ${h.uuid}, role ${h.role}` +
          `${h.last_reported ? `, reported ${h.last_reported}` : ''}` +
          `${h.temporal_basis ? `; ${h.temporal_basis}` : ''})`
      )
      .join('; ')
    discussWithAi(
      `Let's discuss this shared identifier from the Review tab.\n\n` +
        `${item.evidence}\n\nHolders: ${holders}.\n\n` +
        `Is this a real connection to the primary subject or sequential reuse? ` +
        `Check the holders with search_nodes/get_node and the residence timelines ` +
        `before answering, and tell me whether I should promote anyone, ignore it, ` +
        `or dig further — and with which enrichers.`
    )
  }

  const discussRelationship = (s: RelationshipSuggestion) => {
    discussWithAi(
      `Let's discuss this co-residence relationship suggestion from the Review tab.\n\n` +
        `${s.node_a_label} (uuid ${s.node_a_uuid}) and ${s.node_b_label} ` +
        `(uuid ${s.node_b_uuid}).\n${s.evidence}\nProposed label: ${s.proposed_label}.\n\n` +
        `Check both people with search_nodes/get_node. Should I accept it as ` +
        `${s.proposed_label}, use a different label, or ignore it? Explain the evidence.`
    )
  }

  // Enricher launches take Neo4j element ids; review records carry
  // durable uuids. Resolve uuids through the graph payload.
  const resolveElementIds = async (uuids: string[]): Promise<string[]> => {
    if (!sketchId || uuids.length === 0) return []
    const data = await sketchService.getGraphDataById(sketchId)
    const nodes: { id: string; uuid?: string }[] = data?.nds ?? data?.nodes ?? []
    const byUuid = new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid as string, n.id]))
    return uuids
      .map((uuid) => byUuid.get(uuid))
      .filter((id): id is string => Boolean(id))
  }

  const aiReviewContradiction = async (c: Contradiction) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    if (!key) return
    setBusyReviews((prev) => ({ ...prev, [key]: true }))
    try {
      await investigationRecordsService.reviewContradiction(sketchId, key)
      toast.success('AI review complete.')
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'AI review failed.')
    } finally {
      setBusyReviews((prev) => ({ ...prev, [key]: false }))
    }
  }

  const reviewAllContradictions = async () => {
    if (!sketchId) return
    setReviewAllBusy(true)
    try {
      const result = await investigationRecordsService.reviewAllContradictions(sketchId)
      toast.success(
        `AI reviewed ${result.reviewed.length} of ${result.total} contradictions` +
          (result.skipped > 0 ? ` (${result.skipped} skipped).` : '.')
      )
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'AI review failed.')
    } finally {
      setReviewAllBusy(false)
    }
  }

  const resolveContradiction = async (
    c: Contradiction,
    action: 'accept_value' | 'propose_merge' | 'mark_distinct',
    value?: string
  ) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    if (!key) return
    setBusyContradictionActions((prev) => ({ ...prev, [key]: true }))
    try {
      await investigationRecordsService.resolveContradiction(sketchId, key, action, value)
      toast.success(
        action === 'accept_value'
          ? 'Recommended value accepted.'
          : action === 'propose_merge'
            ? 'Merge proposed for review.'
            : 'Marked as distinct people.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Resolution failed.')
    } finally {
      setBusyContradictionActions((prev) => ({ ...prev, [key]: false }))
    }
  }

  const runContradictionEnricher = async (c: Contradiction) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    const enricher = c.ai_review?.suggested_enricher
    if (!key || !enricher) return
    const targetUuid = c.kind === 'identity_conflict' ? c.node_a_uuid : c.node_uuid
    if (!targetUuid) return
    setBusyContradictionActions((prev) => ({ ...prev, [key]: true }))
    try {
      const [nodeId] = await resolveElementIds([targetUuid])
      if (!nodeId) throw new Error('Target node not found in this sketch.')
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: [nodeId], sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setBusyContradictionActions((prev) => ({ ...prev, [key]: false }))
    }
  }

  const runPrerequisite = async (job: EnrichmentJob, enricher: string) => {
    if (!sketchId) return
    setBusyPrerequisites((prev) => ({ ...prev, [job.id]: enricher }))
    try {
      const nodeIds = await resolveElementIds(job.target_node_uuids ?? [])
      if (nodeIds.length === 0) throw new Error('Target node not found in this sketch.')
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: nodeIds, sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setBusyPrerequisites((prev) => ({ ...prev, [job.id]: null }))
    }
  }

  if (!sketchId) {
    return <p className="text-xs text-muted-foreground px-3 py-3">No sketch selected.</p>
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="flex items-center justify-between px-3 py-2 border-b">
        <div className="flex items-center gap-1.5">
          <span className="text-xs font-medium mr-1">Review queue</span>
          <Button
            size="sm"
            variant={mode === 'list' ? 'default' : 'outline'}
            className="h-6 text-[11px] px-2"
            onClick={() => setMode('list')}
          >
            List
          </Button>
          <Button
            size="sm"
            variant={mode === 'triage' ? 'default' : 'outline'}
            className="h-6 text-[11px] px-2"
            onClick={() => setMode('triage')}
          >
            <Keyboard className="h-3 w-3 mr-1" /> Triage
          </Button>
        </div>
        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={load} disabled={loading}>
          <RefreshCw className={`h-3 w-3 mr-1 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </div>
      {mode === 'triage' ? (
        <TriageMode
          sketchId={sketchId}
          queue={queue}
          candidates={candidates}
          jobs={jobs}
          canEdit={canEdit}
          onReload={load}
          onExit={() => setMode('list')}
        />
      ) : (
      <ScrollArea className="flex-1 min-h-0">
        <div className="px-3 pb-4 space-y-2">
          <SectionTitle
            id="review-merges"
            icon={<GitMerge className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Merge candidates"
            count={candidates.length}
          />
          {candidates.length === 0 && (
            <p className="text-[11px] text-muted-foreground">No candidates awaiting a decision.</p>
          )}
          {candidates.map((c) => (
            <CandidateCard
              key={c.id}
              candidate={c}
              busy={busy}
              canEdit={canEdit}
              sketchId={sketchId}
              onDecide={decide}
              onRetry={retryCandidate}
              onExcluded={() => void load()}
            />
          ))}

          <SectionTitle
            icon={<Share2 className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Shared identifiers"
            count={queue?.shared_identifiers?.length ?? 0}
          />
          {(queue?.shared_identifiers ?? []).map((item) => (
            <SharedIdentifierCard
              key={item.key}
              item={item}
              busy={busy}
              canEdit={canEdit}
              onDismiss={(i) => dismissSuggestion(i.key, 'shared_identifier')}
              onDiscuss={discussSharedIdentifier}
              onPromote={promoteHolder}
            />
          ))}
          {queue && (queue.shared_identifiers?.length ?? 0) === 0 && (
            <p className="text-[11px] text-muted-foreground">
              No phones, emails, or usernames are shared between people.
            </p>
          )}

          <SectionTitle
            icon={<Link2 className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Relationship suggestions"
            count={queue?.relationship_suggestions.length ?? 0}
          />
          {(queue?.relationship_suggestions ?? []).map((s) => (
            <RelationshipSuggestionCard
              key={s.key}
              suggestion={s}
              busy={busy}
              canEdit={canEdit}
              onAccept={acceptRelationship}
              onDismiss={(sug) => dismissSuggestion(sug.key, 'relationship')}
              onDiscuss={discussRelationship}
            />
          ))}
          {queue && queue.relationship_suggestions.length === 0 && (
            <p className="text-[11px] text-muted-foreground">
              No co-residence suggestions. Shared phones and emails appear under Shared
              identifiers — they never become direct edges.
            </p>
          )}

          <SectionTitle
            id="review-contradictions"
            icon={<AlertTriangle className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Contradictions"
            count={queue?.contradictions.length ?? 0}
            action={
              (queue?.contradictions.length ?? 0) > 0 ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 text-xs"
                  disabled={!canEdit || reviewAllBusy}
                  onClick={reviewAllContradictions}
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
          {(queue?.contradictions ?? []).map((c, i) => {
            const key = contradictionKey(c) ?? `contradiction-${i}`
            return (
              <ContradictionCard
                key={key}
                contradiction={c}
                reviewBusy={!!busyReviews[key]}
                actionBusy={busy || !!busyContradictionActions[key]}
                reviewAllBusy={reviewAllBusy}
                canEdit={canEdit}
                onAiReview={aiReviewContradiction}
                onResolve={resolveContradiction}
                onRunEnricher={runContradictionEnricher}
              />
            )
          })}
          {queue && queue.contradictions.length === 0 && (
            <p className="text-[11px] text-muted-foreground">No contradictions detected.</p>
          )}

          {(queue?.flagged_nodes.length ?? 0) > 0 && (
            <>
              <SectionTitle
                icon={<AlertTriangle className="h-3.5 w-3.5 text-muted-foreground" />}
                title="Flagged nodes"
                count={queue!.flagged_nodes.length}
              />
              {queue!.flagged_nodes.map((n, i) => (
                <div key={i} className="rounded-lg border bg-card p-3 space-y-1">
                  <div className="flex items-start justify-between gap-2">
                    <p className="text-sm font-medium">{n.label}</p>
                    <AgeBadge firstSeenAt={n.first_seen_at ?? null} />
                  </div>
                  {n.reason && (
                    <p className="text-[11px] text-muted-foreground leading-relaxed">{n.reason}</p>
                  )}
                </div>
              ))}
            </>
          )}

          <SectionTitle
            icon={<ListChecks className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Next steps"
            count={queue?.next_steps.length ?? 0}
          />
          {(() => {
            const steps = queue?.next_steps ?? []
            const groups: { label: string; steps: NextStep[] }[] = []
            for (const step of steps) {
              const label =
                step.phase_label ??
                (step.phase === 1
                  ? 'Phase 1 — Enrich primary target'
                  : step.phase === 2
                    ? 'Phase 2 — Next target'
                    : step.phase === 3
                      ? 'Phase 3 — Deepen linked entities'
                      : 'Needs your decision')
              const last = groups[groups.length - 1]
              if (last && last.label === label) {
                last.steps.push(step)
              } else {
                groups.push({ label, steps: [step] })
              }
            }
            return groups.map((group) => (
              <div key={group.label} className="space-y-2">
                <div className="flex items-center gap-1.5 pt-2">
                  <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                    {group.label}
                  </span>
                  <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                    {group.steps.length}
                  </Badge>
                </div>
                {group.steps.map((s) => {
                  const i = steps.indexOf(s)
                  return (
                    <NextStepCard
                      key={stepKey(s, i)}
                      step={s}
                      busy={busy || !!busySteps[stepKey(s, i)]}
                      canEdit={canEdit}
                      onLaunch={(step) => launchStep(step, i)}
                      onPromote={(step, role) => promoteStep(step, i, role)}
                      onRetryJob={retryJob}
                      onOpenReview={scrollToSection}
                    />
                  )
                })}
              </div>
            ))
          })()}
          {queue && queue.next_steps.length === 0 && (
            <p className="text-[11px] text-muted-foreground">Nothing outstanding.</p>
          )}

          <SectionTitle
            icon={<Play className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Enrichment jobs"
            count={jobs.length}
          />
          {jobs.length === 0 && (
            <p className="text-[11px] text-muted-foreground">No enrichment jobs recorded yet.</p>
          )}
          {jobs.map((j) => (
            <JobRow
              key={j.id}
              job={j}
              busy={busy}
              busyPrerequisite={busyPrerequisites[j.id] ?? null}
              canEdit={canEdit}
              executedPairs={executedPairs}
              onRetry={retryJob}
              onRunPrerequisite={runPrerequisite}
            />
          ))}
        </div>
      </ScrollArea>
      )}
    </div>
  )
})
