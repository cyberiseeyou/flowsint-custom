import { fetchWithAuth } from './api'
import type { LineageResponse } from '@/components/sketches/graph/utils/layouts'

export type { LineageResponse, LineageEntry } from '@/components/sketches/graph/utils/layouts'

export interface TreeNodeSummary {
  uuid: string | null
  /** Graph element id — focus fallback when uuid does not resolve. */
  element_id: string | null
  label: string
  type: string
  is_record_document: boolean
  basis?: string
}

export interface UncheckedSource {
  source: string
  reason: string | null
}

export interface EnricherRun {
  job_id: string
  target: TreeNodeSummary | null
  /** Canonical (post-merge) target uuid for the settled pair. */
  canonical_target_uuid: string | null
  status: string
  /** Track H1 settled state — a listed run always executed. */
  state: 'executed'
  last_status: string
  /** True only when this run failed (investigator may retry). */
  retryable: boolean
  /** Jobs recorded for this (enricher, canonical target) pair. */
  run_count: number
  /** True when this job is the pair's latest. */
  is_latest: boolean
  /** Automatic run-evidence record id, when one exists. */
  evidence_id: string | null
  records_returned: number | null
  /** Incomplete-run reason (sources unchecked), when present. */
  outcome_reason: string | null
  /** Failure text for failed runs. */
  error: string | null
  sources_checked: string[]
  sources_unchecked: UncheckedSource[]
  suggested_prerequisites: string[]
  started_at: string | null
  finished_at: string | null
  created_nodes: TreeNodeSummary[]
  /** Created entities, excluding record/leads documents. */
  created_count: number
  /** All created nodes including record documents. */
  created_total: number
  record_documents: number
  /** Pre-existing nodes this run changed (update-only runs). */
  updated_nodes: TreeNodeSummary[]
  updated_count: number
  created_edges: number
  created_edge_ids: string[]
  basis: 'recorded' | 'reconstructed'
}

export interface EnricherGroup {
  enricher: string
  /** Expanded run entries (one per run/target). */
  runs_count: number
  /** Distinct jobs behind the run entries. */
  jobs_count: number
  total_created: number
  total_updated: number
  total_record_documents: number
  /** Settled (enricher, target) pairs in this group. */
  settled_pairs: number
  /** Settled pairs whose latest job failed (retryable). */
  retryable_pairs: number
  runs: EnricherRun[]
}

export interface EnricherTreeResponse {
  sketch_id: string
  enrichers: EnricherGroup[]
  stats: LineageResponse['stats'] & {
    truncated?: boolean
    job_limit?: number
    jobs_returned?: number
  }
  /** True when job history exceeded the limit and was cut. */
  truncated: boolean
  job_limit: number
}

async function readError(res: Response, fallback: string): Promise<Error> {
  try {
    const body = await res.json()
    const detail = body?.detail ?? body?.message
    if (typeof detail === 'string' && detail.trim()) {
      return new Error(detail)
    }
  } catch {
    // Non-JSON error body — fall through to the status text.
  }
  return new Error(`${fallback} (HTTP ${res.status})`)
}

export const lineageService = {
  getLineage: async (sketchId: string): Promise<LineageResponse> => {
    const res = await fetchWithAuth(`/api/sketches/${sketchId}/lineage`)
    if (!res.ok) throw await readError(res, 'Failed to fetch lineage')
    return res.json()
  },

  getEnricherTree: async (sketchId: string): Promise<EnricherTreeResponse> => {
    const res = await fetchWithAuth(`/api/sketches/${sketchId}/enricher-tree`)
    if (!res.ok) throw await readError(res, 'Failed to fetch enricher tree')
    return res.json()
  }
}
