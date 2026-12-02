import { useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  activityService,
  type ActivityEvent,
  type ActivityResponse
} from '@/api/activity-service'
import { queryKeys } from '@/api/query-keys'
import { connectSSE } from '@/api/sse'
import { useAuthStore } from '@/stores/auth-store'

const API_URL = import.meta.env.VITE_API_URL ?? ''
const MAX_EVENTS = 200

const EMPTY: ActivityResponse = {
  events: [],
  running_jobs: [],
  ai_working: false,
  stop_requested: false
}

function parseActivityEvent(data: unknown): ActivityEvent | null {
  if (!data) return null
  if (typeof data === 'string') {
    try {
      return JSON.parse(data) as ActivityEvent
    } catch {
      return null
    }
  }
  if (typeof data === 'object') return data as ActivityEvent
  return null
}

/**
 * Live AI-activity feed for a sketch: initial GET, SSE appends as
 * events happen, and a 5s poll fallback that also refreshes the
 * running-jobs summary. Job-lifecycle events trigger an immediate
 * refetch so spinners and stop state stay exact.
 */
export function useActivity(sketchId: string | undefined) {
  const queryClient = useQueryClient()
  const token = useAuthStore((s) => s.token)

  const query = useQuery({
    queryKey: queryKeys.activity.bySketch(sketchId as string),
    queryFn: () => activityService.list(sketchId as string, { limit: 100 }),
    enabled: !!sketchId,
    refetchInterval: 5000
  })

  useEffect(() => {
    if (!sketchId || !token) return
    const key = queryKeys.activity.bySketch(sketchId)
    const dispose = connectSSE({
      url: `${API_URL}/api/events/sketch/${sketchId}/stream`,
      onMessage: (raw) => {
        if (raw.event !== 'activity') return
        const event = parseActivityEvent(raw.data)
        if (!event?.id) return
        queryClient.setQueryData<ActivityResponse>(key, (prev) => {
          const base = prev ?? EMPTY
          if (base.events.some((e) => e.id === event.id)) return base
          return {
            ...base,
            events: [...base.events, event].slice(-MAX_EVENTS)
          }
        })
        if (event.kind.startsWith('job_') || event.kind === 'stop_requested') {
          queryClient.invalidateQueries({ queryKey: key })
        }
      }
    })
    return dispose
  }, [sketchId, token, queryClient])

  const data = query.data ?? EMPTY
  return {
    events: data.events,
    runningJobs: data.running_jobs,
    aiWorking: data.ai_working,
    stopRequested: data.stop_requested,
    isLoading: query.isLoading,
    refetch: query.refetch
  }
}
