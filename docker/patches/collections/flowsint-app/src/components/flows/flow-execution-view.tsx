import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import { formatDistanceToNow } from 'date-fns'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Clock,
  ExternalLink,
  GitBranch,
  Loader2,
  MinusCircle,
  Scissors,
  Timer,
  XCircle
} from 'lucide-react'
import { flowService } from '@/api/flow-service'
import { queryKeys } from '@/api/query-keys'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { formatDurationMs } from '@/components/enrichers/enricher-badges'
import type { FlowExecution, FlowExecutionStatus, FlowStepExecution, FlowStepStatus } from '@/types'

const TERMINAL_EXECUTION_STATUSES: FlowExecutionStatus[] = [
  'succeeded',
  'partial',
  'failed',
  'cancelled'
]

export function ExecutionStatusBadge({ status }: { status: FlowExecutionStatus }) {
  const styles: Record<FlowExecutionStatus, string> = {
    queued: 'border-muted-foreground/30 bg-muted/40 text-muted-foreground',
    running: 'border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400',
    succeeded:
      'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
    partial:
      'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400',
    failed: 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400',
    cancelled: 'border-muted-foreground/30 bg-muted/40 text-muted-foreground'
  }
  return (
    <Badge variant="outline" className={styles[status]}>
      {status === 'running' && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
      {status}
    </Badge>
  )
}

function StepStatusIcon({ status }: { status: FlowStepStatus }) {
  switch (status) {
    case 'running':
      return <Loader2 className="h-4 w-4 shrink-0 animate-spin text-sky-600 dark:text-sky-400" />
    case 'succeeded':
      return <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
    case 'incomplete':
      return <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
    case 'failed':
      return <XCircle className="h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
    case 'skipped':
      return <MinusCircle className="h-4 w-4 shrink-0 text-muted-foreground" />
    default:
      return <Clock className="h-4 w-4 shrink-0 text-muted-foreground" />
  }
}

function SummaryLabels({
  title,
  summary
}: {
  title: string
  summary: FlowStepExecution['input_summary']
}) {
  if (!summary) return null
  return (
    <div>
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        {title} ({summary.count}
        {summary.type ? ` · ${summary.type}` : ''})
      </p>
      {summary.labels.length > 0 ? (
        <div className="mt-1 flex flex-wrap gap-1">
          {summary.labels.map((label, i) => (
            <Badge key={i} variant="secondary" className="max-w-[220px] truncate font-mono text-[11px]">
              {label}
            </Badge>
          ))}
          {summary.truncated && (
            <span className="text-[11px] text-muted-foreground">…</span>
          )}
        </div>
      ) : (
        <p className="mt-1 text-xs text-muted-foreground">None</p>
      )}
      {summary.reused_from_step !== undefined && (
        <p className="mt-1 text-[11px] text-muted-foreground">
          Reused results from step {summary.reused_from_step + 1} (shared branch prefix).
        </p>
      )}
    </div>
  )
}

function ConditionSection({ step }: { step: FlowStepExecution }) {
  const summary = step.condition_summary
  if (!summary) return null
  const isConditionStep = step.enricher_name === 'flow_condition'
  return (
    <div>
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        Conditions ({summary.kept_count} of {summary.input_count} inputs
        passed
        {summary.route ? ` · this branch took the ${summary.route} track` : ''}
        )
      </p>
      {summary.skip_reason && (
        <p className="mt-1 text-xs text-muted-foreground">
          Skipped by condition (reason: {summary.skip_reason})
          {summary.propagated
            ? ' — inherited from an upstream condition block.'
            : '.'}{' '}
          Condition skips are designed recipe outcomes, not failures.
        </p>
      )}
      <div className="mt-1 space-y-1.5">
        {summary.conditions.map((condition, i) => (
          <div key={i} className="text-xs">
            <span className="font-medium">{condition.summary}</span>{' '}
            <span className="text-muted-foreground">
              — {condition.passed_count} passed
              {condition.filtered_count > 0
                ? `, ${condition.filtered_count} filtered (${condition.reason})`
                : ''}
              {condition.gate_passed === false ? ' — gate failed' : ''}
              {condition.gate_passed === true ? ' — gate passed' : ''}
            </span>
            {condition.filtered_labels.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1">
                {condition.filtered_labels.map((label, j) => (
                  <Badge
                    key={j}
                    variant="outline"
                    className="max-w-[220px] truncate font-mono text-[11px]"
                  >
                    {label}
                  </Badge>
                ))}
                {condition.filtered_truncated && (
                  <span className="text-[11px] text-muted-foreground">
                    …and{' '}
                    {condition.filtered_count -
                      condition.filtered_labels.length}{' '}
                    more
                  </span>
                )}
              </div>
            )}
          </div>
        ))}
        {isConditionStep && (
          <p className="text-xs text-muted-foreground">
            Routed {summary.kept_count} input(s) to the pass track and{' '}
            {summary.rejected_count} to the fail track.
          </p>
        )}
      </div>
    </div>
  )
}

function StepRow({
  step,
  execution
}: {
  step: FlowStepExecution
  execution: FlowExecution
}) {
  const [expanded, setExpanded] = useState(step.status === 'failed')
  const navigate = useNavigate()
  const skippedCount = step.skipped_input_count ?? 0
  const capped = skippedCount > 0
  const conditionSummary = step.condition_summary
  const conditionSkipped =
    step.status === 'skipped' &&
    (conditionSummary?.skip_reason?.startsWith('condition_') ?? false)
  const displayName =
    step.step_label ||
    (step.enricher_name === 'flow_condition' ? 'If' : step.enricher_name)
  const hasDetail =
    Boolean(step.input_summary) ||
    Boolean(step.output_summary) ||
    Boolean(step.skipped_input_summary) ||
    Boolean(conditionSummary) ||
    step.timed_out ||
    Boolean(step.error) ||
    Boolean(step.job_id)

  return (
    <div className="rounded-lg border bg-card">
      <button
        type="button"
        className="flex w-full items-center gap-2 p-3 text-left"
        onClick={() => hasDetail && setExpanded((v) => !v)}
        style={{ paddingLeft: `${12 + step.depth * 16}px` }}
      >
        <StepStatusIcon status={step.status} />
        <span className="font-mono text-[13px] font-medium">{displayName}</span>
        {step.step_label && step.enricher_name !== 'flow_condition' && (
          <span className="font-mono text-[11px] text-muted-foreground">
            {step.enricher_name}
          </span>
        )}
        {conditionSummary && (
          <Badge
            variant="outline"
            className="border-purple-500/40 bg-purple-500/10 px-1.5 py-0 text-[10px] text-purple-700 dark:text-purple-400"
          >
            <GitBranch className="mr-1 h-3 w-3" />
            {conditionSkipped
              ? 'condition skip'
              : conditionSummary.route
                ? `${conditionSummary.route} track`
                : 'conditions'}
          </Badge>
        )}
        {step.cache_hit && (
          <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
            reused
          </Badge>
        )}
        {conditionSummary?.skip_reason?.startsWith('already_executed') && (
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            already executed
          </Badge>
        )}
        {capped && (
          <Badge
            variant="outline"
            className="border-amber-500/40 bg-amber-500/10 px-1.5 py-0 text-[10px] text-amber-700 dark:text-amber-400"
          >
            <Scissors className="mr-1 h-3 w-3" />
            capped
          </Badge>
        )}
        {step.timed_out && (
          <Badge
            variant="outline"
            className="border-amber-500/40 bg-amber-500/10 px-1.5 py-0 text-[10px] text-amber-700 dark:text-amber-400"
          >
            <Timer className="mr-1 h-3 w-3" />
            timed out
          </Badge>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-3 text-[11px] text-muted-foreground tabular-nums">
          {capped && step.items_in !== null ? (
            <span className="text-amber-600 dark:text-amber-400">
              processed {step.items_in} of {step.items_in + skippedCount} inputs
              (cap)
            </span>
          ) : conditionSummary &&
            conditionSummary.filtered_count > 0 &&
            step.items_in !== null ? (
            <span className="text-purple-600 dark:text-purple-400">
              processed {step.items_in} of {conditionSummary.input_count}{' '}
              inputs (conditions)
            </span>
          ) : (
            step.items_in !== null &&
            step.items_out !== null && (
              <span>
                {step.items_in} → {step.items_out} items
              </span>
            )
          )}
          {step.created_node_count !== null && step.created_node_count > 0 && (
            <span className="text-emerald-600 dark:text-emerald-400">
              +{step.created_node_count} nodes
            </span>
          )}
          {step.duration_ms !== null && <span>{formatDurationMs(step.duration_ms)}</span>}
          {hasDetail && (
            <ChevronDown
              className={`h-3.5 w-3.5 transition-transform ${expanded ? 'rotate-180' : ''}`}
            />
          )}
        </span>
      </button>

      {expanded && (
        <div className="space-y-3 border-t px-3 py-3" style={{ marginLeft: `${step.depth * 16}px` }}>
          {step.error && (
            <p className="whitespace-pre-wrap break-words rounded bg-destructive/10 p-2 text-xs text-destructive">
              {step.error}
            </p>
          )}
          {step.timed_out && (
            <p className="flex items-start gap-1.5 rounded bg-amber-500/10 p-2 text-xs text-amber-700 dark:text-amber-400">
              <Timer className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              {step.status === 'running'
                ? 'This step has run past the 20-minute step budget. The underlying job keeps its own lifecycle — it is marked timed out here, not killed.'
                : 'This step ran past the 20-minute step budget, so the execution counts as partial.'}
            </p>
          )}
          <SummaryLabels title="Input" summary={step.input_summary} />
          <ConditionSection step={step} />
          {conditionSummary?.skip_reason?.startsWith('already_executed') && (
            <div>
              <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                Already executed (settled — no re-run)
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                This step's pairs already ran; the no-rerun rule settled
                them. The original run's evidence is linked below.
              </p>
              <div className="mt-1 space-y-1">
                {(conditionSummary.executed ?? []).map((entry, i) => (
                  <p key={i} className="text-xs text-muted-foreground">
                    {entry.target_label ?? entry.target_uuid ?? 'target'}
                    {entry.last_status ? ` · ${entry.last_status}` : ''}
                    {entry.job_id && (
                      <>
                        {' · job '}
                        <span className="font-mono">
                          {entry.job_id.slice(0, 8)}
                        </span>
                      </>
                    )}
                    {entry.evidence_id && (
                      <>
                        {' · evidence '}
                        <span className="font-mono">
                          {entry.evidence_id.slice(0, 8)}
                        </span>
                      </>
                    )}
                  </p>
                ))}
                {step.evidence_id && (
                  <p className="text-xs text-muted-foreground">
                    Settled run evidence{' '}
                    <span className="font-mono">
                      {step.evidence_id.slice(0, 8)}
                    </span>{' '}
                    — open the target's Details → Evidence tab to read it.
                  </p>
                )}
              </div>
            </div>
          )}
          {step.skipped_input_summary && (
            <div>
              <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                Skipped by input cap ({step.skipped_input_summary.count}
                {step.skipped_input_summary.cap
                  ? ` · cap ${step.skipped_input_summary.cap}`
                  : ''}
                )
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                These inputs were held back by the per-step cap (reason:{' '}
                {step.skipped_input_summary.reason}). Their nodes remain in
                the graph; only this step's processing was capped. Raise the
                flow's cap or run the enricher manually to cover them.
              </p>
              {step.skipped_input_summary.labels.length > 0 && (
                <div className="mt-1 flex flex-wrap gap-1">
                  {step.skipped_input_summary.labels.map((label, i) => (
                    <Badge
                      key={i}
                      variant="outline"
                      className="max-w-[220px] truncate font-mono text-[11px]"
                    >
                      {label}
                    </Badge>
                  ))}
                  {step.skipped_input_summary.truncated && (
                    <span className="text-[11px] text-muted-foreground">
                      …and {step.skipped_input_summary.count - step.skipped_input_summary.labels.length} more
                    </span>
                  )}
                </div>
              )}
            </div>
          )}
          <SummaryLabels title="Output" summary={step.output_summary} />
          {step.job_id && (
            <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
              <span>
                Job <span className="font-mono">{step.job_id.slice(0, 8)}</span> · graph delta
                recorded in lineage
              </span>
              {execution.investigation_id && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-6 px-2 text-[11px]"
                  onClick={() =>
                    navigate({
                      to: '/dashboard/investigations/$investigationId/$type/$id',
                      params: {
                        investigationId: execution.investigation_id as string,
                        type: 'graph',
                        id: execution.sketch_id
                      }
                    })
                  }
                >
                  Open sketch <ExternalLink className="ml-1 h-3 w-3" />
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * Live per-step view of one flow execution. Polls every two
 * seconds while the execution is queued or running; steps
 * appear as the orchestrator records them.
 */
export function FlowExecutionView({ executionId }: { executionId: string }) {
  const { data, isLoading, error } = useQuery<FlowExecution>({
    queryKey: queryKeys.flows.execution(executionId),
    queryFn: () => flowService.getExecution(executionId),
    refetchInterval: (query) => {
      const status = query.state.data?.status
      return status && TERMINAL_EXECUTION_STATUSES.includes(status) ? false : 2000
    }
  })

  const branches = useMemo(() => {
    const grouped = new Map<string, { name: string; steps: FlowStepExecution[] }>()
    for (const step of data?.steps ?? []) {
      const existing = grouped.get(step.branch_id)
      if (existing) {
        existing.steps.push(step)
      } else {
        grouped.set(step.branch_id, {
          name: step.branch_name || step.branch_id,
          steps: [step]
        })
      }
    }
    return [...grouped.entries()]
  }, [data?.steps])

  if (isLoading) {
    return (
      <div className="space-y-2">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-12 w-full" />
        ))}
      </div>
    )
  }

  if (error || !data) {
    return (
      <p className="text-sm text-destructive">
        Couldn't load this flow execution. It may have been deleted with its sketch.
      </p>
    )
  }

  const summary = data.summary
  const isLive = !TERMINAL_EXECUTION_STATUSES.includes(data.status)

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <ExecutionStatusBadge status={data.status} />
          {isLive && (
            <span className="inline-flex items-center gap-1 text-[11px] text-sky-600 dark:text-sky-400">
              <span className="relative flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-sky-400 opacity-75" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-sky-500" />
              </span>
              Live
            </span>
          )}
          <span className="text-xs text-muted-foreground">
            {data.created_at
              ? `Started ${formatDistanceToNow(new Date(data.created_at), { addSuffix: true })}`
              : ''}
            {data.duration_ms !== null ? ` · ${formatDurationMs(data.duration_ms)}` : ''}
          </span>
        </div>
        {data.target_labels.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Targets: {data.target_labels.join(', ')}
          </p>
        )}
        {data.max_step_inputs !== null &&
          (data.max_step_inputs > 0 ? (
            <p className="text-xs text-muted-foreground">
              Per-step input cap: {data.max_step_inputs}
            </p>
          ) : (
            <p className="text-xs font-medium text-amber-600 dark:text-amber-400">
              No per-step input cap (unlimited)
            </p>
          ))}
        {summary && (
          <div className="flex flex-wrap gap-1.5">
            <Badge variant="secondary">{summary.succeeded} succeeded</Badge>
            {summary.incomplete > 0 && (
              <Badge variant="secondary">{summary.incomplete} incomplete</Badge>
            )}
            {summary.failed > 0 && (
              <Badge variant="secondary">{summary.failed} failed</Badge>
            )}
            {summary.skipped > 0 && (
              <Badge variant="secondary">{summary.skipped} skipped</Badge>
            )}
            {(summary.skipped_inputs ?? 0) > 0 && (
              <Badge
                variant="outline"
                className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              >
                {summary.skipped_inputs} inputs cap-skipped
              </Badge>
            )}
            {(summary.condition_skipped_steps ?? 0) > 0 && (
              <Badge
                variant="outline"
                className="border-purple-500/40 bg-purple-500/10 text-purple-700 dark:text-purple-400"
              >
                {summary.condition_skipped_steps} condition-skipped
              </Badge>
            )}
            {(summary.condition_filtered_inputs ?? 0) > 0 && (
              <Badge
                variant="outline"
                className="border-purple-500/40 bg-purple-500/10 text-purple-700 dark:text-purple-400"
              >
                {summary.condition_filtered_inputs} inputs condition-filtered
              </Badge>
            )}
            {(summary.timed_out_steps ?? 0) > 0 && (
              <Badge
                variant="outline"
                className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              >
                {summary.timed_out_steps} timed out
              </Badge>
            )}
            <Badge variant="secondary">+{summary.created_nodes} nodes</Badge>
            <Badge variant="secondary">+{summary.created_edges} edges</Badge>
          </div>
        )}
        {data.error && (
          <p className="whitespace-pre-wrap break-words rounded bg-destructive/10 p-2 text-xs text-destructive">
            {data.error}
          </p>
        )}
      </div>

      {/* Steps */}
      {branches.length === 0 ? (
        <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
          {isLive
            ? 'Waiting for the first step to start…'
            : 'No steps were recorded for this execution.'}
        </p>
      ) : (
        branches.map(([branchId, branch]) => (
          <div key={branchId} className="space-y-2">
            {branches.length > 1 && (
              <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                {branch.name}
              </p>
            )}
            {branch.steps.map((step) => (
              <StepRow key={step.id} step={step} execution={data} />
            ))}
          </div>
        ))
      )}
    </div>
  )
}
