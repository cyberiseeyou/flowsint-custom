import { useState } from 'react'
import { LayoutDashboard, Check, RotateCcw, Save } from 'lucide-react'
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
import { PANEL_DEFS, PANEL_MENU_ORDER, PRESET_NAMES } from './panel-defs'
import {
  applyPreset,
  floatPanel,
  isPanelOpen,
  popOutPanel,
  resetLayout,
  saveAsDefaultLayout,
  togglePanel
} from './workspace-actions'

/**
 * Toolbar Workspace menu: preset switcher, panel checklist, and
 * layout persistence actions. Lives in the graph toolbar's
 * top-right cluster.
 */
export const WorkspaceMenu = ({ sketchId }: { sketchId: string }) => {
  const { canEdit } = usePermissions()
  const activePreset = useWorkspaceStore((s) => s.activePreset[sketchId])
  const [, setTick] = useState(0)
  const refresh = () => setTick((t) => t + 1)

  return (
    <DropdownMenu onOpenChange={(open) => open && refresh()}>
      <Tooltip>
        <TooltipTrigger asChild>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              title="Workspace layout"
              className="h-7 w-7 relative items-center shadow-none"
            >
              <LayoutDashboard className="h-4 w-4 opacity-70" />
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent>Workspace layout</TooltipContent>
      </Tooltip>
      <DropdownMenuContent align="end" className="min-w-[220px]">
        <DropdownMenuLabel>Workspace</DropdownMenuLabel>
        {PRESET_NAMES.map((name, i) => (
          <DropdownMenuItem
            key={name}
            onClick={() => {
              applyPreset(name)
              refresh()
            }}
          >
            <span className="w-4">{activePreset === name && <Check className="h-3.5 w-3.5" />}</span>
            <span className="flex-1">{name}</span>
            <span className="text-xs text-muted-foreground">Alt+{i + 1}</span>
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Panels</DropdownMenuLabel>
        {PANEL_MENU_ORDER.filter((id) => !PANEL_DEFS[id].requiresEdit || canEdit).map((id) => (
          <DropdownMenuItem
            key={id}
            onSelect={(e) => {
              e.preventDefault()
              togglePanel(id)
              refresh()
            }}
          >
            <span className="w-4">{isPanelOpen(id) && <Check className="h-3.5 w-3.5" />}</span>
            <span className="flex-1">{PANEL_DEFS[id].title}</span>
            <button
              type="button"
              title={`Float ${PANEL_DEFS[id].title}`}
              className="text-xs text-muted-foreground hover:text-foreground px-1"
              onClick={(e) => {
                e.stopPropagation()
                floatPanel(id)
              }}
            >
              Float
            </button>
            <button
              type="button"
              title={`Pop out ${PANEL_DEFS[id].title}`}
              className="text-xs text-muted-foreground hover:text-foreground px-1"
              onClick={(e) => {
                e.stopPropagation()
                popOutPanel(id)
              }}
            >
              Pop out
            </button>
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => saveAsDefaultLayout()}>
          <Save className="h-3.5 w-3.5" /> Save as default layout
        </DropdownMenuItem>
        <DropdownMenuItem
          onClick={() => {
            resetLayout()
            refresh()
          }}
        >
          <RotateCcw className="h-3.5 w-3.5" /> Reset layout
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
