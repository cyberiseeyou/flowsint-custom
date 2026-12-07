import {
  CalendarRange,
  ExternalLink,
  LayoutDashboard,
  PanelBottom,
  PictureInPicture2,
  Presentation,
  RotateCcw,
  Save,
  Undo2
} from 'lucide-react'
import { CommandGroup, CommandItem, CommandSeparator } from '@/components/ui/command'
import { PANEL_DEFS, PANEL_MENU_ORDER, PRESET_NAMES } from './panel-defs'
import {
  applyPreset,
  dockPanelBack,
  floatPanel,
  getPanelLocation,
  isPanelOpen,
  openPanel,
  popOutPanel,
  resetLayout,
  saveAsDefaultLayout,
  togglePanel
} from './workspace-actions'
import { useCoordinationStore } from '@/stores/coordination-store'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
import { useParams } from '@tanstack/react-router'

/**
 * Command-palette (Ctrl+J) workspace actions: preset switching,
 * panel show/hide toggles, float/pop-out/dock-back window
 * controls, and layout persistence. Rendered inside the palette's
 * sketch context; `onDone` closes the palette. Mirrors the
 * top-bar Panels launcher so every window control is reachable
 * from the keyboard.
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
            keywords={['panel', 'toggle', 'show', 'hide', PANEL_DEFS[id].title.toLowerCase()]}
            onSelect={run(() => togglePanel(id))}
          >
            <div className="flex items-center gap-2">
              <PanelBottom className="h-4 w-4" />
              <span>
                {isPanelOpen(id) ? 'Hide' : 'Show'} panel: {PANEL_DEFS[id].title}
              </span>
            </div>
          </CommandItem>
        ))}
        {PANEL_MENU_ORDER.map((id) => {
          const location = getPanelLocation(id)
          const title = PANEL_DEFS[id].title
          if (location === 'floating' || location === 'popout') {
            return (
              <CommandItem
                key={`dock-${id}`}
                value={`dock panel back ${title.toLowerCase()}`}
                keywords={['panel', 'dock', 'back', 'restore', 'window', title.toLowerCase()]}
                onSelect={run(() => dockPanelBack(id))}
              >
                <div className="flex items-center gap-2">
                  <Undo2 className="h-4 w-4" />
                  <span>Dock panel back: {title}</span>
                </div>
              </CommandItem>
            )
          }
          return (
            <CommandItem
              key={`float-${id}`}
              value={`float panel ${title.toLowerCase()}`}
              keywords={['panel', 'float', 'window', title.toLowerCase()]}
              onSelect={run(() => floatPanel(id))}
            >
              <div className="flex items-center gap-2">
                <PictureInPicture2 className="h-4 w-4" />
                <span>Float panel: {title}</span>
              </div>
            </CommandItem>
          )
        })}
        {PANEL_MENU_ORDER.filter((id) => getPanelLocation(id) !== 'popout').map((id) => (
          <CommandItem
            key={`popout-${id}`}
            value={`pop out panel ${PANEL_DEFS[id].title.toLowerCase()}`}
            keywords={['panel', 'pop out', 'window', 'separate', PANEL_DEFS[id].title.toLowerCase()]}
            onSelect={run(() => popOutPanel(id))}
          >
            <div className="flex items-center gap-2">
              <ExternalLink className="h-4 w-4" />
              <span>Pop out panel: {PANEL_DEFS[id].title}</span>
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
