import { fetchWithAuth } from './api'

export type EnrichmentJobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'incomplete' | 'cancelled'

export interface JobOutcome {
  status: string
  reason: string
  suggested_prerequisites: string[]
  sources_checked: string[]
  sources_unchecked: string[]
}
export type MergeCandidateStatus =
  | 'proposed'
  | 'approved'
  | 'rejected'
  | 'executed'
  | 'failed'
  | 'partial_failure'

export interface EnrichmentJob {
  id: string
  sketch_id: string
  celery_task_id: string | null
  enricher_name: string
  target_node_uuids: string[]
  target_labels: string[] | null
  status: EnrichmentJobStatus
  records_returned: number | null
  nodes_before: number | null
  nodes_after: number | null
  edges_before: number | null
  edges_after: number | null
  error: string | null
  outcome?: JobOutcome | null
  created_by: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string
}

export interface IdentifierEvidence {
  field: string
  a?: unknown
  b?: unknown
  shared?: unknown[]
}

export interface MergeCandidate {
  id: string
  sketch_id: string
  node_a_uuid: string
  node_b_uuid: string
  node_a_label: string | null
  node_b_label: string | null
  confidence: number | null
  matching_identifiers: IdentifierEvidence[]
  conflicting_identifiers: IdentifierEvidence[]
  reasons: string[]
  decision_source: string | null
  status: MergeCandidateStatus
  decided_by: string | null
  decided_at: string | null
  merge_operation_id: string | null
  execution_result: Record<string, unknown> | null
  /** When the candidate's evidence first existed (queue aging). */
  first_seen_at?: string | null
  created_at: string
  updated_at: string
}

export interface RelationshipSuggestion {
  key: string
  kind: 'relationship'
  node_a_uuid: string
  node_b_uuid: string
  node_a_label: string
  node_b_label: string
  shared_locations: { type: string; label: string; uuid: string | null }[]
  shared_identifiers?: { type: string; label: string; uuid: string | null }[]
  evidence: string
  proposed_label: string
  first_seen_at?: string | null
}

export type TemporalVerdict = 'temporal_overlap' | 'non_overlapping' | 'temporal_unknown'

export interface SharedIdentifierHolder {
  uuid: string
  node_id: string
  label: string
  role: string
  holder_kind: string | null
  last_reported: string | null
  temporal_relevance: TemporalVerdict | 'reference'
  temporal_basis: string
}

export interface SharedIdentifierItem {
  key: string
  kind: 'shared_identifier'
  identifier: { type: string; label: string; uuid: string | null; node_id: string }
  holders: SharedIdentifierHolder[]
  verdict: TemporalVerdict
  evidence: string
  possible_connection_edge_ids: string[]
  first_seen_at?: string | null
}

export type ContradictionVerdict =
  | 'accept_value'
  | 'ambiguous'
  | 'same_person'
  | 'different_people'

export type ContradictionRecommendedAction =
  | 'accept_value'
  | 'propose_merge'
  | 'mark_distinct'
  | 'run_enricher'
  | 'investigator_decision'

export interface ContradictionAiReview {
  key: string
  verdict: ContradictionVerdict
  recommended_value: string | null
  confidence: number
  reasoning: string
  recommended_action: ContradictionRecommendedAction
  suggested_enricher: string | null
  model: string | null
  reviewed_at: string
  note?: string
}

export interface ContradictionResolution {
  action: string
  value?: string
  resolved_at: string
}

export interface ContradictionResolveResult {
  key?: string
  action: string
  value?: string | null
  resolved_at?: string
  status?: string
}

export interface ReviewAllContradictionsResult {
  reviewed: ContradictionAiReview[]
  skipped: number
  total: number
}

export interface Contradiction {
  kind: 'conflicting_values' | 'identity_conflict'
  key?: string
  ai_review?: ContradictionAiReview | null
  /** Backend sends the resolution object plus a resolved boolean. */
  resolution?: ContradictionResolution | null
  resolved?: boolean
  node_uuid?: string
  property?: string
  values?: { value: string; sources: string[] }[]
  node_a_uuid?: string
  node_b_uuid?: string
  node_a_label?: string
  node_b_label?: string
  shared_identifiers?: { type: string; label: string }[]
  birth_conflict?: boolean
  name_conflict?: boolean
  first_seen_at?: string | null
}

export type NextStepAction =
  | { type: 'launch_enricher'; enricher: string; node_id: string }
  | { type: 'promote'; node_uuid: string; roles: string[] }
  | { type: 'retry_job'; job_id: string }
  | { type: 'open_review'; section: 'merges' | 'contradictions' }

export interface NextStep {
  id?: string
  kind: string
  title?: string
  detail: string
  priority?: number
  node_uuid?: string
  node_id?: string
  label?: string | null
  job_id?: string
  enricher?: string
  count?: number
  action?: NextStepAction
  /** Enrichment phase: 0 decision, 1 primary, 2 next target, 3 entities. */
  phase?: number
  phase_label?: string
  /** Phase-2 link strength against the primary target. */
  link_strength?: number | null
  link_evidence?: string[]
  first_seen_at?: string | null
}

export interface ReviewQueue {
  merge_candidates: {
    id: string
    node_a_label: string | null
    node_b_label: string | null
    confidence: number | null
    matching_identifiers: IdentifierEvidence[]
    conflicting_identifiers: IdentifierEvidence[]
    reasons: string[]
  }[]
  collection_suggestions: {
    id: string
    suggested_name: string
    rule_name: string
    member_count: number
    first_seen_at?: string | null
  }[]
  relationship_suggestions: RelationshipSuggestion[]
  shared_identifiers: SharedIdentifierItem[]
  contradictions: Contradiction[]
  flagged_nodes: {
    node_uuid: string | null
    label: string
    reason: string | null
    first_seen_at?: string | null
  }[]
  failed_jobs: {
    id: string
    enricher: string
    error: string
    first_seen_at?: string | null
  }[]
  next_steps: NextStep[]
}

export interface PrimarySubject {
  id: string
  sketch_id: string
  node_uuid: string
  node_label: string | null
  role: string
  enrichment_allowed: boolean
  designated_by: string | null
  designated_via: string | null
  notes: string | null
  created_at: string
  updated_at: string
}

export interface Observation {
  id: string
  sketch_id: string
  node_uuid: string
  property_name: string
  value_text: string | null
  source: string
  classification: 'observed' | 'corroborated' | 'inferred' | 'verified'
  source_reported_at: string | null
  collected_at: string
  enrichment_job_id: string | null
  evidence_id: string | null
  created_at: string
}

/** One executed (enricher, target) pair — settled forever (no-rerun rule). */
export interface ExecutedEnricher {
  enricher: string
  target_uuid: string
  target_element_id: string | null
  target_label: string
  state: 'executed'
  last_status: string | null
  last_run_at: string | null
  job_id: string | null
  run_count: number
  /** True only when the latest job failed (investigator may retry). */
  retryable: boolean
  unchecked_sources: string[]
  /** Track J3: a new surname variant re-eligibles this pair. */
  reeligible?: boolean
  /** e.g. "new surname variant: Strickland". */
  reeligible_reason?: string
  new_surname_variants?: string[]
}

const base = (sketchId: string) => `/api/sketches/${sketchId}`

export const investigationRecordsService = {
  listJobs: async (sketchId: string, limit = 50): Promise<EnrichmentJob[]> => {
    return fetchWithAuth(`${base(sketchId)}/jobs?limit=${limit}`, { method: 'GET' })
  },
  listExecutedEnrichers: async (
    sketchId: string
  ): Promise<{ executed: ExecutedEnricher[]; count: number }> => {
    return fetchWithAuth(`${base(sketchId)}/executed-enrichers`, { method: 'GET' })
  },
  listNodeExecutedEnrichers: async (
    sketchId: string,
    nodeUuid: string
  ): Promise<{ executed: ExecutedEnricher[]; count: number }> => {
    return fetchWithAuth(`${base(sketchId)}/nodes/${nodeUuid}/executed-enrichers`, {
      method: 'GET'
    })
  },
  retryJob: async (
    sketchId: string,
    jobId: string
  ): Promise<{ id: string; job_id: string; duplicate?: boolean }> => {
    return fetchWithAuth(`${base(sketchId)}/jobs/${jobId}/retry`, { method: 'POST' })
  },
  listMergeCandidates: async (
    sketchId: string,
    status?: MergeCandidateStatus
  ): Promise<MergeCandidate[]> => {
    const query = status ? `?status=${status}` : ''
    return fetchWithAuth(`${base(sketchId)}/merge-candidates${query}`, { method: 'GET' })
  },
  decideMergeCandidate: async (
    sketchId: string,
    candidateId: string,
    approve: boolean
  ): Promise<MergeCandidate> => {
    return fetchWithAuth(`${base(sketchId)}/merge-candidates/${candidateId}/decide`, {
      method: 'POST',
      body: JSON.stringify({ approve })
    })
  },
  retryMergeCandidate: async (
    sketchId: string,
    candidateId: string
  ): Promise<MergeCandidate> => {
    return fetchWithAuth(`${base(sketchId)}/merge-candidates/${candidateId}/retry`, {
      method: 'POST'
    })
  },
  listSubjects: async (sketchId: string): Promise<PrimarySubject[]> => {
    return fetchWithAuth(`${base(sketchId)}/subjects`, { method: 'GET' })
  },
  designateSubject: async (
    sketchId: string,
    body: { node_uuid: string; role: string; notes?: string | null }
  ): Promise<PrimarySubject> => {
    return fetchWithAuth(`${base(sketchId)}/subjects`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  getReviewQueue: async (sketchId: string): Promise<ReviewQueue> => {
    return fetchWithAuth(`${base(sketchId)}/review-queue`, { method: 'GET' })
  },
  reviewContradiction: async (
    sketchId: string,
    key: string
  ): Promise<ContradictionAiReview> => {
    return fetchWithAuth(`${base(sketchId)}/contradictions/review`, {
      method: 'POST',
      body: JSON.stringify({ key })
    })
  },
  reviewAllContradictions: async (
    sketchId: string
  ): Promise<ReviewAllContradictionsResult> => {
    return fetchWithAuth(`${base(sketchId)}/contradictions/review-all`, {
      method: 'POST'
    })
  },
  resolveContradiction: async (
    sketchId: string,
    key: string,
    action: 'accept_value' | 'propose_merge' | 'mark_distinct',
    value?: string
  ): Promise<ContradictionResolveResult> => {
    return fetchWithAuth(`${base(sketchId)}/contradictions/resolve`, {
      method: 'POST',
      body: JSON.stringify(value !== undefined ? { key, action, value } : { key, action })
    })
  },
  acceptRelationshipSuggestion: async (
    sketchId: string,
    nodeAUuid: string,
    nodeBUuid: string,
    label?: string
  ): Promise<{ status: string; label: string; relationship_uuid: string | null }> => {
    return fetchWithAuth(`${base(sketchId)}/relationship-suggestions/accept`, {
      method: 'POST',
      body: JSON.stringify({
        node_a_uuid: nodeAUuid,
        node_b_uuid: nodeBUuid,
        ...(label ? { label } : {})
      })
    })
  },
  dismissSuggestion: async (
    sketchId: string,
    key: string,
    kind: 'relationship' | 'shared_identifier',
    notes?: string
  ): Promise<{ status: string; possible_connection_edges_removed: number }> => {
    return fetchWithAuth(`${base(sketchId)}/suggestions/dismiss`, {
      method: 'POST',
      body: JSON.stringify({ key, kind, ...(notes ? { notes } : {}) })
    })
  },
  listObservations: async (sketchId: string, nodeUuid: string): Promise<Observation[]> => {
    return fetchWithAuth(
      `${base(sketchId)}/observations?node_uuid=${encodeURIComponent(nodeUuid)}`,
      { method: 'GET' }
    )
  }
}
