import type { DockviewApi, IDockviewPanel } from 'dockview-react'
import { PANEL_DEFS, type PanelId, type PresetName } from './panel-defs'
import { buildPreset } from './presets'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useLayoutStore } from '@/stores/layout-store'

/**
 * Imperative bridge to the mounted dockview instance.
 *
 * The dock workspace registers its api here on mount; toolbar, status
 * bar, command palette, and keyboard shortcuts drive the workspace
 * through these functions. All functions are safe no-ops when no
 * workspace is mounted (non-graph routes).
 */
let dockApi: DockviewApi | null = null
let currentSketchId: string | null = null

export function registerDockApi(api: DockviewApi | null, sketchId: string | null): void {
  dockApi = api
  currentSketchId = sketchId
}

export function getDockApi(): DockviewApi | null {
  return dockApi
}

export function isPanelOpen(id: PanelId): boolean {
  return !!dockApi?.getPanel(id)
}

export function openPanel(id: PanelId): IDockviewPanel | undefined {
  if (!dockApi) return undefined
  const existing = dockApi.getPanel(id)
  if (existing) {
    existing.api.setActive()
    return existing
  }
  const def = PANEL_DEFS[id]
  const reference = dockApi.getPanel('graph') ?? dockApi.activePanel ?? dockApi.panels[0]
  const panel = dockApi.addPanel({
    id,
    component: id,
    title: def.title,
    position: reference
      ? { referencePanel: reference.id, direction: def.openDirection }
      : undefined,
    initialWidth: def.initialWidth,
    initialHeight: def.initialHeight
  })
  panel.api.setActive()
  return panel
}

export function closePanel(id: PanelId): void {
  dockApi?.getPanel(id)?.api.close()
}

export function togglePanel(id: PanelId): void {
  if (isPanelOpen(id)) {
    closePanel(id)
  } else {
    openPanel(id)
  }
}

export function focusPanel(id: PanelId): void {
  openPanel(id)
}

export function applyPreset(name: PresetName): void {
  if (!dockApi || !currentSketchId) return
  buildPreset(dockApi, name)
  useWorkspaceStore.getState().setActivePreset(currentSketchId, name)
  persistLayout()
}

export function resetLayout(): void {
  if (!currentSketchId) return
  useWorkspaceStore.getState().clearLayout(currentSketchId)
  applyPreset('Investigate')
}

export function saveAsDefaultLayout(): void {
  if (!dockApi) return
  useWorkspaceStore.getState().setDefaultLayout(dockApi.toJSON())
}

export function persistLayout(): void {
  if (!dockApi || !currentSketchId) return
  useWorkspaceStore.getState().setLayout(currentSketchId, dockApi.toJSON())
}

export function popOutPanel(id: PanelId): void {
  if (!dockApi) return
  const panel = openPanel(id)
  if (panel) {
    void dockApi.addPopoutGroup(panel)
  }
}

export function floatPanel(id: PanelId): void {
  if (!dockApi) return
  const panel = openPanel(id)
  if (panel) {
    dockApi.addFloatingGroup(panel, {
      x: Math.max(40, window.innerWidth / 2 - 320),
      y: 80,
      width: 640,
      height: 480
    })
  }
}

/**
 * Chat visibility is shared with the floating chat (layout-store
 * `isOpenChat`): opening the dock chat panel flips the same flag the
 * launcher button reads.
 */
export function toggleChatPanel(): void {
  if (!dockApi) return
  if (isPanelOpen('chat')) {
    closePanel('chat')
    useLayoutStore.getState().closeChat()
  } else {
    openPanel('chat')
    useLayoutStore.getState().openChat()
  }
}

export function toggleConsolePanel(): void {
  if (!dockApi) return
  if (isPanelOpen('console')) {
    closePanel('console')
    if (useLayoutStore.getState().isOpenConsole) {
      useLayoutStore.getState().toggleConsole()
    }
  } else {
    openPanel('console')
    if (!useLayoutStore.getState().isOpenConsole) {
      useLayoutStore.getState().toggleConsole()
    }
  }
}
