import { fetchWithAuth } from './api'

export interface ExclusionFingerprint {
  name?: string
  first?: string
  last?: string
  middles?: string[]
  birth_year?: number | null
  birth_month?: number | null
  city?: string
  state?: string
  reason?: string
}

export interface CandidateExclusion {
  id: string
  sketch_id: string
  fingerprint: ExclusionFingerprint
  reason: string | null
  status: string
  node_uuid: string | null
  deleted_node_count: number
  deleted_edge_count: number
  created_at: string | null
  updated_at: string | null
  deleted_nodes?: Array<{ uuid: string; label: string; type: string }>
  wrong_sources?: string[]
}

export const exclusionService = {
  list: async (sketchId: string): Promise<CandidateExclusion[]> =>
    fetchWithAuth(`/api/sketches/${sketchId}/exclusions`),

  create: async (
    sketchId: string,
    body: { node_id?: string; fingerprint?: ExclusionFingerprint; reason?: string }
  ): Promise<CandidateExclusion> =>
    fetchWithAuth(`/api/sketches/${sketchId}/exclusions`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),

  revoke: async (
    sketchId: string,
    exclusionId: string
  ): Promise<CandidateExclusion> =>
    fetchWithAuth(
      `/api/sketches/${sketchId}/exclusions/${exclusionId}/revoke`,
      { method: 'POST' }
    )
}
