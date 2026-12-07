import { fetchWithAuth } from './api'

/** One source-attributed value behind a node property. */
export interface PropertyObservation {
  value: unknown
  source: string | null
  classification: string | null
  collected_at: string | null
  source_reported_at: string | null
  job_id: string | null
  enricher: string | null
  evidence_id: string | null
  seeded: boolean
}

/** Provenance for one node property: current value + observations. */
export interface PropertyProvenance {
  property: string
  current_value: unknown
  seeded: boolean
  conflict: boolean
  observation_count: number
  sources: string[]
  observations: PropertyObservation[]
}

export interface NodeSummaryRef {
  uuid: string | null
  element_id?: string | null
  label: string | null
  type: string | null
}

/** Provenance summary for one incident edge. */
export interface EdgeProvenanceEntry {
  edge_id: string
  element_id: string
  label: string | null
  source: NodeSummaryRef
  target: NodeSummaryRef
  source_tag: string | null
  collected_at: string | null
  properties: Record<string, unknown>
  created_by: {
    enricher: string | null
    job_id: string | null
    basis: string
    at: string | null
  } | null
  classification: {
    label: string
    classification: string
    custom_type: string | null
    verification_status: string
    confidence_source: string | null
    confidence_credibility: number | null
    valid_from: string | null
    valid_until: string | null
    notes: string | null
    classified_by: string | null
    created_at: string | null
    updated_at: string | null
  } | null
  grade: string | null
}

export interface CoverageSummary {
  enrichers_run: string[]
  enrichers_run_count: number
  runs: number
  incomplete_runs: number
  failed_runs: number
  sources_checked: string[]
  sources_checked_count: number
  sources_unchecked: string[]
  sources_unchecked_count: number
  observations: number
  last_run_at: string | null
  last_reviewed_at: string | null
  covering_job_ids: string[]
}

export interface HistoryEvent {
  kind: string
  at: string | null
  title: string
  detail: string | null
  job_id: string | null
  actor: string | null
  status?: string
}

export interface EvidenceRef {
  id: string
  title: string
  source_type: string | null
  source_url: string | null
  source_urls: string[]
  payload_ref: string | null
  outcome: import('./collection-service').RunEvidenceOutcome | null
  description: string | null
  collected_at: string | null
  enrichment_job_id: string | null
  /** How the evidence ties to this node (created_by_run, …). */
  link_type: string | null
}

export interface NodeProvenance {
  sketch_id: string
  node: NodeSummaryRef & {
    collected_at: string | null
    investigation_role: string | null
    enrichment_allowed: boolean | null
    is_record_document: boolean
    seeded_fields: string[]
    seed_anchors: Record<string, unknown> | null
    sources: string[]
  }
  created_by: {
    enricher: string | null
    job_id: string | null
    basis: string | null
    depth: number | null
    at: string | null
    parent: NodeSummaryRef | null
    job_status: string | null
  }
  properties: PropertyProvenance[]
  edges: EdgeProvenanceEntry[]
  grading: { edge_grades: { edge_id: string; label: string | null; grade: string }[] }
  identity_verification: Record<string, unknown> | null
  seed_conflicts: {
    field: string
    seed_value: string
    incoming_value: string
    source: string
    at: string
  }[]
  partials: {
    partial_phones: unknown[]
    partial_emails: unknown[]
    completed_partials: unknown[]
  }
  evidence: EvidenceRef[]
  coverage: CoverageSummary
  history: HistoryEvent[]
}

export interface EdgeProvenance {
  sketch_id: string
  edge: EdgeProvenanceEntry
  evidence: EvidenceRef[]
  history: HistoryEvent[]
  coverage: {
    classified: boolean
    grade: string | null
    verification_status: string | null
    valid_from: string | null
    valid_until: string | null
  }
}

export const provenanceService = {
  getNodeProvenance: async (
    sketchId: string,
    nodeId: string
  ): Promise<NodeProvenance> => {
    return fetchWithAuth(
      `/api/sketches/${sketchId}/nodes/${encodeURIComponent(nodeId)}/provenance`,
      { method: 'GET' }
    )
  },

  getEdgeProvenance: async (
    sketchId: string,
    edgeId: string
  ): Promise<EdgeProvenance> => {
    return fetchWithAuth(
      `/api/sketches/${sketchId}/edges/${encodeURIComponent(edgeId)}/provenance`,
      { method: 'GET' }
    )
  }
}
