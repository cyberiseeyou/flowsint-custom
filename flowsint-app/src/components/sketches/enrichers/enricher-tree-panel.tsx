import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ChevronDown,
  ChevronRight,
  FileText,
  GitBranch,
  Loader2,
  RefreshCw,
  Search,
  Wrench
} from 'lucide-react'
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
import { queryKeys } from '@/api/query-keys'
import { useCollectionStore } from '@/stores/collection-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useGraphStore } from '@/stores/graph-store'

const STATUS_VARIANT: Record<string, 'default' | 'secondary' | 'destructive' | 'outline'> = {
  succeeded: 'default',
  incomplete: 'secondary',
  failed: 'destructive',
  cancelled: 'outline',
  running: 'secondary',
  queued: 'outline'
}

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

function CreatedNodeRow({
  node,
  onFocus
}: {
  node: TreeNodeSummary
  onFocus: (uuid: string | null) => void
}) {
  return (
    <button
      type="button"
      onClick={() => onFocus(node.uuid)}
      className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs hover:bg-accent"
      title={node.is_record_document ? 'Record/leads document' : 'Focus in graph'}
    >
      {node.is_record_document ? (
        <FileText className="h-3 w-3 shrink-0 opacity-50" />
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
    </button>
  )
}

function RunRow({
  run,
  expanded,
  onToggle,
  onFocus
}: {
  run: EnricherRun
  expanded: boolean
  onToggle: () => void
  onFocus: (uuid: string | null) => void
}) {
  const target = run.target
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
        <span className="shrink-0 tabular-nums opacity-70">
          +{run.created_count}
        </span>
      </button>
      <div className="flex flex-wrap items-center gap-x-2 px-1 pb-1 text-[10px] opacity-60">
        <span>{formatWhen(run.started_at)}</span>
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
        {target?.uuid && (
          <button
            type="button"
            className="underline underline-offset-2 hover:opacity-100"
            onClick={() => onFocus(target.uuid)}
          >
            focus target
          </button>
        )}
      </div>
      {expanded && (
        <div className="pb-1">
          {run.created_nodes.length === 0 ? (
            <p className="px-2 py-1 text-xs opacity-60">
              No nodes created by this run.
            </p>
          ) : (
            run.created_nodes.map((node) => (
              <CreatedNodeRow
                key={`${run.job_id}-${node.uuid ?? node.label}`}
                node={node}
                onFocus={onFocus}
              />
            ))
          )}
        </div>
      )}
    </div>
  )
}

function EnricherGroupRow({
  group,
  expanded,
  onToggle,
  expandedRuns,
  onToggleRun,
  onFocus
}: {
  group: EnricherGroup
  expanded: boolean
  onToggle: () => void
  expandedRuns: Set<string>
  onToggleRun: (jobId: string) => void
  onFocus: (uuid: string | null) => void
}) {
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
          {group.runs_count} run{group.runs_count === 1 ? '' : 's'} · +{group.total_created}
        </span>
      </button>
      {expanded &&
        group.runs.map((run, index) => {
          const key = `${run.job_id}-${run.target?.uuid ?? index}`
          return (
            <RunRow
              key={key}
              run={run}
              expanded={expandedRuns.has(key)}
              onToggle={() => onToggleRun(key)}
              onFocus={onFocus}
            />
          )
        })}
    </div>
  )
}

/**
 * Enricher tree: enricher -> run/target -> created nodes.
 * Clicking a created node (or a run target) selects and centers
 * it in the graph. Polls every 5s while the tab is open so new
 * runs appear as jobs finish.
 */
export function EnricherTreePanel() {
  const sketchId = useCollectionStore((s) => s.sketchId)
  const [filter, setFilter] = useState('')
  const [collapsedEnrichers, setCollapsedEnrichers] = useState<Set<string>>(new Set())
  const [expandedRuns, setExpandedRuns] = useState<Set<string>>(new Set())

  const nodes = useGraphStore((s) => s.nodes)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)
  const setSelectedNodes = useGraphStore((s) => s.setSelectedNodes)
  const centerOnNode = useGraphControls((s) => s.centerOnNode)
  const setView = useGraphControls((s) => s.setView)

  const query = useQuery({
    queryKey: queryKeys.enricherTree.bySketch(sketchId as string),
    queryFn: () => lineageService.getEnricherTree(sketchId as string),
    enabled: !!sketchId,
    refetchInterval: 5000
  })

  const focusNode = (uuid: string | null) => {
    if (!uuid) return
    const node = nodes.find((n) => n.uuid === uuid)
    if (!node) return
    setView('graph')
    setCurrentNodeId(node.id)
    setSelectedNodes([node])
    if (typeof node.x === 'number' && typeof node.y === 'number') {
      centerOnNode(node.x, node.y)
    }
  }

  const groups = useMemo(() => {
    const all = query.data?.enrichers ?? []
    const needle = filter.trim().toLowerCase()
    if (!needle) return all
    return all
      .map((group) => {
        if (group.enricher.toLowerCase().includes(needle)) return group
        const runs = group.runs
          .map((run) => ({
            ...run,
            created_nodes: run.created_nodes.filter((n) =>
              n.label.toLowerCase().includes(needle)
            )
          }))
          .filter(
            (run) =>
              run.created_nodes.length > 0 ||
              (run.target?.label ?? '').toLowerCase().includes(needle)
          )
        return runs.length ? { ...group, runs } : null
      })
      .filter((g): g is EnricherGroup => g !== null)
  }, [query.data, filter])

  const toggleEnricher = (name: string) =>
    setCollapsedEnrichers((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })

  const toggleRun = (key: string) =>
    setExpandedRuns((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })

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
            placeholder="Filter enrichers or nodes…"
            className="h-8 pl-7 text-xs"
          />
        </div>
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
        </p>
      )}
      <ScrollArea className="min-h-0 flex-1">
        {query.isLoading ? (
          <p className="flex items-center gap-2 p-3 text-xs opacity-60">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading enricher tree…
          </p>
        ) : query.isError ? (
          <p className="p-3 text-xs text-destructive">
            Failed to load the enricher tree.
          </p>
        ) : groups.length === 0 ? (
          <p className="p-3 text-xs opacity-60">
            {filter
              ? 'No enrichers or nodes match the filter.'
              : 'No enricher runs yet for this sketch.'}
          </p>
        ) : (
          groups.map((group) => (
            <EnricherGroupRow
              key={group.enricher}
              group={group}
              expanded={!collapsedEnrichers.has(group.enricher) || !!filter}
              onToggle={() => toggleEnricher(group.enricher)}
              expandedRuns={expandedRuns}
              onToggleRun={toggleRun}
              onFocus={focusNode}
            />
          ))
        )}
      </ScrollArea>
    </div>
  )
}
