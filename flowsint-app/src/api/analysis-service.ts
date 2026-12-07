import { fetchWithAuth } from './api'
import { useAuthStore } from '@/stores/auth-store'

export const analysisService = {
  get: async (): Promise<any> => {
    return fetchWithAuth('/api/analyses', {
      method: 'GET'
    })
  },
  getByInvestigationId: async (investigationId: string): Promise<any> => {
    return fetchWithAuth(`/api/analyses/investigation/${investigationId}`, {
      method: 'GET'
    })
  },
  getById: async (analysisId: string): Promise<any> => {
    return fetchWithAuth(`/api/analyses/${analysisId}`, {
      method: 'GET'
    })
  },
  create: async (body: BodyInit): Promise<any> => {
    return fetchWithAuth(`/api/analyses/create`, {
      method: 'POST',
      body: body
    })
  },
  generate: async (
    investigationId: string,
    sketchId: string,
    title?: string
  ): Promise<any> => {
    return fetchWithAuth(`/api/analyses/generate`, {
      method: 'POST',
      body: JSON.stringify({
        investigation_id: investigationId,
        sketch_id: sketchId,
        ...(title ? { title } : {})
      })
    })
  },
  buildDossier: async (
    investigationId: string,
    sketchId: string,
    subjectId?: string,
    title?: string
  ): Promise<any> => {
    return fetchWithAuth(`/api/analyses/dossier`, {
      method: 'POST',
      body: JSON.stringify({
        investigation_id: investigationId,
        sketch_id: sketchId,
        ...(subjectId ? { subject_id: subjectId } : {}),
        ...(title ? { title } : {})
      })
    })
  },
  downloadMarkdown: async (analysisId: string, title?: string): Promise<void> => {
    const token = useAuthStore.getState().token
    const apiUrl = import.meta.env.VITE_API_URL ?? ''
    const response = await fetch(`${apiUrl}/api/analyses/${analysisId}/markdown`, {
      method: 'GET',
      headers: token ? { Authorization: `Bearer ${token}` } : {}
    })
    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}))
      throw new Error(errorData.detail || `Download failed (${response.status})`)
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${(title || 'dossier').replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase() || 'dossier'}.md`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
  },
  update: async (analysisId: string, body: BodyInit): Promise<any> => {
    return fetchWithAuth(`/api/analyses/${analysisId}`, {
      method: 'PUT',
      body: body
    })
  },
  delete: async (analysisId: string): Promise<any> => {
    return fetchWithAuth(`/api/analyses/${analysisId}`, {
      method: 'DELETE'
    })
  }
}
