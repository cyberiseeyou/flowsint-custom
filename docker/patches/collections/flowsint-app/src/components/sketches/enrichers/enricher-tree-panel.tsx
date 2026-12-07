import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileText,
  GitBranch,
  Loader2,
  PencilLine,
  RefreshCw,
  RotateCcw,
  Search,
  Wrench
} from 'lucide-react'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  lineageService,
  type EnricherGroup,
  type EnricherRun,
  type TreeNodeSummary
} from '@/api/lineage-service'
import { investigationRecordsService } from '@/api/investigation-records-service'
import { queryKeys } from '@/api/query-keys'
import { useCollectionStore } from '@/stores/collection-store'
import { useCoordinationStore } from '@/stores/coordination-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useGraphStore } from '@/stores/graph-store'
import {
  filterEnricherTree,
  groupRunsByPair,
  hasActiveJobs,
  pairKey,
  pairStatusCounts,
  runKey,
  type SettledPair
} from './enricher-tree-transform'

const STATUS_VARIANT: Record<string, 'default' | 'secondary' | 'destructive' | 'outline'> = {
  succeeded: 'default',
  incomplete: 'secondary',
  failed: 'destructive',
  cancelled: 'outline',
  running: 'secondary',
  queued: 'outline'
}

/** Run/pair rows rendered before the "Show more" step. */
const PAGE_SIZE = 25

const formatWhen = (iso: string | null): string => {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit'
  })
}

function NodeRow({
  node,
  updated,
  onFocus
}: {
  node: TreeNodeSummary
  updated?: boolean
  onFocus: (node: TreeNodeSummary) => void
}) {
  const focusable = Boolean(node.uuid || node.element_id)
  const content = (
    <>
      {node.is_record_document ? (
        <FileText className="h-3 w-3 shrink-0 opacity-50" />
      ) : updated ? (
        <PencilLine className="h-3 w-3 shrink-0 opacity-50" />
      ) : (
        <GitBranch className="h-3 w-3 shrink-0 opacity-50" />
      )}
      <span className="min-w-0 flex-1 truncate">{node.label}</span>
      <span className="shrink-0 text-[10px] uppercase tracking-wide opacity-50">
        {node.type}
      </span>
      {node.is_record_document && (
        <span className="shrink-0 text-[10px] opacity-50">record</span>
      )}
      {updated && <span className="shrink-0 text-[10px] opacity-50">updated</span>}
    </>
  )
  if (!focusable) {
    return (
      <div
        className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs opacity-60"
        title="No durable uuid — cannot focus this node in the graph"
      >
        {content}
      </div>
    )
  }
  return (
    <button
      type="button"
      onClick={() => onFocus(node)}
      className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs hover:bg-accent"
      title={node.is_record_document ? 'Record/leads document' : 'Focus in graph'}
    >
      {content}
    </button>
  )
}

function RunRow({
  run,
  expanded,
  onToggle,
  onFocus,
  onEvidence,
  onRetry,
  retrying
}: {
  run: EnricherRun
  expanded: boolean
  onToggle: () => void
  onFocus: (node: TreeNodeSummary) => void
  onEvidence: (run: EnricherRun) => void
  onRetry: (run: EnricherRun) => void
  retrying: boolean
}) {
  const target = run.target
  const unchecked = run.sources_unchecked
    .map((entry) => entry.source + (entry.reason ? ` (${entry.reason})` : ''))
    .join('; ')
  return (
    <div className="ml-4 border-l pl-2">
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-center gap-1.5 rounded px-1 py-1 text-left text-xs hover:bg-accent"
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 opacity-60" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 opacity-60" />
        )}
        <span className="min-w-0 flex-1 truncate font-medium">
          {target ? target.label : 'Unknown target'}
        </span>
        {target?.type && (
          <span className="shrink-0 text-[10px] uppercase tracking-wide opacity-50">
            {target.type}
          </span>
        )}
        <Badge
          variant={STATUS_VARIANT[run.status] ?? 'outline'}
          className="shrink-0 text-[10px]"
        >
          {run.status}
        </Badge>
        <Badge variant="outline" className="shrink-0 text-[10px]" title="Settled: this pair executed and never re-runs (Track H1)">
          executed
        </Badge>
        {run.retryable && run.is_latest && (
          <Badge variant="destructive" className="shrink-0 text-[10px]">
            retryable
          </Badge>
        )}
        <span className="shrink-0 tabular-nums opacity-70">
          +{run.created_count}
          {run.updated_count > 0 && <> · ~{run.updated_count}</>}
        </span>
      </button>
      <div className="flex flex-wrap items-center gap-x-2 px-1 pb-1 text-[10px] opacity-60">
        <span>{formatWhen(run.started_at)}</span>
        {run.run_count > 1 && (
          <span title="Jobs recorded for this enricher/target pair">
            run {run.is_latest ? 'latest' : 'earlier'} of {run.run_count}
          </span>
        )}
        <span>edges created: {run.created_edges}</span>
        {run.record_documents > 0 && (
          <span>{run.record_documents} record doc{run.record_documents === 1 ? '' : 's'}</span>
        )}
        <span title={
          run.basis === 'recorded'
            ? 'Created nodes recorded exactly at job completion'
            : 'Created nodes reconstructed from provenance + timing'
        }>
          {run.basis}
        </span>
        {target && (target.uuid || target.element_id) && (
          <button
            type="button"
            className="underline underline-offset-2 hover:opacity-100"
            onClick={() => onFocus(target)}
          >
            focus target
          </button>
        )}
        {run.evidence_id && (
          <button
            type="button"
            className="underline underline-offset-2 hover:opacity-100"
            onClick={() => onEvidence(run)}
            title="Open this run's automatic evidence in Details → Evidence"
          >
            evidence
          </button>
        )}
        {run.retryable && run.is_latest && (
          <button
            type="button"
            className="inline-flex items-center gap-0.5 underline underline-offset-2 hover:opacity-100 disabled:opacity-40"
            disabled={retrying}
            onClick={() => onRetry(run)}
            title="Investigator retry of this failed job (the only re-run path)"
          >
            <RotateCcw className="h-2.5 w-2.5" /> retry
          </button>
        )}
      </div>
      {run.status === 'incomplete' && run.outcome_reason && (
        <p className="px-1 pb-1 text-[11px] opacity-70" title={run.outcome_reason}>
          Incomplete: {run.outcome_reason}
          {unchecked && <> — unchecked: {unchecked}</>}
        </p>
      )}
      {run.status === 'failed' && run.error && (
        <p className="px-1 pb-1 text-[11px] text-destructive" title={run.error}>
          Failed: {run.error.length > 160 ? `${run.error.slice(0, 160)}…` : run.error}
        </p>
      )}
      {expanded && (
        <div className="pb-1">
          {run.created_nodes.length === 0 && run.updated_nodes.length === 0 ? (
            <p className="px-2 py-1 text-xs opacity-60">
              {run.status === 'failed'
                ? 'This run failed before creating or updating nodes. Its attempt evidence records the error and sources tried.'
                : 'No nodes created or updated by this run. Its evidence record still documents what was checked.'}
            </p>
          ) : (
            <>
              {run.created_nodes.map((node) => (
                <NodeRow
                  key={`${run.job_id}-c-${node.uuid ?? node.element_id ?? node.label}`}
                  node={node}
                  onFocus={onFocus}
                />
              ))}
              {run.updated_nodes.map((node) => (
                <NodeRow
                  key={`${run.job_id}-u-${node.uuid ?? node.element_id ?? node.label}`}
                  node={node}
                  updated
                  onFocus={onFocus}
                />
              ))}
            </>
          )}
        </div>
      )}
    </div>
  )
}

function PairRow({
  pair,
  expanded,
  onToggle,
  expandedRuns,
  onToggleRun,
  onFocus,
  onEvidence,
  onRetry,
  retryingJobId
}: {
  pair: SettledPair
  expanded: boolean
  onToggle: () => void
  expandedRuns: Set<string>
  onToggleRun: (key: string) => void
  onFocus: (node: TreeNodeSummary) => void
  onEvidence: (run: EnricherRun) => void
  onRetry: (run: EnricherRun) => void
  retryingJobId: string | null
}) {
  const latest = pair.latest
  return (
    <div className="ml-2">
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-center gap-1.5 rounded px-1 py-1 text-left text-xs hover:bg-accent"
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 opacity-60" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 opacity-60" />
        )}
        <span className="min-w-0 flex-1 truncate font-medium">
          {pair.target ? pair.target.label : 'Unknown target'}
        </span>
        <Badge
          variant={STATUS_VARIANT[latest.last_status] ?? 'outline'}
          className="shrink-0 text-[10px]"
        >
          {latest.last_status}
        </Badge>
        <Badge variant="outline" className="shrink-0 text-[10px]" title="Settled pair: executed once, never re-runs (Track H1)">
          settled{pair.runCount > 1 ? ` · ${pair.runCount} runs` : ''}
        </Badge>
        {pair.retryable && (
          <Badge variant="destructive" className="shrink-0 text-[10px]">
            retryable
          </Badge>
        )}
        <span className="shrink-0 tabular-nums opacity-70">
          +{pair.totalCreated}
          {pair.totalUpdated > 0 && <> · ~{pair.totalUpdated}</>}
        </span>
      </button>
      {expanded &&
        pair.runs.map((run) => (
          <RunRow
            key={runKey(run)}
            run={run}
            expanded={expandedRuns.has(runKey(run))}
            onToggle={() => onToggleRun(runKey(run))}
            onFocus={onFocus}
            onEvidence={onEvidence}
            onRetry={onRetry}
            retrying={retryingJobId === run.job_id}
          />
        ))}
    </div>
  )
}

function EnricherGroupRow({
  group,
  expanded,
  onToggle,
  settledView,
  expandedPairs,
  onTogglePair,
  expandedRuns,
  onToggleRun,
  visibleLimit,
  onShowMore,
  onFocus,
  onEvidence,
  onRetry,
  retryingJobId
}: {
  group: EnricherGroup
  expanded: boolean
  onToggle: () => void
  settledView: boolean
  expandedPairs: Set<string>
  onTogglePair: (key: string) => void
  expandedRuns: Set<string>
  onToggleRun: (key: string) => void
  visibleLimit: number
  onShowMore: () => void
  onFocus: (node: TreeNodeSummary) => void
  onEvidence: (run: EnricherRun) => void
  onRetry: (run: EnricherRun) => void
  retryingJobId: string | null
}) {
  const pairs = useMemo(() => groupRunsByPair(group), [group])
  const counts = useMemo(() => pairStatusCounts(pairs), [pairs])
  const statusSummary = Object.entries(counts)
    .map(([status, count]) => `${count} ${status}`)
    .join(' · ')
  const visiblePairs = pairs.slice(0, visibleLimit)
  const visibleRuns = group.runs.slice(0, visibleLimit)
  const hiddenCount = settledView
    ? pairs.length - visiblePairs.length
    : group.runs.length - visibleRuns.length
  return (
    <div className="border-b last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-center gap-1.5 px-2 py-2 text-left text-xs hover:bg-accent"
      >
        {expanded ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-60" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" />
        )}
        <Wrench className="h-3.5 w-3.5 shrink-0 opacity-60" />
        <span className="min-w-0 flex-1 truncate font-medium">{group.enricher}</span>
        <span className="shrink-0 tabular-nums opacity-70">
          {group.settled_pairs} settled · +{group.total_created}
          {group.total_updated > 0 && <> · ~{group.total_updated}</>}
        </span>
      </button>
      <p className="px-3 pb-1.5 text-[10px] opacity-60">
        {group.jobs_count} job{group.jobs_count === 1 ? '' : 's'} · {group.runs_count} run
        {group.runs_count === 1 ? '' : 's'}
        {statusSummary && <> · {statusSummary}</>}
        {group.retryable_pairs > 0 && (
          <> · {group.retryable_pairs} retryable</>
        )}
      </p>
      {expanded && (
        <>
          {settledView
            ? visiblePairs.map((pair) => (
                <PairRow
                  key={pair.key}
                  pair={pair}
                  expanded={expandedPairs.has(pair.key)}
                  onToggle={() => onTogglePair(pair.key)}
                  expandedRuns={expandedRuns}
                  onToggleRun={onToggleRun}
                  onFocus={onFocus}
                  onEvidence={onEvidence}
                  onRetry={onRetry}
                  retryingJobId={retryingJobId}
                />
              ))
            : visibleRuns.map((run) => (
                <RunRow
                  key={runKey(run)}
                  run={run}
                  expanded={expandedRuns.has(runKey(run))}
                  onToggle={() => onToggleRun(runKey(run))}
                  onFocus={onFocus}
                  onEvidence={onEvidence}
                  onRetry={onRetry}
                  retrying={retryingJobId === run.job_id}
                />
              ))}
          {hiddenCount > 0 && (
            <button
              type="button"
              onClick={onShowMore}
              className="px-3 py-1.5 text-[11px] underline underline-offset-2 opacity-70 hover:opacity-100"
            >
              Show {Math.min(hiddenCount, PAGE_SIZE * 2)} more ({hiddenCount} hidden)
            </button>
          )}
        </>
      )}
    </div>
  )
}

/**
 * Enricher tree: enricher -> settled pair / run -> created and
 * updated nodes. Clicking a node selects and centers it in the
 * graph; a run's evidence link opens Details → Evidence on the
 * run's target. Polls only while queued/running jobs exist.
 * Groups start collapsed; long run lists page in incrementally.
 */
export function EnricherTreePanel() {
  const sketchId = useCollectionStore((s) => s.sketchId)
  const [filter, setFilter] = useState('')
  const [settledView, setSettledView] = useState(true)
  const [manualExpandedGroups, setManualExpandedGroups] = useState<Set<string>>(new Set())
  const [manualCollapsedGroups, setManualCollapsedGroups] = useState<Set<string>>(new Set())
  const [expandedPairs, setExpandedPairs] = useState<Set<string>>(new Set())
  const [collapsedPairs, setCollapsedPairs] = useState<Set<string>>(new Set())
  const [expandedRuns, setExpandedRuns] = useState<Set<string>>(new Set())
  const [collapsedRuns, setCollapsedRuns] = useState<Set<string>>(new Set())
  const [visibleLimits, setVisibleLimits] = useState<Record<string, number>>({})
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null)

  const nodes = useGraphStore((s) => s.nodes)
  const filteredNodes = useGraphStore((s) => s.filteredNodes)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)
  const setSelectedNodes = useGraphStore((s) => s.setSelectedNodes)
  const centerOnNode = useGraphControls((s) => s.centerOnNode)
  const setView = useGraphControls((s) => s.setView)
  const setInspectorTab = useCoordinationStore((s) => s.setInspectorTab)

  const query = useQuery({
    queryKey: queryKeys.enricherTree.bySketch(sketchId as string),
    queryFn: () => lineageService.getEnricherTree(sketchId as string),
    enabled: !!sketchId,
    refetchInterval: (current) =>
      hasActiveJobs(current.state.data?.enrichers ?? []) ? 5000 : false
  })

  const { groups, autoExpandGroups, autoExpandRuns } = useMemo(
    () => filterEnricherTree(query.data?.enrichers ?? [], filter),
    [query.data, filter]
  )

  const isGroupExpanded = (name: string): boolean => {
    if (manualCollapsedGroups.has(name)) return false
    return manualExpandedGroups.has(name) || autoExpandGroups.has(name)
  }

  const toggleGroup = (name: string) => {
    const expanded = isGroupExpanded(name)
    setManualExpandedGroups((prev) => {
      const next = new Set(prev)
      if (expanded) next.delete(name)
      else next.add(name)
      return next
    })
    setManualCollapsedGroups((prev) => {
      const next = new Set(prev)
      if (expanded) next.add(name)
      else next.delete(name)
      return next
    })
  }

  const effectiveExpandedRuns = useMemo(() => {
    const merged = new Set(expandedRuns)
    for (const key of autoExpandRuns) merged.add(key)
    for (const key of collapsedRuns) merged.delete(key)
    return merged
  }, [expandedRuns, autoExpandRuns, collapsedRuns])

  const effectiveExpandedPairs = useMemo(() => {
    const merged = new Set(expandedPairs)
    if (autoExpandRuns.size > 0) {
      for (const group of groups) {
        for (const run of group.runs) {
          if (autoExpandRuns.has(runKey(run))) merged.add(pairKey(run))
        }
      }
    }
    for (const key of collapsedPairs) merged.delete(key)
    return merged
  }, [expandedPairs, autoExpandRuns, groups, collapsedPairs])

  const togglePair = (key: string) => {
    const expanded = effectiveExpandedPairs.has(key)
    setExpandedPairs((prev) => {
      const next = new Set(prev)
      if (expanded) next.delete(key)
      else next.add(key)
      return next
    })
    setCollapsedPairs((prev) => {
      const next = new Set(prev)
      if (expanded) next.add(key)
      else next.delete(key)
      return next
    })
  }

  const toggleRun = (key: string) => {
    const expanded = effectiveExpandedRuns.has(key)
    setExpandedRuns((prev) => {
      const next = new Set(prev)
      if (expanded) next.delete(key)
      else next.add(key)
      return next
    })
    setCollapsedRuns((prev) => {
      const next = new Set(prev)
      if (expanded) next.add(key)
      else next.delete(key)
      return next
    })
  }

  const focusSummary = (
    summary: TreeNodeSummary | null,
    options?: { evidence?: boolean }
  ): boolean => {
    if (!summary || (!summary.uuid && !summary.element_id)) {
      toast.error('This entry has no graph node to focus.')
      return false
    }
    const node = nodes.find(
      (candidate) =>
        (summary.uuid !== null && candidate.uuid === summary.uuid) ||
        (summary.element_id !== null && candidate.id === summary.element_id) ||
        (summary.uuid !== null && candidate.id === summary.uuid)
    )
    if (!node) {
      toast.error(
        `"${summary.label}" is not in the current graph — it may have been merged, excluded, or removed. Refresh the tree to re-check.`
      )
      return false
    }
    setView('graph')
    setCurrentNodeId(node.id)
    setSelectedNodes([node])
    if (typeof node.x === 'number' && typeof node.y === 'number') {
      centerOnNode(node.x, node.y)
    }
    if (options?.evidence) setInspectorTab('evidence')
    if (!filteredNodes.some((candidate) => candidate.id === node.id)) {
      toast.info(
        `"${summary.label}" is selected but hidden by the current graph filters or declutter settings.`
      )
    }
    return true
  }

  const openEvidence = (run: EnricherRun) => {
    const candidates = [
      run.target,
      run.created_nodes[0] ?? null,
      run.updated_nodes[0] ?? null
    ]
    for (const candidate of candidates) {
      if (candidate && focusSummary(candidate, { evidence: true })) return
    }
    toast.info(
      run.evidence_id
        ? `Run evidence ${run.evidence_id.slice(0, 8)}… exists, but none of its nodes are in the current graph to open it from.`
        : 'This run has no automatic evidence record yet.'
    )
  }

  const retryRun = async (run: EnricherRun) => {
    if (!sketchId) return
    setRetryingJobId(run.job_id)
    try {
      await investigationRecordsService.retryJob(sketchId, run.job_id)
      toast.success('Retry launched for the failed job.')
      await query.refetch()
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Retry failed to launch.'
      )
    } finally {
      setRetryingJobId(null)
    }
  }

  if (!sketchId) {
    return <p className="p-3 text-xs opacity-60">No sketch selected.</p>
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b p-2">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 opacity-50" />
          <Input
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter enrichers, targets, statuses, nodes…"
            className="h-8 pl-7 text-xs"
          />
        </div>
        <Button
          variant={settledView ? 'secondary' : 'ghost'}
          size="sm"
          className="h-8 shrink-0 text-[11px]"
          onClick={() => setSettledView((value) => !value)}
          title="Group runs into settled (enricher, target) pairs"
        >
          Settled pairs
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8 shrink-0"
          onClick={() => query.refetch()}
          title="Refresh"
        >
          <RefreshCw className="h-3.5 w-3.5" />
        </Button>
      </div>
      {query.data?.stats && (
        <p className="border-b px-3 py-1.5 text-[10px] opacity-60">
          {query.data.stats.job_count} jobs · {query.data.stats.node_count} nodes ·
          lineage depth {query.data.stats.max_depth} ·{' '}
          {query.data.stats.orphan_count} orphan
          {query.data.stats.orphan_count === 1 ? '' : 's'}
          {hasActiveJobs(query.data.enrichers) && ' · running…'}
        </p>
      )}
      {query.data?.truncated && (
        <p className="flex items-center gap-1.5 border-b px-3 py-1.5 text-[11px] text-amber-600 dark:text-amber-400">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          Job history truncated at {query.data.job_limit} jobs — older runs are
          not shown in this tree.
        </p>
      )}
      <ScrollArea className="min-h-0 flex-1">
        {query.isLoading ? (
          <p className="flex items-center gap-2 p-3 text-xs opacity-60">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading enricher tree…
          </p>
        ) : query.isError ? (
          <div className="p-3 text-xs">
            <p className="text-destructive">Failed to load the enricher tree.</p>
            <p className="mt-1 opacity-70">
              {query.error instanceof Error
                ? query.error.message
                : 'Unknown error.'}
            </p>
            <Button
              size="sm"
              variant="outline"
              className="mt-2 h-7 text-xs"
              onClick={() => query.refetch()}
            >
              <RefreshCw className="mr-1 h-3 w-3" /> Retry
            </Button>
          </div>
        ) : groups.length === 0 ? (
          <p className="p-3 text-xs opacity-60">
            {filter
              ? 'No enrichers, targets, or nodes match the filter.'
              : 'No enricher runs yet for this sketch.'}
          </p>
        ) : (
          groups.map((group) => (
            <EnricherGroupRow
              key={group.enricher}
              group={group}
              expanded={isGroupExpanded(group.enricher)}
              onToggle={() => toggleGroup(group.enricher)}
              settledView={settledView}
              expandedPairs={effectiveExpandedPairs}
              onTogglePair={togglePair}
              expandedRuns={effectiveExpandedRuns}
              onToggleRun={toggleRun}
              visibleLimit={visibleLimits[group.enricher] ?? PAGE_SIZE}
              onShowMore={() =>
                setVisibleLimits((prev) => ({
                  ...prev,
                  [group.enricher]: (prev[group.enricher] ?? PAGE_SIZE) + PAGE_SIZE * 2
                }))
              }
              onFocus={(node) => focusSummary(node)}
              onEvidence={openEvidence}
              onRetry={retryRun}
              retryingJobId={retryingJobId}
            />
          ))
        )}
      </ScrollArea>
    </div>
  )
}
