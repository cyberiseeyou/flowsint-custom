import { memo, useCallback, useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { toast } from 'sonner'
import {
  AlertTriangle,
  Check,
  Eye,
  GitMerge,
  Link2,
  ListChecks,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Star,
  UserPlus,
  X
} from 'lucide-react'
import { useCollectionStore } from '@/stores/collection-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePermissions } from '@/hooks/use-can'
import { enricherService } from '@/api/enricher-service'
import {
  investigationRecordsService,
  type EnrichmentJob,
  type IdentifierEvidence,
  type MergeCandidate,
  type NextStep,
  type ReviewQueue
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
  id
}: {
  icon: React.ReactNode
  title: string
  count: number
  id?: string
}) => (
  <div id={id} className="flex items-center gap-1.5 pt-3 pb-1 scroll-mt-2">
    {icon}
    <span className="text-xs font-medium">{title}</span>
    <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
      {count}
    </Badge>
  </div>
)

const CandidateCard = memo(
  ({
    candidate,
    busy,
    canEdit,
    onDecide,
    onRetry
  }: {
    candidate: MergeCandidate
    busy: boolean
    canEdit: boolean
    onDecide: (id: string, approve: boolean) => void
    onRetry: (id: string) => void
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
      </div>
    )
  }
)

const JobRow = memo(
  ({
    job,
    busy,
    canEdit,
    onRetry
  }: {
    job: EnrichmentJob
    busy: boolean
    canEdit: boolean
    onRetry: (id: string) => void
  }) => {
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
    return (
      <div className="rounded-lg border bg-card p-3 space-y-1">
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm font-medium truncate">{job.enricher_name}</p>
          <Badge variant={variant} className="text-[10px] px-1.5 py-0 shrink-0">
            {job.status}
          </Badge>
        </div>
        <p className="text-[11px] text-muted-foreground leading-relaxed">
          {(job.target_labels ?? []).filter(Boolean).join(', ') || 'graph'}
          {job.records_returned != null && ` · ${job.records_returned} records`}
          {changes}
        </p>
        {job.error && (
          <p className="text-[11px] text-destructive leading-relaxed break-words">
            {job.error.slice(0, 240)}
          </p>
        )}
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
        </div>
        {step.detail && (
          <p className="text-[11px] text-muted-foreground leading-relaxed">{step.detail}</p>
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
  const [queue, setQueue] = useState<ReviewQueue | null>(null)
  const [candidates, setCandidates] = useState<MergeCandidate[]>([])
  const [jobs, setJobs] = useState<EnrichmentJob[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [busySteps, setBusySteps] = useState<Record<string, boolean>>({})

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

  const acceptRelationship = async (a: string, b: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.acceptRelationshipSuggestion(sketchId, a, b)
      toast.success('Relationship created as reported (unverified).')
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Accept failed.')
    } finally {
      setBusy(false)
    }
  }

  if (!sketchId) {
    return <p className="text-xs text-muted-foreground px-3 py-3">No sketch selected.</p>
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="flex items-center justify-between px-3 py-2 border-b">
        <span className="text-xs font-medium">Review queue</span>
        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={load} disabled={loading}>
          <RefreshCw className={`h-3 w-3 mr-1 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </div>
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
              onDecide={decide}
              onRetry={retryCandidate}
            />
          ))}

          <SectionTitle
            icon={<Link2 className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Relationship suggestions"
            count={queue?.relationship_suggestions.length ?? 0}
          />
          {(queue?.relationship_suggestions ?? []).map((s) => (
            <div
              key={`${s.node_a_uuid}-${s.node_b_uuid}`}
              className="rounded-lg border bg-card p-3 space-y-2"
            >
              <p className="text-sm font-medium leading-snug">
                {s.node_a_label} ↔ {s.node_b_label}
              </p>
              <p className="text-[11px] text-muted-foreground leading-relaxed">{s.evidence}</p>
              {canEdit && (
                <Button
                  size="sm"
                  className="h-7 text-xs"
                  disabled={busy}
                  onClick={() => acceptRelationship(s.node_a_uuid, s.node_b_uuid)}
                >
                  <Check className="h-3 w-3 mr-1" /> Accept as reported
                </Button>
              )}
            </div>
          ))}
          {queue && queue.relationship_suggestions.length === 0 && (
            <p className="text-[11px] text-muted-foreground">No shared-identifier suggestions.</p>
          )}

          <SectionTitle
            id="review-contradictions"
            icon={<AlertTriangle className="h-3.5 w-3.5 text-muted-foreground" />}
            title="Contradictions"
            count={queue?.contradictions.length ?? 0}
          />
          {(queue?.contradictions ?? []).map((c, i) => (
            <div key={i} className="rounded-lg border bg-card p-3 space-y-1">
              {c.kind === 'conflicting_values' ? (
                <>
                  <p className="text-sm font-medium">{c.property} conflicts</p>
                  {(c.values ?? []).map((v) => (
                    <p key={v.value} className="text-[11px] text-muted-foreground">
                      {v.value} — {v.sources.join(', ')}
                    </p>
                  ))}
                </>
              ) : (
                <>
                  <p className="text-sm font-medium">
                    {c.node_a_label} vs {c.node_b_label}
                  </p>
                  <p className="text-[11px] text-muted-foreground">
                    Share {(c.shared_identifiers ?? []).map((x) => `${x.type} ${x.label}`).join(', ')}
                    {c.birth_conflict ? ' · birth dates conflict' : ''}
                    {c.name_conflict ? ' · names conflict' : ''}
                  </p>
                </>
              )}
            </div>
          ))}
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
                  <p className="text-sm font-medium">{n.label}</p>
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
          {(queue?.next_steps ?? []).map((s, i) => (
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
          ))}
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
            <JobRow key={j.id} job={j} busy={busy} canEdit={canEdit} onRetry={retryJob} />
          ))}
        </div>
      </ScrollArea>
    </div>
  )
})
