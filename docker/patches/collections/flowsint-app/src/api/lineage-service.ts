import { fetchWithAuth } from './api'
import type { LineageResponse } from '@/components/sketches/graph/utils/layouts'

export type { LineageResponse, LineageEntry } from '@/components/sketches/graph/utils/layouts'

export interface TreeNodeSummary {
  uuid: string | null
  label: string
  type: string
  is_record_document: boolean
  basis?: string
}

export interface EnricherRun {
  job_id: string
  target: TreeNodeSummary | null
  status: string
  started_at: string | null
  finished_at: string | null
  created_nodes: TreeNodeSummary[]
  /** Created entities, excluding record/leads documents. */
  created_count: number
  /** All created nodes including record documents. */
  created_total: number
  record_documents: number
  created_edges: number
  created_edge_ids: string[]
  basis: 'recorded' | 'reconstructed'
}

export interface EnricherGroup {
  enricher: string
  runs_count: number
  total_created: number
  total_record_documents: number
  runs: EnricherRun[]
}

export interface EnricherTreeResponse {
  sketch_id: string
  enrichers: EnricherGroup[]
  stats: LineageResponse['stats']
}

export const lineageService = {
  getLineage: async (sketchId: string): Promise<LineageResponse> => {
    const res = await fetchWithAuth(`/api/sketches/${sketchId}/lineage`)
    if (!res.ok) throw new Error('Failed to fetch lineage')
    return res.json()
  },

  getEnricherTree: async (sketchId: string): Promise<EnricherTreeResponse> => {
    const res = await fetchWithAuth(`/api/sketches/${sketchId}/enricher-tree`)
    if (!res.ok) throw new Error('Failed to fetch enricher tree')
    return res.json()
  }
}
