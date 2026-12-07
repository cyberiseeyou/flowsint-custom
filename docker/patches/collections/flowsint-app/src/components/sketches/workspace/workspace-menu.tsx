import { useState } from 'react'
import { LayoutDashboard, Check, RotateCcw, Save, ChevronDown } from 'lucide-react'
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
import { useWorkspaceStore } from '@/stores/workspace-store'
import { PRESET_NAMES } from './panel-defs'
import { applyPreset, resetLayout, saveAsDefaultLayout } from './workspace-actions'

/**
 * Top-bar workspace preset menu (Track I5): the five preset
 * arrangements plus layout persistence actions. Panel show/hide
 * and window controls live in the sibling PanelLauncher; presets
 * also remain on the status bar and Alt+Shift+1…5.
 */
export const PresetMenu = ({ sketchId }: { sketchId: string }) => {
  const activePreset = useWorkspaceStore((s) => s.activePreset[sketchId])
  const dockActive = useWorkspaceStore((s) => s.dockActive)
  const [, setTick] = useState(0)
  const refresh = () => setTick((t) => t + 1)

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
              aria-label="Workspace preset"
            >
              <LayoutDashboard className="h-4 w-4" />
              <span className="hidden xl:inline">{activePreset ?? 'Workspace'}</span>
              <ChevronDown className="h-3.5 w-3.5 opacity-60" />
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent>Workspace preset layout</TooltipContent>
      </Tooltip>
      <DropdownMenuContent align="end" className="min-w-[220px]">
        <DropdownMenuLabel>Workspace preset</DropdownMenuLabel>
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
            <span className="text-xs text-muted-foreground">Alt+Shift+{i + 1}</span>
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

/**
 * @deprecated Track I5 split the old combined menu into
 * PresetMenu (presets) + PanelLauncher (panels/windows), both in
 * the top bar. Kept as an alias so any remaining importer keeps
 * compiling during integration; new code uses PresetMenu.
 */
export const WorkspaceMenu = PresetMenu
