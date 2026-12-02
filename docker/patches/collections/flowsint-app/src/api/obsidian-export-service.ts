import { fetchWithAuth } from './api'
import { useAuthStore } from '@/stores/auth-store'

const API_URL = import.meta.env.VITE_API_URL ?? ''

export interface ObsidianExportSummary {
  notes_written: number
  collisions: number
  node_count: number
  edge_count: number
  by_type: Record<string, number>
  index_path: string
  exported_at: string
  mode: 'zip' | 'path'
  sketch_id: string
  zip_bytes?: number
  target?: string
  preserved?: number
}

export interface ObsidianExportStatus {
  task_id: string
  status: string
  summary?: ObsidianExportSummary
  error?: string
}

export const obsidianExportService = {
  launch: async (
    sketchId: string,
    mode: 'zip' | 'path' = 'zip',
    subdir?: string
  ): Promise<{ task_id: string; status: string; mode: string }> =>
    fetchWithAuth(`/api/sketches/${sketchId}/export/obsidian`, {
      method: 'POST',
      body: JSON.stringify({ mode, subdir: subdir ?? null })
    }),

  status: async (
    sketchId: string,
    taskId: string
  ): Promise<ObsidianExportStatus> =>
    fetchWithAuth(`/api/sketches/${sketchId}/export/obsidian/${taskId}`),

  /** Poll until the export finishes (bounded), then return its status. */
  waitFor: async (
    sketchId: string,
    taskId: string,
    timeoutMs = 180000
  ): Promise<ObsidianExportStatus> => {
    const deadline = Date.now() + timeoutMs
    for (;;) {
      const status = await obsidianExportService.status(sketchId, taskId)
      if (status.status === 'success' || status.status === 'failure') {
        return status
      }
      if (Date.now() > deadline) return status
      await new Promise((resolve) => setTimeout(resolve, 2000))
    }
  },

  /** Download the finished export zip through an authenticated fetch. */
  downloadZip: async (sketchId: string, taskId: string): Promise<void> => {
    const token = useAuthStore.getState().token
    const response = await fetch(
      `${API_URL}/api/sketches/${sketchId}/export/obsidian/${taskId}/download`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} }
    )
    if (!response.ok) {
      throw new Error(`Export download failed (${response.status}).`)
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `flowsint-obsidian-${sketchId}.zip`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
  }
}
