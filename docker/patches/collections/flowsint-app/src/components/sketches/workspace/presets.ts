import type { DockviewApi } from 'dockview-react'
import { PANEL_DEFS, type PanelId, type PresetName } from './panel-defs'

/**
 * Preset workspaces (Blender/DaVinci pattern): named dockview
 * arrangements per investigation task. Building a preset clears the
 * current layout; the result persists per sketch via the workspace
 * store, so user tweaks after applying a preset are kept.
 */

interface AddSpec {
  id: PanelId
  reference?: PanelId
  direction?: 'left' | 'right' | 'above' | 'below' | 'within'
  inactive?: boolean
  width?: number
  height?: number
}

function add(api: DockviewApi, spec: AddSpec): void {
  const def = PANEL_DEFS[spec.id]
  api.addPanel({
    id: spec.id,
    component: spec.id,
    title: def.title,
    position: spec.reference
      ? { referencePanel: spec.reference, direction: spec.direction ?? 'within' }
      : undefined,
    initialWidth: spec.width,
    initialHeight: spec.height,
    inactive: spec.inactive ?? false
  })
}

function setGroupSize(api: DockviewApi, panelId: PanelId, size: { width?: number; height?: number }): void {
  const panel = api.getPanel(panelId)
  try {
    panel?.group.api.setSize(size)
  } catch {
    // Sizing is best-effort; dockview keeps a sane default split.
  }
}

function buildInvestigate(api: DockviewApi): void {
  add(api, { id: 'graph' })
  add(api, { id: 'entities', reference: 'graph', direction: 'left', width: 320 })
  add(api, { id: 'collections', reference: 'entities', direction: 'within', inactive: true })
  add(api, { id: 'review', reference: 'entities', direction: 'within', inactive: true })
  add(api, { id: 'activity', reference: 'entities', direction: 'within', inactive: true })
  add(api, { id: 'enrichers', reference: 'entities', direction: 'within', inactive: true })
  add(api, { id: 'add', reference: 'entities', direction: 'within', inactive: true })
  add(api, { id: 'details', reference: 'graph', direction: 'right', width: 340 })
  add(api, { id: 'notes', reference: 'details', direction: 'within', inactive: true })
  add(api, { id: 'chat', reference: 'details', direction: 'below', height: 420 })
  setGroupSize(api, 'entities', { width: 320 })
  setGroupSize(api, 'details', { width: 340 })
  api.getPanel('graph')?.api.setActive()
}

function buildReview(api: DockviewApi): void {
  add(api, { id: 'graph' })
  add(api, { id: 'review', reference: 'graph', direction: 'left', width: 500 })
  add(api, { id: 'entities', reference: 'review', direction: 'within', inactive: true })
  add(api, { id: 'enrichers', reference: 'review', direction: 'within', inactive: true })
  add(api, { id: 'collections', reference: 'review', direction: 'within', inactive: true })
  add(api, { id: 'details', reference: 'graph', direction: 'right', width: 340 })
  add(api, { id: 'activity', reference: 'graph', direction: 'below', height: 240 })
  setGroupSize(api, 'review', { width: 500 })
  setGroupSize(api, 'details', { width: 340 })
  api.getPanel('review')?.api.setActive()
}

function buildTimeline(api: DockviewApi): void {
  add(api, { id: 'graph' })
  add(api, { id: 'timeline', reference: 'graph', direction: 'below', height: 320 })
  add(api, { id: 'activity', reference: 'timeline', direction: 'within', inactive: true })
  add(api, { id: 'details', reference: 'graph', direction: 'right', width: 340 })
  add(api, { id: 'entities', reference: 'details', direction: 'within', inactive: true })
  add(api, { id: 'review', reference: 'details', direction: 'within', inactive: true })
  setGroupSize(api, 'details', { width: 340 })
  setGroupSize(api, 'timeline', { height: 320 })
  api.getPanel('timeline')?.api.setActive()
}

function buildDossier(api: DockviewApi): void {
  add(api, { id: 'graph' })
  add(api, { id: 'analyses', reference: 'graph', direction: 'left', width: 300 })
  add(api, { id: 'entities', reference: 'analyses', direction: 'within', inactive: true })
  add(api, { id: 'notes', reference: 'graph', direction: 'right', width: 480 })
  add(api, { id: 'details', reference: 'notes', direction: 'within', inactive: true })
  add(api, { id: 'chat', reference: 'graph', direction: 'below', height: 320 })
  add(api, { id: 'activity', reference: 'chat', direction: 'within', inactive: true })
  add(api, { id: 'timeline', reference: 'chat', direction: 'within', inactive: true })
  setGroupSize(api, 'analyses', { width: 300 })
  setGroupSize(api, 'notes', { width: 480 })
  api.getPanel('notes')?.api.setActive()
}

function buildAutomate(api: DockviewApi): void {
  add(api, { id: 'graph' })
  add(api, { id: 'enrichers', reference: 'graph', direction: 'left', width: 380 })
  add(api, { id: 'flows', reference: 'enrichers', direction: 'within', inactive: true })
  add(api, { id: 'entities', reference: 'enrichers', direction: 'within', inactive: true })
  add(api, { id: 'details', reference: 'graph', direction: 'right', width: 340 })
  add(api, { id: 'console', reference: 'graph', direction: 'below', height: 260 })
  add(api, { id: 'activity', reference: 'console', direction: 'within', inactive: true })
  setGroupSize(api, 'enrichers', { width: 380 })
  setGroupSize(api, 'details', { width: 340 })
  api.getPanel('graph')?.api.setActive()
}

const BUILDERS: Record<PresetName, (api: DockviewApi) => void> = {
  Investigate: buildInvestigate,
  Review: buildReview,
  Timeline: buildTimeline,
  Dossier: buildDossier,
  Automate: buildAutomate
}

export function buildPreset(api: DockviewApi, name: PresetName): void {
  api.clear()
  BUILDERS[name](api)
}
