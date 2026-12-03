import { fetchWithAuth } from './api'

/** One entity match from cross-investigation search. */
export interface SearchResultNode {
  node_uuid: string | null
  element_id: string | null
  label: string | null
  type: string | null
  score: number
  matched_field: string
  snippet: string
}

/** Search results grouped by investigation + sketch. */
export interface SearchGroup {
  investigation_id: string
  investigation_title: string | null
  sketch_id: string
  sketch_title: string | null
  results: SearchResultNode[]
}

export interface GlobalSearchResponse {
  query: string
  groups: SearchGroup[]
  total: number
  sketches_scanned: number
  truncated: boolean
}

export const searchService = {
  search: async (query: string, limit = 50): Promise<GlobalSearchResponse> => {
    return fetchWithAuth(
      `/api/search?q=${encodeURIComponent(query)}&limit=${limit}`,
      { method: 'GET' }
    )
  }
}
