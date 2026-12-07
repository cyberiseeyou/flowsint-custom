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
import { SETTINGS_ROUTES } from '@/lib/settings-routes'
import { sketchService } from '@/api/sketch-service'
import { activityService } from '@/api/activity-service'
import { queryKeys } from '@/api/query-keys'
import { PRESET_NAMES } from '@/components/sketches/workspace/panel-defs'
import { applyPreset } from '@/components/sketches/workspace/workspace-actions'

/**
 * Sketch status strip: investigation context, live run count, and
 * workspace preset switcher (graph pages), alongside the console
 * toggle, vault link, and theme control.
 */
const SketchStatus = memo(({ sketchId }: { sketchId: string }) => {
  const activePreset = useWorkspaceStore((s) => s.activePreset[sketchId])
  const dockActive = useWorkspaceStore((s) => s.dockActive)

  const { data: sketch } = useQuery({
    queryKey: queryKeys.sketches.detail(sketchId),
    queryFn: () => sketchService.getById(sketchId),
    staleTime: 60_000
  })
  const { data: activity } = useQuery({
    queryKey: queryKeys.activity.bySketch(sketchId),
    queryFn: () => activityService.list(sketchId),
    refetchInterval: 5000
  })

  const running = activity?.running_jobs?.length ?? 0
  const title: string | undefined = sketch?.title

  return (
    <div className="flex items-center gap-3 min-w-0">
      {title && (
        <span className="truncate max-w-[220px] text-foreground/80" title={title}>
          {title}
        </span>
      )}
      <span
        className={cn('flex items-center gap-1', running > 0 && 'text-primary')}
        title={running > 0 ? `${running} enricher run(s) active` : 'No active runs'}
      >
        <Activity className={cn('h-3 w-3', running > 0 && 'animate-pulse')} />
        {running > 0 ? `${running} running` : 'Idle'}
        {activity?.ai_working ? ' · AI working' : ''}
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
                <span className="text-[.7rem] opacity-60">({isMac ? '⌘' : 'ctrl'}D)</span>
              </span>
            </Button>
          </>
        )}
      </div>
      <div className="flex-1 flex justify-center min-w-0">
        {sketch_id && type === 'graph' && <SketchStatus sketchId={sketch_id} />}
      </div>
      <div className="flex items-center gap-2">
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
