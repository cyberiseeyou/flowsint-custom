import type {
  EnricherGroup,
  EnricherRun,
  TreeNodeSummary
} from '@/api/lineage-service'

/**
 * Pure transforms for the enricher tree panel: filtering with
 * recomputed counts, settled-pair grouping (Track H1), and
 * active-job detection for poll gating. Kept free of React so
 * the behavior is unit-testable.
 */

/** Stable identity for one run entry (job + canonical target). */
export const runKey = (run: EnricherRun): string =>
  `${run.job_id}:${run.canonical_target_uuid ?? run.target?.uuid ?? 'none'}`

/** Settled-pair identity: one (enricher, canonical target) pair. */
export const pairKey = (run: EnricherRun): string =>
  run.canonical_target_uuid ?? run.target?.uuid ?? run.job_id

export interface FilteredTree {
  groups: EnricherGroup[]
  /** Enricher names to auto-expand for the current filter. */
  autoExpandGroups: Set<string>
  /** Run keys to auto-expand (runs containing node matches). */
  autoExpandRuns: Set<string>
}

const includes = (value: string | null | undefined, needle: string): boolean =>
  (value ?? '').toLowerCase().includes(needle)

const nodeMatches = (node: TreeNodeSummary, needle: string): boolean =>
  includes(node.label, needle) ||
  includes(node.type, needle) ||
  includes(node.uuid, needle) ||
  includes(node.element_id, needle)

const runTextMatches = (run: EnricherRun, needle: string): boolean => {
  if (
    includes(run.target?.label, needle) ||
    includes(run.target?.type, needle) ||
    includes(run.target?.uuid, needle) ||
    includes(run.canonical_target_uuid, needle) ||
    includes(run.status, needle) ||
    includes(run.last_status, needle) ||
    includes(run.job_id, needle) ||
    includes(run.outcome_reason, needle) ||
    includes(run.error, needle) ||
    includes(run.evidence_id, needle)
  ) {
    return true
  }
  if (run.sources_checked.some((source) => includes(source, needle))) return true
  if (
    run.sources_unchecked.some(
      (entry) => includes(entry.source, needle) || includes(entry.reason, needle)
    )
  ) {
    return true
  }
  return run.suggested_prerequisites.some((name) => includes(name, needle))
}

const recountRun = (
  run: EnricherRun,
  created: TreeNodeSummary[],
  updated: TreeNodeSummary[]
): EnricherRun => {
  const entityCount = created.filter((node) => !node.is_record_document).length
  return {
    ...run,
    created_nodes: created,
    created_count: entityCount,
    created_total: created.length,
    record_documents: created.length - entityCount,
    updated_nodes: updated,
    updated_count: updated.length
  }
}

const latestOfPair = (runs: EnricherRun[]): EnricherRun =>
  runs.find((run) => run.is_latest) ??
  [...runs].sort((a, b) =>
    (b.finished_at ?? b.started_at ?? '').localeCompare(
      a.finished_at ?? a.started_at ?? ''
    )
  )[0]

const recountGroup = (group: EnricherGroup, runs: EnricherRun[]): EnricherGroup => {
  const pairs = new Map<string, EnricherRun[]>()
  for (const run of runs) {
    const key = pairKey(run)
    pairs.set(key, [...(pairs.get(key) ?? []), run])
  }
  return {
    ...group,
    runs,
    runs_count: runs.length,
    jobs_count: new Set(runs.map((run) => run.job_id)).size,
    total_created: runs.reduce((sum, run) => sum + run.created_count, 0),
    total_updated: runs.reduce((sum, run) => sum + run.updated_count, 0),
    total_record_documents: runs.reduce(
      (sum, run) => sum + run.record_documents,
      0
    ),
    settled_pairs: pairs.size,
    retryable_pairs: [...pairs.values()].filter(
      (pairRuns) => latestOfPair(pairRuns).retryable
    ).length
  }
}

/**
 * Filter the tree by a free-text needle.
 *
 * Searchable: enricher name, target label/type/uuid, run
 * status, outcome reason / error, sources, and created/updated
 * node label/type/uuid. An enricher-name or run-text match
 * keeps the run whole; a node match narrows the run to the
 * matching nodes. Counts are recomputed from what remains
 * visible, and matches report which groups/runs to auto-expand.
 */
export function filterEnricherTree(
  groups: EnricherGroup[],
  filter: string
): FilteredTree {
  const needle = filter.trim().toLowerCase()
  const autoExpandGroups = new Set<string>()
  const autoExpandRuns = new Set<string>()
  if (!needle) {
    return { groups, autoExpandGroups, autoExpandRuns }
  }
  const filtered: EnricherGroup[] = []
  for (const group of groups) {
    const enricherMatch = includes(group.enricher, needle)
    const runs: EnricherRun[] = []
    for (const run of group.runs) {
      const createdMatches = run.created_nodes.filter((node) =>
        nodeMatches(node, needle)
      )
      const updatedMatches = run.updated_nodes.filter((node) =>
        nodeMatches(node, needle)
      )
      const hasNodeMatch = createdMatches.length > 0 || updatedMatches.length > 0
      if (enricherMatch || runTextMatches(run, needle)) {
        runs.push(run)
        if (hasNodeMatch) autoExpandRuns.add(runKey(run))
      } else if (hasNodeMatch) {
        runs.push(recountRun(run, createdMatches, updatedMatches))
        autoExpandRuns.add(runKey(run))
      }
    }
    if (runs.length > 0) {
      filtered.push(recountGroup(group, runs))
      autoExpandGroups.add(group.enricher)
    }
  }
  return { groups: filtered, autoExpandGroups, autoExpandRuns }
}

export interface SettledPair {
  key: string
  enricher: string
  target: TreeNodeSummary | null
  canonicalTargetUuid: string | null
  /** The pair's latest run (settled verdict carrier). */
  latest: EnricherRun
  /** All runs for the pair, newest first. */
  runs: EnricherRun[]
  runCount: number
  retryable: boolean
  totalCreated: number
  totalUpdated: number
}

/**
 * Group one enricher's runs into settled (enricher, target)
 * pairs. Under the no-rerun rule a pair executes once (plus
 * investigator retries of failures), so the pair row carries
 * the settled verdict and expands into its run history.
 */
export function groupRunsByPair(group: EnricherGroup): SettledPair[] {
  const byPair = new Map<string, EnricherRun[]>()
  for (const run of group.runs) {
    const key = pairKey(run)
    byPair.set(key, [...(byPair.get(key) ?? []), run])
  }
  const pairs: SettledPair[] = []
  for (const [key, runs] of byPair) {
    const sorted = [...runs].sort((a, b) =>
      (b.started_at ?? '').localeCompare(a.started_at ?? '')
    )
    const latest = latestOfPair(sorted)
    pairs.push({
      key,
      enricher: group.enricher,
      target: latest.target,
      canonicalTargetUuid: latest.canonical_target_uuid,
      latest,
      runs: sorted,
      runCount: latest.run_count || sorted.length,
      retryable: latest.retryable,
      totalCreated: sorted.reduce((sum, run) => sum + run.created_count, 0),
      totalUpdated: sorted.reduce((sum, run) => sum + run.updated_count, 0)
    })
  }
  return pairs.sort((a, b) =>
    (b.latest.started_at ?? '').localeCompare(a.latest.started_at ?? '')
  )
}

/** True while any run is queued/running (the panel polls only then). */
export function hasActiveJobs(groups: EnricherGroup[]): boolean {
  return groups.some((group) =>
    group.runs.some(
      (run) => run.status === 'queued' || run.status === 'running'
    )
  )
}

/** Pair-level status tallies for group headers. */
export function pairStatusCounts(pairs: SettledPair[]): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const pair of pairs) {
    const status = pair.latest.last_status || pair.latest.status
    counts[status] = (counts[status] ?? 0) + 1
  }
  return counts
}
