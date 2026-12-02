import { LayoutDashboard, PanelBottom, RotateCcw, Save } from 'lucide-react'
import { CommandGroup, CommandItem, CommandSeparator } from '@/components/ui/command'
import { PANEL_DEFS, PANEL_MENU_ORDER, PRESET_NAMES } from './panel-defs'
import {
  applyPreset,
  isPanelOpen,
  resetLayout,
  saveAsDefaultLayout,
  togglePanel
} from './workspace-actions'

/**
 * Command-palette (Ctrl+J) workspace actions: preset switching,
 * panel toggles, and layout persistence. Rendered inside the
 * palette's sketch context; `onDone` closes the palette.
 */
export const WorkspaceCommands = ({ onDone }: { onDone: () => void }) => {
  const run = (fn: () => void) => () => {
    fn()
    onDone()
  }
  return (
    <>
      <CommandGroup heading="Workspace">
        {PRESET_NAMES.map((name) => (
          <CommandItem
            key={name}
            value={`workspace: ${name.toLowerCase()}`}
            keywords={['workspace', 'layout', 'preset', name.toLowerCase()]}
            onSelect={run(() => applyPreset(name))}
          >
            <div className="flex items-center gap-2">
              <LayoutDashboard className="h-4 w-4" />
              <span>Workspace: {name}</span>
            </div>
          </CommandItem>
        ))}
        {PANEL_MENU_ORDER.map((id) => (
          <CommandItem
            key={id}
            value={`toggle panel ${PANEL_DEFS[id].title.toLowerCase()}`}
            keywords={['panel', 'toggle', PANEL_DEFS[id].title.toLowerCase()]}
            onSelect={run(() => togglePanel(id))}
          >
            <div className="flex items-center gap-2">
              <PanelBottom className="h-4 w-4" />
              <span>
                {isPanelOpen(id) ? 'Close' : 'Open'} panel: {PANEL_DEFS[id].title}
              </span>
            </div>
          </CommandItem>
        ))}
        <CommandItem
          value="save layout as default"
          keywords={['layout', 'default', 'save']}
          onSelect={run(() => saveAsDefaultLayout())}
        >
          <div className="flex items-center gap-2">
            <Save className="h-4 w-4" />
            <span>Save layout as default</span>
          </div>
        </CommandItem>
        <CommandItem
          value="reset layout"
          keywords={['layout', 'reset', 'restore']}
          onSelect={run(() => resetLayout())}
        >
          <div className="flex items-center gap-2">
            <RotateCcw className="h-4 w-4" />
            <span>Reset layout</span>
          </div>
        </CommandItem>
      </CommandGroup>
      <CommandSeparator />
    </>
  )
}
