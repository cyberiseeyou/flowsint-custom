import { CalendarRange, LayoutDashboard, PanelBottom, Presentation, RotateCcw, Save } from 'lucide-react'
import { CommandGroup, CommandItem, CommandSeparator } from '@/components/ui/command'
import { PANEL_DEFS, PANEL_MENU_ORDER, PRESET_NAMES } from './panel-defs'
import {
  applyPreset,
  isPanelOpen,
  openPanel,
  resetLayout,
  saveAsDefaultLayout,
  togglePanel
} from './workspace-actions'
import { useCoordinationStore } from '@/stores/coordination-store'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
import { useParams } from '@tanstack/react-router'

/**
 * Command-palette (Ctrl+J) workspace actions: preset switching,
 * panel toggles, and layout persistence. Rendered inside the
 * palette's sketch context; `onDone` closes the palette.
 */
export const WorkspaceCommands = ({ onDone }: { onDone: () => void }) => {
  const params = useParams({ strict: false }) as { id?: string }
  const run = (fn: () => void) => () => {
    fn()
    onDone()
  }
  return (
    <>
      <CommandGroup heading="Timeline & Dossier">
        <CommandItem
          value="timeline: open"
          keywords={['timeline', 'chronology', 'events', 'brush']}
          onSelect={run(() => openPanel('timeline'))}
        >
          <div className="flex items-center gap-2">
            <CalendarRange className="h-4 w-4" />
            <span>Timeline: Open</span>
          </div>
        </CommandItem>
        <CommandItem
          value="dossier: briefing mode"
          keywords={['briefing', 'dossier', 'presentation', 'highlights']}
          onSelect={run(() => {
            openPanel('graph')
            useCoordinationStore.getState().openBriefing(0)
          })}
        >
          <div className="flex items-center gap-2">
            <Presentation className="h-4 w-4" />
            <span>Dossier: Briefing mode</span>
          </div>
        </CommandItem>
        <CommandItem
          value="timeline: clear brush"
          keywords={['timeline', 'brush', 'clear', 'temporal']}
          onSelect={run(() => {
            if (params.id) {
              useDeclutterStore.getState().setTemporalBrush(params.id, null)
            }
          })}
        >
          <div className="flex items-center gap-2">
            <CalendarRange className="h-4 w-4" />
            <span>Timeline: Clear brush</span>
          </div>
        </CommandItem>
      </CommandGroup>
      <CommandSeparator />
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
