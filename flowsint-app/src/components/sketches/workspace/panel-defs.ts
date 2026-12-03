/**
 * Panel metadata for the dockable sketch workspace.
 *
 * Component implementations live in `panels.tsx`; this module is the
 * shared vocabulary used by presets, actions, menus, and the command
 * palette. Panel ids double as dockview component names.
 */
export const PANEL_IDS = [
  'graph',
  'table',
  'map',
  'relationships',
  'entities',
  'collections',
  'review',
  'activity',
  'enrichers',
  'add',
  'details',
  'notes',
  'chat',
  'console',
  'analyses',
  'flows',
  'timeline'
] as const

export type PanelId = (typeof PANEL_IDS)[number]

export interface PanelDef {
  id: PanelId
  title: string
  /** Panels that only make sense with edit permission. */
  requiresEdit?: boolean
  /** Where the panel opens when added on demand. */
  openDirection: 'left' | 'right' | 'above' | 'below' | 'within'
  initialWidth?: number
  initialHeight?: number
}

export const PANEL_DEFS: Record<PanelId, PanelDef> = {
  graph: { id: 'graph', title: 'Graph', openDirection: 'within' },
  table: { id: 'table', title: 'Table', openDirection: 'within' },
  map: { id: 'map', title: 'Map', openDirection: 'within' },
  relationships: { id: 'relationships', title: 'Relationships', openDirection: 'within' },
  entities: { id: 'entities', title: 'Entities', openDirection: 'left', initialWidth: 320 },
  collections: { id: 'collections', title: 'Collections', openDirection: 'left', initialWidth: 320 },
  review: { id: 'review', title: 'Review', openDirection: 'left', initialWidth: 380 },
  activity: { id: 'activity', title: 'Activity', openDirection: 'below', initialHeight: 260 },
  enrichers: { id: 'enrichers', title: 'Enrichers', openDirection: 'left', initialWidth: 360 },
  add: { id: 'add', title: 'Add', openDirection: 'left', initialWidth: 320, requiresEdit: true },
  details: { id: 'details', title: 'Details', openDirection: 'right', initialWidth: 340 },
  notes: { id: 'notes', title: 'Notes', openDirection: 'right', initialWidth: 420 },
  chat: { id: 'chat', title: 'Assistant', openDirection: 'right', initialWidth: 400 },
  console: { id: 'console', title: 'Console', openDirection: 'below', initialHeight: 240 },
  analyses: { id: 'analyses', title: 'Analyses', openDirection: 'left', initialWidth: 320 },
  flows: { id: 'flows', title: 'Flows', openDirection: 'left', initialWidth: 320 },
  timeline: { id: 'timeline', title: 'Timeline', openDirection: 'below', initialHeight: 320 }
}

/** Panels shown in the Panels menu / palette, in display order. */
export const PANEL_MENU_ORDER: PanelId[] = [
  'graph',
  'table',
  'map',
  'relationships',
  'entities',
  'collections',
  'review',
  'activity',
  'enrichers',
  'add',
  'details',
  'notes',
  'chat',
  'console',
  'analyses',
  'flows',
  'timeline'
]

export const PRESET_NAMES = ['Investigate', 'Review', 'Timeline', 'Dossier', 'Automate'] as const
export type PresetName = (typeof PRESET_NAMES)[number]
