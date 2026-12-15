import { Button } from '@/components/ui/button'
import { Activity, Terminal, Unlock } from 'lucide-react'
import { ModeToggle } from '../mode-toggle'
import { useLayoutStore } from '@/stores/layout-store'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { Link, useParams } from '@tanstack/react-router'
import InfoDialog from './info'
import { memo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { isMac, cn } from '@/lib/utils'
import { shortcutLabel } from '@/lib/keyboard-shortcuts'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'
import { activityService } from '@/api/activity-service'
import { queryKeys } from '@/api/query-keys'
import { PRESET_NAMES } from '@/components/sketches/workspace/panel-defs'
import { applyPreset } from '@/components/sketches/workspace/workspace-actions'
import { ServiceHealthIndicator } from './service-health'

/**
 * Sketch status strip: investigation context, live run count, and
 * workspace preset switcher (graph pages), alongside the console
 * toggle, vault link, and theme control.
 */
const SketchStatus = memo(({ sketchId }: { sketchId: string }) => {
  const activePreset = useWorkspaceStore((s) => s.activePreset[sketchId])
  const dockActive = useWorkspaceStore((s) => s.dockActive)

  const { data: activity } = useQuery({
    queryKey: queryKeys.activity.bySketch(sketchId),
    queryFn: () => activityService.list(sketchId),
    // Poll fast while work is live so the status flips promptly;
    // slow when idle.
    refetchInterval: (query) =>
      query.state.data?.ai_working ? 2000 : 5000
  })

  const runningJobs = activity?.running_jobs ?? []
  const running = runningJobs.length
  const aiWorking = Boolean(activity?.ai_working)
  const workingLabel =
    running > 0
      ? `${running} running · ${runningJobs
          .map((j) => j.enricher_name)
          .slice(0, 2)
          .join(', ')}${running > 2 ? ` +${running - 2}` : ''}`
      : aiWorking
        ? `AI working${activity?.ai_activity ? ` · ${activity.ai_activity}` : ''}`
        : 'Idle'

  return (
    <div className="flex items-center gap-3 min-w-0">
      <span
        className={cn('flex items-center gap-1', aiWorking && 'text-primary')}
        title={
          aiWorking
            ? 'AI/enricher work in progress'
            : 'No active runs'
        }
      >
        <Activity className={cn('h-3 w-3', aiWorking && 'animate-pulse')} />
        {workingLabel}
      </span>
      {dockActive && (
        <div className="flex items-center gap-0.5" title="Workspace preset">
          {PRESET_NAMES.map((name) => (
            <Button
              key={name}
              variant="ghost"
              size="sm"
              className={cn(
                'h-6 px-1.5 text-xs hover:bg-accent',
                activePreset === name && 'bg-accent text-accent-foreground'
              )}
              onClick={() => applyPreset(name)}
            >
              {name}
            </Button>
          ))}
        </div>
      )}
    </div>
  )
})

export const StatusBar = memo(() => {
  const { id: sketch_id, type } = useParams({ strict: false })
  const isOpenConsole = useLayoutStore((s) => s.isOpenConsole)
  const toggleConsole = useLayoutStore((s) => s.toggleConsole)

  return (
    <div className="flex items-center bg-card h-8 px-2 text-xs text-muted-foreground">
      <div className="flex items-center gap-1">
        {sketch_id && (
          <>
            <Button
              variant="ghost"
              size="sm"
              className="h-6 gap-1 text-xs hover:bg-accent"
              onClick={toggleConsole}
            >
              <Terminal strokeWidth={1.4} className="h-3 w-3" />
              <span>
                Console {isOpenConsole ? '(Open)' : ''}{' '}
                <span className="text-[.7rem] opacity-60">
                  ({shortcutLabel('consolePanel', isMac)})
                </span>
              </span>
            </Button>
          </>
        )}
      </div>
      <div className="flex-1 flex justify-center min-w-0">
        {sketch_id && type === 'graph' && <SketchStatus sketchId={sketch_id} />}
      </div>
      <div className="flex items-center gap-2">
        <ServiceHealthIndicator />
        <Link to={SETTINGS_ROUTES.vault}>
          <Button variant="ghost" size="sm" className="h-6 gap-1 text-xs">
            <Unlock strokeWidth={1.4} className="h-3 w-3 opacity-60" />
            <span>Vault</span>
          </Button>
        </Link>
        <InfoDialog />
        <ModeToggle />
      </div>
    </div>
  )
})
