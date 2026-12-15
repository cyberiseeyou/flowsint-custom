import { memo } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Eye, Link2, ListChecks, Loader2, Play, RotateCcw, Star, UserPlus } from 'lucide-react'
import { AgeBadge } from './triage-mode'
import { SectionTitle } from './review-shared'
import type { NextStep } from '@/api/investigation-records-service'

/** Phased next-steps section (primary-first enrichment doctrine). */

const PRIORITY_STYLES: Record<number, string> = {
  1: 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/30',
  2: 'bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/30',
  3: 'bg-yellow-500/15 text-yellow-600 dark:text-yellow-400 border-yellow-500/30',
  4: 'bg-blue-500/15 text-blue-600 dark:text-blue-400 border-blue-500/30',
  5: 'bg-muted text-muted-foreground border-border'
}

export const NextStepCard = memo(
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

export const stepKey = (step: NextStep, index: number): string => step.id ?? `step-${index}`

export const NextStepsSection = memo(function NextStepsSection({
  steps,
  busy,
  busySteps,
  canEdit,
  onLaunch,
  onPromote,
  onRetryJob,
  onOpenReview
}: {
  steps: NextStep[]
  busy: boolean
  busySteps: Record<string, boolean>
  canEdit: boolean
  onLaunch: (step: NextStep, index: number) => void
  onPromote: (step: NextStep, index: number, role: string) => void
  onRetryJob: (jobId: string) => void
  onOpenReview: (section: 'merges' | 'contradictions') => void
}) {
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
    if (last && last.label === label) last.steps.push(step)
    else groups.push({ label, steps: [step] })
  }
  return (
    <>
      <SectionTitle
        icon={<ListChecks className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Next steps"
        count={steps.length}
      />
      {groups.map((group) => (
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
                onLaunch={(step) => onLaunch(step, i)}
                onPromote={(step, role) => onPromote(step, i, role)}
                onRetryJob={onRetryJob}
                onOpenReview={onOpenReview}
              />
            )
          })}
        </div>
      ))}
      {steps.length === 0 && (
        <p className="text-[11px] text-muted-foreground">Nothing outstanding.</p>
      )}
    </>
  )
})
