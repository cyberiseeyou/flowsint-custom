import { useQuery } from '@tanstack/react-query'
import { formatDistanceToNow } from 'date-fns'
import { flowService } from '@/api/flow-service'
import { queryKeys } from '@/api/query-keys'
import { Skeleton } from '@/components/ui/skeleton'
import { formatDurationMs } from '@/components/enrichers/enricher-badges'
import type { FlowExecution } from '@/types'
import { ExecutionStatusBadge } from './flow-execution-view'

/**
 * Recent executions of one flow. Refreshes while any listed
 * execution is still running so statuses stay live.
 */
export function FlowExecutionsList({
  flowId,
  onSelectExecution
}: {
  flowId: string
  onSelectExecution: (execution: FlowExecution) => void
}) {
  const { data, isLoading, error } = useQuery<FlowExecution[]>({
    queryKey: queryKeys.flows.executions(flowId),
    queryFn: () => flowService.getExecutions(flowId),
    refetchInterval: (query) => {
      const rows = query.state.data ?? []
      const anyLive = rows.some(
        (r) => r.status === 'queued' || r.status === 'running'
      )
      return anyLive ? 4000 : false
    }
  })

  if (isLoading) {
    return (
      <div className="space-y-2">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} className="h-10 w-full" />
        ))}
      </div>
    )
  }

  if (error) {
    return <p className="text-sm text-destructive">Couldn't load executions.</p>
  }

  if (!data?.length) {
    return (
      <p className="text-sm text-muted-foreground">
        This flow hasn't run yet. Launch it from a sketch node to see step-by-step
        executions here.
      </p>
    )
  }

  return (
    <div className="space-y-2">
      {data.map((execution) => (
        <button
          key={execution.id}
          type="button"
          onClick={() => onSelectExecution(execution)}
          className="flex w-full items-center gap-2 rounded-lg border bg-card p-3 text-left transition-colors hover:border-primary/50"
        >
          <ExecutionStatusBadge status={execution.status} />
          <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
            {execution.target_labels.join(', ') || '—'}
          </span>
          <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">
            {execution.summary
              ? `+${execution.summary.created_nodes} nodes · `
              : ''}
            {execution.duration_ms !== null
              ? `${formatDurationMs(execution.duration_ms)} · `
              : ''}
            {execution.created_at
              ? formatDistanceToNow(new Date(execution.created_at), { addSuffix: true })
              : ''}
          </span>
        </button>
      ))}
    </div>
  )
}
