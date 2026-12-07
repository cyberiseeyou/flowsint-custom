import { memo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { OctagonX } from 'lucide-react'
import { activityService } from '@/api/activity-service'
import { queryKeys } from '@/api/query-keys'
import { useLayoutStore } from '@/stores/layout-store'

/**
 * Compact toolbar indicator shown while AI work is running on the
 * sketch (pulsing dot + running count) or while a stop is in
 * effect. Clicking opens the Activity tab.
 */
export const AiWorkingIndicator = memo(function AiWorkingIndicator({
  sketchId
}: {
  sketchId: string | undefined
}) {
  const openPanel = useLayoutStore((s) => s.openPanel)
  const setActiveTab = useLayoutStore((s) => s.setActiveTab)
  const { data } = useQuery({
    queryKey: queryKeys.activity.bySketch(sketchId as string),
    queryFn: () => activityService.list(sketchId as string, { limit: 1 }),
    enabled: !!sketchId,
    refetchInterval: 5000
  })

  if (!sketchId || !data) return null
  if (!data.ai_working && !data.stop_requested) return null

  const openActivity = () => {
    openPanel()
    setActiveTab('activity')
  }

  return (
    <button
      type="button"
      onClick={openActivity}
      title={
        data.ai_working
          ? `AI working — ${data.running_jobs.length} running. Open Activity`
          : 'AI work stopped. Open Activity'
      }
      className="flex items-center gap-1.5 h-7 px-2 rounded text-[11px] font-medium hover:bg-accent"
    >
      {data.ai_working ? (
        <>
          <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
          AI working
          <span className="bg-primary text-white text-[10px] rounded-full min-w-4.5 h-4.5 px-1 flex items-center justify-center">
            {data.running_jobs.length}
          </span>
        </>
      ) : (
        <>
          <OctagonX className="h-3.5 w-3.5 text-destructive" />
          AI stopped
        </>
      )}
    </button>
  )
})
