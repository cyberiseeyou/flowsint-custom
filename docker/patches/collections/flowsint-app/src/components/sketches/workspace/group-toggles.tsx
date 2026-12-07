import { PanelBottom, PanelLeft, PanelRight, type LucideIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, isMac } from '@/lib/utils'
import { shortcutLabel, type ShortcutId } from '@/lib/keyboard-shortcuts'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { REGION_LABELS, type DockRegionId } from './group-state'
import { getRegionState, toggleRegion } from './workspace-actions'

/**
 * Top-bar dock-group toggles: hide/show the whole left, right, or
 * bottom panel group as a unit. A pressed (highlighted) button
 * means the group is shown; clicking hides it and the graph
 * expands into the freed space. Showing restores the exact prior
 * arrangement (see group-state.ts). Groups with no panels are
 * disabled — there is nothing to toggle until a panel docks there.
 * Keyboard equivalents live in the shortcut registry
 * (Ctrl/Cmd+Shift+←/→/↓).
 */
const REGION_TOGGLES: {
  region: DockRegionId
  icon: LucideIcon
  shortcutId: ShortcutId
}[] = [
  { region: 'left', icon: PanelLeft, shortcutId: 'groupLeft' },
  { region: 'right', icon: PanelRight, shortcutId: 'groupRight' },
  { region: 'bottom', icon: PanelBottom, shortcutId: 'groupBottom' }
]

export const GroupToggles = ({ sketchId }: { sketchId: string }) => {
  const dockActive = useWorkspaceStore((s) => s.dockActive)
  // Re-render when the visible layout or hidden-group snapshots
  // change (group toggled, panel opened/closed/moved anywhere).
  const persistedLayout = useWorkspaceStore((s) => s.layouts[sketchId])
  const hiddenRegions = useWorkspaceStore((s) => s.hiddenRegions[sketchId])
  void persistedLayout
  void hiddenRegions

  return (
    <div
      className="flex items-center gap-0.5"
      role="group"
      aria-label="Panel group visibility"
    >
      {REGION_TOGGLES.map(({ region, icon: Icon, shortcutId }) => {
        const state = dockActive ? getRegionState(region) : 'empty'
        const label = REGION_LABELS[region]
        const shortcut = shortcutLabel(shortcutId, isMac)
        const tooltip =
          state === 'hidden'
            ? `Show ${label.toLowerCase()} panel group (${shortcut})`
            : state === 'visible'
              ? `Hide ${label.toLowerCase()} panel group (${shortcut})`
              : `No ${label.toLowerCase()} panel group`
        return (
          <Tooltip key={region}>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                disabled={state === 'empty'}
                aria-pressed={state === 'visible'}
                aria-label={`${state === 'hidden' ? 'Show' : 'Hide'} ${label.toLowerCase()} panel group`}
                className={cn(
                  'h-8 w-8',
                  state === 'visible' && 'bg-accent text-accent-foreground'
                )}
                onClick={() => toggleRegion(region)}
              >
                <Icon className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{tooltip}</TooltipContent>
          </Tooltip>
        )
      })}
    </div>
  )
}
