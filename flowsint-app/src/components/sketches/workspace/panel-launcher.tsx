import { useState } from 'react'
import {
  Check,
  ChevronDown,
  ExternalLink,
  LayoutGrid,
  PictureInPicture2,
  Undo2
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { usePermissions } from '@/hooks/use-can'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { PANEL_DEFS, PANEL_MENU_ORDER, type PanelId } from './panel-defs'
import { REGION_LABELS } from './group-state'
import {
  dockPanelBack,
  floatPanel,
  getHiddenRegionForPanel,
  getPanelLocation,
  isPanelOpen,
  popOutPanel,
  togglePanel
} from './workspace-actions'

/**
 * Top-bar panel launcher (Track I5): every workspace panel with a
 * visibility toggle (show/hide) plus float, pop-out, and
 * dock-back window controls. Reopening a hidden panel restores
 * its last position (see workspace-actions). Panels inside a
 * hidden dock group stay checked and are labeled as such;
 * clicking one unhides its group and activates it, and the
 * float/pop-out controls unhide the group first. Rendered only
 * on sketch graph routes, where the dock workspace is mounted.
 */
export const PanelLauncher = ({ sketchId }: { sketchId: string }) => {
  const { canEdit } = usePermissions()
  const dockActive = useWorkspaceStore((s) => s.dockActive)
  // Re-render when the persisted layout changes (panel opened,
  // closed, floated, or moved through any other control).
  const persistedLayout = useWorkspaceStore((s) => s.layouts[sketchId])
  void persistedLayout
  const [, setTick] = useState(0)
  const refresh = () => setTick((t) => t + 1)

  const act = (fn: (id: PanelId) => void) => (id: PanelId) => {
    fn(id)
    refresh()
  }

  return (
    <DropdownMenu onOpenChange={(open) => open && refresh()}>
      <Tooltip>
        <TooltipTrigger asChild>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              disabled={!dockActive}
              className="h-8 gap-1.5 px-2"
              aria-label="Panels: show, hide, float, pop out, or dock back"
            >
              <LayoutGrid className="h-4 w-4" />
              <span className="hidden xl:inline">Panels</span>
              <ChevronDown className="h-3.5 w-3.5 opacity-60" />
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent>Panels — show, hide, float, pop out, dock back</TooltipContent>
      </Tooltip>
      <DropdownMenuContent align="end" className="min-w-[300px] max-h-[70vh] overflow-y-auto">
        <DropdownMenuLabel>Panels</DropdownMenuLabel>
        {PANEL_MENU_ORDER.filter((id) => !PANEL_DEFS[id].requiresEdit || canEdit).map((id) => {
          const hiddenRegion = getHiddenRegionForPanel(id)
          const open = isPanelOpen(id) || hiddenRegion !== null
          const location = getPanelLocation(id)
          const title = PANEL_DEFS[id].title
          return (
            <DropdownMenuItem
              key={id}
              onSelect={(e) => {
                e.preventDefault()
                act(togglePanel)(id)
              }}
              aria-checked={open}
            >
              <span className="w-4 shrink-0">{open && <Check className="h-3.5 w-3.5" />}</span>
              <span className="flex-1 min-w-0">
                <span className="block truncate">{title}</span>
                {hiddenRegion ? (
                  <span className="block text-[0.65rem] text-muted-foreground">
                    {REGION_LABELS[hiddenRegion]} group hidden — click to show
                  </span>
                ) : (
                  open &&
                  location !== 'grid' && (
                    <span className="block text-[0.65rem] text-muted-foreground">
                      {location === 'floating' ? 'Floating window' : 'Separate window'}
                    </span>
                  )
                )}
              </span>
              <span className="flex items-center gap-0.5 shrink-0">
                {open && location !== 'grid' && !hiddenRegion ? (
                  <button
                    type="button"
                    title={`Dock ${title} back into place`}
                    aria-label={`Dock ${title} back into place`}
                    className="p-1 rounded text-muted-foreground hover:text-foreground hover:bg-muted"
                    onClick={(e) => {
                      e.stopPropagation()
                      act(dockPanelBack)(id)
                    }}
                  >
                    <Undo2 className="h-3.5 w-3.5" />
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      title={`Float ${title}`}
                      aria-label={`Float ${title}`}
                      className="p-1 rounded text-muted-foreground hover:text-foreground hover:bg-muted"
                      onClick={(e) => {
                        e.stopPropagation()
                        act(floatPanel)(id)
                      }}
                    >
                      <PictureInPicture2 className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      title={`Pop out ${title} to a new window`}
                      aria-label={`Pop out ${title} to a new window`}
                      className="p-1 rounded text-muted-foreground hover:text-foreground hover:bg-muted"
                      onClick={(e) => {
                        e.stopPropagation()
                        act(popOutPanel)(id)
                      }}
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                    </button>
                  </>
                )}
              </span>
            </DropdownMenuItem>
          )
        })}
        <DropdownMenuSeparator />
        <p className="px-2 py-1 text-[0.65rem] text-muted-foreground">
          Hidden panels reopen where they were. Whole left/right/bottom
          groups toggle from the top bar. Ctrl+K lists the same controls.
        </p>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
