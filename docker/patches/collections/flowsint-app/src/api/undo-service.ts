import { fetchWithAuth } from './api'

/** One undoable graph edit (stack entry; payload stays server-side). */
export interface UndoActionSummary {
  id: string
  kind: string
  label: string
  state: string
  created_at: string | null
}

export interface UndoStack {
  sketch_id: string
  undo: UndoActionSummary | null
  redo: UndoActionSummary | null
  history: UndoActionSummary[]
}

export interface UndoResult {
  status: string
  action: UndoActionSummary
  result: Record<string, unknown>
  stack: UndoStack
}

export const undoService = {
  getStack: async (sketchId: string): Promise<UndoStack> => {
    return fetchWithAuth(`/api/sketches/${sketchId}/undo/stack`, {
      method: 'GET'
    })
  },

  undo: async (sketchId: string, actionId?: string): Promise<UndoResult> => {
    return fetchWithAuth(`/api/sketches/${sketchId}/undo`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId ?? null })
    })
  },

  redo: async (sketchId: string, actionId?: string): Promise<UndoResult> => {
    return fetchWithAuth(`/api/sketches/${sketchId}/redo`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId ?? null })
    })
  }
}
