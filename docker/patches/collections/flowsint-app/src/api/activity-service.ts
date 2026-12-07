import { fetchWithAuth } from './api'

export type ActivityKind =
  | 'job_queued'
  | 'job_running'
  | 'job_succeeded'
  | 'job_failed'
  | 'job_incomplete'
  | 'job_cancelled'
  | 'tool_call'
  | 'tool_result'
  | 'ai_reasoning'
  | 'ai_review'
  | 'workflow_launched'
  | 'stop_requested'
  | 'info'

export type ActivityStatus = 'running' | 'done' | 'failed' | 'info'

export interface ActivityEvent {
  id: string
  sketch_id: string
  kind: ActivityKind
  actor: string
  title: string
  detail: string | null
  meta: Record<string, unknown>
  job_id: string | null
  status: ActivityStatus
  created_at: string | null
  updated_at: string | null
}

export interface RunningJob {
  id: string
  enricher_name: string
  target_labels: string[]
  target_node_uuids: string[]
  status: string
  celery_task_id: string | null
  created_at: string | null
  started_at: string | null
}

export interface ActivityResponse {
  events: ActivityEvent[]
  running_jobs: RunningJob[]
  ai_working: boolean
  /** Latest AI activity label while working (tool/reasoning title). */
  ai_activity?: string | null
  stop_requested: boolean
}

export interface StopAllResponse {
  stop_requested: boolean
  cancelled_job_ids: string[]
  cancelled_count: number
}

export const activityService = {
  list: async (
    sketchId: string,
    opts: { since?: string; limit?: number } = {}
  ): Promise<ActivityResponse> => {
    const params = new URLSearchParams()
    if (opts.since) params.set('since', opts.since)
    if (opts.limit) params.set('limit', String(opts.limit))
    const query = params.toString()
    return fetchWithAuth(
      `/api/sketches/${sketchId}/activity${query ? `?${query}` : ''}`
    )
  },

  cancelJob: async (sketchId: string, jobId: string): Promise<RunningJob> =>
    fetchWithAuth(`/api/sketches/${sketchId}/jobs/${jobId}/cancel`, {
      method: 'POST'
    }),

  stopAll: async (sketchId: string, reason?: string): Promise<StopAllResponse> =>
    fetchWithAuth(`/api/sketches/${sketchId}/ai/stop-all`, {
      method: 'POST',
      body: JSON.stringify({ reason: reason ?? null })
    })
}
