import { memo, useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Clock,
  CornerDownRight,
  GitBranch,
  Info,
  Loader2,
  MessageSquare,
  OctagonX,
  Sparkles,
  Wrench,
  X,
  type LucideIcon
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { useConfirm } from '@/components/use-confirm-dialog'
import {
  activityService,
  type ActivityEvent,
  type ActivityKind,
  type RunningJob
} from '@/api/activity-service'
import { queryKeys } from '@/api/query-keys'
import { useActivity } from '@/hooks/use-activity'
import { investigationRecordsService } from '@/api/investigation-records-service'
import { usePermissions } from '@/hooks/use-can'
import { useCollectionStore } from '@/stores/collection-store'
import { FlowExecutionDialog } from '@/components/flows/flow-execution-dialog'

const KIND_ICONS: Record<ActivityKind, LucideIcon> = {
  job_queued: Clock,
  job_running: Loader2,
  job_succeeded: Check,
  job_failed: X,
  job_incomplete: AlertTriangle,
  job_cancelled: OctagonX,
  tool_call: Wrench,
  tool_result: CornerDownRight,
  ai_reasoning: MessageSquare,
  ai_review: Sparkles,
  workflow_launched: GitBranch,
  stop_requested: OctagonX,
  info: Info
}

const formatElapsed = (sinceIso: string | null, now: number): string => {
  if (!sinceIso) return ''
  const started = new Date(sinceIso).getTime()
  if (Number.isNaN(started)) return ''
  const seconds = Math.max(0, Math.floor((now - started) / 1000))
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  return `${minutes}:${String(rest).padStart(2, '0')}`
}

const formatTime = (iso: string | null): string => {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString()
}

const metaText = (meta: Record<string, unknown>): string => {
  const entries = Object.entries(meta).filter(
    ([, value]) => value !== null && value !== undefined && value !== ''
  )
  if (entries.length === 0) return ''
  return entries
    .map(([key, value]) =>
      `${key}: ${typeof value === 'object' ? JSON.stringify(value) : String(value)}`
    )
    .join('\n')
}

const RunningJobRow = ({
  job,
  now,
  canEdit,
  stopping,
  onStop
}: {
  job: RunningJob
  now: number
  canEdit: boolean
  stopping: boolean
  onStop: (job: RunningJob) => void
}) => (
  <div className="rounded-lg border bg-card p-3 space-y-1">
    <div className="flex items-center gap-2">
      <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground shrink-0" />
      <p className="text-sm font-medium leading-snug truncate">{job.enricher_name}</p>
      <Badge variant="secondary" className="text-[10px] px-1.5 py-0 shrink-0">
        {job.status}
      </Badge>
      <span className="ml-auto text-[11px] text-muted-foreground tabular-nums">
        {formatElapsed(job.started_at ?? job.created_at, now)}
      </span>
      {canEdit && (
        <Button
          variant="outline"
          size="sm"
          className="h-6 px-2 text-[11px] shrink-0"
          disabled={stopping}
          onClick={() => onStop(job)}
        >
          <OctagonX className="h-3 w-3" /> Stop
        </Button>
      )}
    </div>
    {job.target_labels.length > 0 && (
      <p className="text-[11px] text-muted-foreground truncate">
        {job.target_labels.join(', ')}
      </p>
    )}
  </div>
)

const ActivityRow = ({
  event,
  expanded,
  canEdit,
  retrying,
  onToggle,
  onRetryJob,
  onViewExecution
}: {
  event: ActivityEvent
  expanded: boolean
  canEdit: boolean
  retrying: boolean
  onToggle: (id: string) => void
  onRetryJob?: (jobId: string) => void
  onViewExecution?: (executionId: string, flowName?: string) => void
}) => {
  const Icon = KIND_ICONS[event.kind] ?? Info
  const meta = metaText(event.meta ?? {})
  const hasMore = Boolean(event.detail) || Boolean(meta)
  const flowExecutionId =
    typeof event.meta?.flow_execution_id === 'string'
      ? event.meta.flow_execution_id
      : null
  const flowName =
    typeof event.meta?.flow_name === 'string' ? event.meta.flow_name : undefined
  return (
    <div className="rounded-lg border bg-card p-3 space-y-1">
      <div className="flex items-start gap-2">
        <Icon
          className={`h-3.5 w-3.5 mt-0.5 shrink-0 ${
            event.kind === 'job_running' ? 'animate-spin' : ''
          } ${
            event.status === 'failed'
              ? 'text-destructive'
              : 'text-muted-foreground'
          }`}
        />
        <p className="text-sm font-medium leading-snug flex-1 min-w-0">{event.title}</p>
        <span className="text-[11px] text-muted-foreground shrink-0">
          {formatTime(event.created_at)}
        </span>
      </div>
      <div className="flex items-center gap-1.5 pl-5">
        <Badge variant="outline" className="text-[10px] px-1.5 py-0">
          {event.actor}
        </Badge>
        <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
          {event.kind}
        </Badge>
        {/* Retry is investigator-only and failed-only (no-rerun rule). */}
        {event.kind === 'job_failed' && event.job_id && canEdit && onRetryJob && (
          <Button
            variant="outline"
            size="sm"
            className="h-6 px-2 text-[11px]"
            disabled={retrying}
            onClick={() => onRetryJob(event.job_id as string)}
          >
            {retrying ? (
              <Loader2 className="mr-1 h-3 w-3 animate-spin" />
            ) : null}
            Retry
          </Button>
        )}
        {flowExecutionId && onViewExecution && (
          <Button
            variant="outline"
            size="sm"
            className="h-6 px-2 text-[11px]"
            onClick={() => onViewExecution(flowExecutionId, flowName)}
          >
            <GitBranch className="mr-1 h-3 w-3" />
            View execution
          </Button>
        )}
        {hasMore && (
          <button
            type="button"
            className="ml-auto flex items-center gap-0.5 text-[11px] text-muted-foreground hover:text-foreground"
            onClick={() => onToggle(event.id)}
          >
            {expanded ? 'Hide' : 'Detail'}
            <ChevronDown
              className={`h-3 w-3 transition-transform ${expanded ? 'rotate-180' : ''}`}
            />
          </button>
        )}
      </div>
      {event.detail && (
        <p
          className={`pl-5 text-xs text-muted-foreground whitespace-pre-wrap break-words ${
            expanded ? '' : 'line-clamp-2'
          }`}
        >
          {event.detail}
        </p>
      )}
      {expanded && meta && (
        <pre className="ml-5 rounded bg-muted/50 p-2 text-[11px] text-muted-foreground whitespace-pre-wrap break-words">
          {meta}
        </pre>
      )}
    </div>
  )
}

/**
 * Live AI-activity panel: what the AI is doing right now (running
 * enrichers with elapsed timers), what it just did (tool calls,
 * reasoning, reviews, completions), and stop controls for both.
 */
export const ActivityPanel = memo(function ActivityPanel() {
  const { canEdit } = usePermissions()
  const { confirm } = useConfirm()
  const sketchId = useCollectionStore((s) => s.sketchId)
  const queryClient = useQueryClient()
  const { events, runningJobs, aiWorking, stopRequested, isLoading } =
    useActivity(sketchId ?? undefined)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [openExecution, setOpenExecution] = useState<{
    executionId: string
    flowName?: string
  } | null>(null)
  const [stoppingJobId, setStoppingJobId] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now())
  const bottomRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (runningJobs.length === 0) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [runningJobs.length])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [events.length])

  const invalidate = () => {
    if (sketchId) {
      queryClient.invalidateQueries({
        queryKey: queryKeys.activity.bySketch(sketchId)
      })
    }
  }

  const cancelMutation = useMutation({
    mutationFn: (job: RunningJob) =>
      activityService.cancelJob(sketchId as string, job.id),
    onMutate: (job) => setStoppingJobId(job.id),
    onSuccess: (_data, job) => {
      toast.success(`Stopped ${job.enricher_name}`)
      invalidate()
    },
    onError: (error) => {
      toast.error(
        error instanceof Error ? error.message : 'Failed to stop the job.'
      )
    },
    onSettled: () => setStoppingJobId(null)
  })

  const [retryingJobId, setRetryingJobId] = useState<string | null>(null)
  const retryMutation = useMutation({
    mutationFn: (jobId: string) =>
      investigationRecordsService.retryJob(sketchId as string, jobId),
    onMutate: (jobId) => setRetryingJobId(jobId),
    onSuccess: () => {
      toast.success('Retry launched.')
      invalidate()
      queryClient.invalidateQueries({ queryKey: ['executed-enrichers', sketchId] })
      queryClient.invalidateQueries({ queryKey: ['jobs', sketchId] })
      queryClient.invalidateQueries({ queryKey: ['review-queue', sketchId] })
    },
    onError: (error) => {
      toast.error(
        error instanceof Error ? error.message : 'Retry failed.'
      )
    },
    onSettled: () => setRetryingJobId(null)
  })

  const stopAllMutation = useMutation({
    mutationFn: () => activityService.stopAll(sketchId as string),
    onSuccess: (data) => {
      toast.success(
        data.cancelled_count > 0
          ? `Stopped all AI work (${data.cancelled_count} job(s) cancelled)`
          : 'AI work stopped — automatic follow-ups are paused'
      )
      invalidate()
    },
    onError: (error) => {
      toast.error(
        error instanceof Error ? error.message : 'Failed to stop AI work.'
      )
    }
  })

  const handleStopAll = async () => {
    const confirmed = await confirm({
      title: 'Stop all AI work?',
      message:
        'Every queued and running enricher on this sketch will be cancelled, and automatic follow-ups (prerequisite workflows, post-enrichment reviews, further chat tool rounds) will pause until you launch an enricher or send a chat message. Data already collected is kept.'
    })
    if (confirmed) stopAllMutation.mutate()
  }

  if (!sketchId) {
    return (
      <div className="p-3 text-xs text-muted-foreground">
        Open a sketch to see AI activity.
      </div>
    )
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="p-3 pb-2 space-y-2">
        <div className="flex items-center gap-2">
          <span
            className={`h-2 w-2 rounded-full shrink-0 ${
              aiWorking ? 'bg-emerald-500 animate-pulse' : 'bg-muted-foreground/40'
            }`}
          />
          <p className="text-xs font-medium">
            {aiWorking
              ? `AI working — ${runningJobs.length} running`
              : 'AI idle'}
          </p>
          {canEdit && (
            <Button
              variant="outline"
              size="sm"
              className="ml-auto h-6 px-2 text-[11px] text-destructive hover:text-destructive"
              disabled={stopAllMutation.isPending}
              onClick={handleStopAll}
            >
              <OctagonX className="h-3 w-3" /> Stop all AI work
            </Button>
          )}
        </div>
        {stopRequested && (
          <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-2 text-[11px] text-destructive">
            AI work was stopped. Automatic follow-ups stay paused until
            you launch an enricher or send a chat message.
          </div>
        )}
        {runningJobs.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-[11px] font-medium text-muted-foreground uppercase tracking-wide">
              Running now
            </p>
            {runningJobs.map((job) => (
              <RunningJobRow
                key={job.id}
                job={job}
                now={now}
                canEdit={canEdit}
                stopping={stoppingJobId === job.id}
                onStop={(j) => cancelMutation.mutate(j)}
              />
            ))}
          </div>
        )}
      </div>
      <ScrollArea className="flex-1 min-h-0">
        <div className="p-3 pt-1 space-y-1.5">
          {isLoading && events.length === 0 && (
            <p className="text-xs text-muted-foreground">Loading activity…</p>
          )}
          {!isLoading && events.length === 0 && (
            <p className="text-xs text-muted-foreground">
              No AI activity yet. Enrichment runs, chat tool calls, and
              AI reviews will appear here as they happen.
            </p>
          )}
          {events.map((event) => (
            <ActivityRow
              key={event.id}
              event={event}
              expanded={expandedId === event.id}
              canEdit={canEdit}
              retrying={retryingJobId === event.job_id}
              onToggle={(id) =>
                setExpandedId((prev) => (prev === id ? null : id))
              }
              onRetryJob={(jobId) => retryMutation.mutate(jobId)}
              onViewExecution={(executionId, flowName) =>
                setOpenExecution({ executionId, flowName })
              }
            />
          ))}
          <div ref={bottomRef} />
        </div>
      </ScrollArea>
      <FlowExecutionDialog
        executionId={openExecution?.executionId ?? null}
        flowName={openExecution?.flowName}
        onClose={() => setOpenExecution(null)}
      />
    </div>
  )
})
