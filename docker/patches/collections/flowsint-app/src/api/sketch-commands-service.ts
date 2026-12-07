import { fetchWithAuth } from './api'
import { useAuthStore } from '@/stores/auth-store'

const API_URL = import.meta.env.VITE_API_URL ?? ''

export interface ResolveAllMergesResult {
  individuals_checked: number
  individuals_total: number
  candidates_created: number
  candidates_existing: number
  pairs_reviewed: number
  errors: { node_id?: string; label?: string; error: string }[]
  stopped: boolean
}

export interface BatchLaunchResult {
  launched: number
  skipped: number
  skipped_already_done: number
  skipped_duplicate: number
  skipped_no_address?: number
  job_ids: string[]
  errors: { node_id?: string; label?: string; error: string }[]
  stopped: boolean
}

export const sketchCommandsService = {
  resolveAllMerges: async (sketchId: string): Promise<ResolveAllMergesResult> =>
    fetchWithAuth(`/api/sketches/${sketchId}/commands/resolve-all-merges`, {
      method: 'POST'
    }),

  geocodeAll: async (sketchId: string): Promise<BatchLaunchResult> =>
    fetchWithAuth(`/api/sketches/${sketchId}/commands/geocode-all`, {
      method: 'POST'
    }),

  imageryAll: async (sketchId: string): Promise<BatchLaunchResult> =>
    fetchWithAuth(`/api/sketches/${sketchId}/commands/imagery-all`, {
      method: 'POST'
    }),

  /**
   * Download the structured export as a file. Uses a raw fetch
   * (not fetchWithAuth) because the payload is a file download,
   * not JSON the app consumes.
   */
  exportStructured: async (
    sketchId: string,
    format: 'json' | 'csv'
  ): Promise<{ filename: string }> => {
    const token = useAuthStore.getState().token
    const response = await fetch(
      `${API_URL}/api/sketches/${sketchId}/export/structured?format=${format}`,
      {
        headers: token ? { Authorization: `Bearer ${token}` } : {}
      }
    )
    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}))
      throw new Error(
        (errorData as { detail?: string }).detail ||
          `Export failed (${response.status})`
      )
    }
    const disposition = response.headers.get('Content-Disposition') ?? ''
    const match = disposition.match(/filename="([^"]+)"/)
    const filename =
      match?.[1] ??
      `flowsint-export-${sketchId}.${format === 'csv' ? 'zip' : 'json'}`
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = filename
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
    return { filename }
  }
}
