import { describe, expect, it } from 'vitest'
import {
  dockBackPlacement,
  isPanelVisible,
  migrateWorkspaceStorage,
  placementFromSnapshot,
  resolveOpenPlacement,
  sanitizeDockLayout,
  togglePanelVisibility,
  visiblePanelIds,
  type PanelPlacement
} from './panel-state'

/**
 * Track I5: panel launcher visibility logic + persisted layout
 * migration. The launcher and workspace actions are thin shells
 * over these pure functions; dockview itself is exercised live by
 * the coordinator (see I5-REPORT.md checklist).
 */

describe('panel visibility', () => {
  it('lists visible panels in menu order', () => {
    expect(visiblePanelIds(['review', 'graph', 'chat'])).toEqual([
      'graph',
      'review',
      'chat'
    ])
    expect(isPanelVisible(['graph'], 'graph')).toBe(true)
    expect(isPanelVisible(['graph'], 'review')).toBe(false)
  })

  it('toggle closes an open panel and opens a hidden one', () => {
    const closed = togglePanelVisibility(['graph', 'review'], 'review')
    expect(closed.action).toBe('close')
    expect(closed.nextOpenIds).toEqual(['graph'])

    const opened = togglePanelVisibility(['graph'], 'timeline')
    expect(opened.action).toBe('open')
    expect(opened.nextOpenIds).toEqual(['graph', 'timeline'])
  })
})

describe('placement resolution', () => {
  const lastInLeftStack: PanelPlacement = {
    location: 'grid',
    groupPanelIds: ['entities', 'review', 'activity'],
    index: 1,
    floating: null
  }

  it('reopens in the last group when a sibling is still docked', () => {
    expect(
      resolveOpenPlacement('review', ['graph', 'entities'], lastInLeftStack)
    ).toEqual({ mode: 'within', referencePanelId: 'entities', index: 1 })
  })

  it('falls back to the default dock when no sibling remains', () => {
    // Review defaults to the left of the graph.
    expect(resolveOpenPlacement('review', ['graph'], lastInLeftStack)).toEqual(
      { mode: 'adjacent', referencePanelId: 'graph', direction: 'left' }
    )
    // Details defaults to the right; Timeline below.
    expect(resolveOpenPlacement('details', ['graph'], undefined)).toEqual({
      mode: 'adjacent',
      referencePanelId: 'graph',
      direction: 'right'
    })
    expect(resolveOpenPlacement('timeline', ['graph'], undefined)).toEqual({
      mode: 'adjacent',
      referencePanelId: 'graph',
      direction: 'below'
    })
    // View panels open within the graph group.
    expect(resolveOpenPlacement('table', ['graph'], undefined).mode).toBe(
      'within'
    )
  })

  it('restores floating bounds and popout state', () => {
    const floating: PanelPlacement = {
      location: 'floating',
      groupPanelIds: ['chat'],
      index: 0,
      floating: { x: 120, y: 90, width: 640, height: 480 }
    }
    expect(resolveOpenPlacement('chat', ['graph'], floating)).toEqual({
      mode: 'floating',
      bounds: { x: 120, y: 90, width: 640, height: 480 }
    })
    expect(
      resolveOpenPlacement('chat', ['graph'], { ...floating, location: 'popout', floating: null })
    ).toEqual({ mode: 'popout' })
  })

  it('opens at the root when nothing is docked', () => {
    expect(resolveOpenPlacement('graph', [], undefined)).toEqual({
      mode: 'root'
    })
  })

  it('dock-back always uses the default dock, never floating history', () => {
    expect(dockBackPlacement('chat', ['graph', 'details'])).toEqual({
      mode: 'adjacent',
      referencePanelId: 'graph',
      direction: 'right'
    })
    expect(dockBackPlacement('entities', ['graph'])).toEqual({
      mode: 'adjacent',
      referencePanelId: 'graph',
      direction: 'left'
    })
  })

  it('validates placement snapshots', () => {
    expect(
      placementFromSnapshot({
        location: 'grid',
        groupPanelIds: ['entities', 'sidebar', 'review'],
        index: 2.7
      })
    ).toEqual({
      location: 'grid',
      groupPanelIds: ['entities', 'review'],
      index: 2,
      floating: null
    })
    expect(placementFromSnapshot({ location: 'sidebar' })).toBeNull()
    expect(placementFromSnapshot(null)).toBeNull()
  })
})

const leaf = (id: string, views: string[]) => ({
  type: 'leaf',
  data: { id, views, activeView: views[0] },
  size: 300
})

const layoutWithSidebar = () => ({
  grid: {
    root: {
      type: 'branch',
      data: [
        leaf('g-left', ['sidebar', 'entities']),
        leaf('g-center', ['graph']),
        leaf('g-gone', ['sidebar'])
      ],
      size: 1000
    },
    width: 1200,
    height: 800,
    orientation: 'HORIZONTAL'
  },
  panels: {
    sidebar: { id: 'sidebar', component: 'sidebar', title: 'Menu' },
    entities: { id: 'entities', component: 'entities', title: 'Entities' },
    graph: { id: 'graph', component: 'graph', title: 'Graph' },
    mystery: { id: 'mystery', component: 'mystery', title: '?' }
  },
  activeGroup: 'g-center',
  floatingGroups: [
    { data: { id: 'f1', views: ['sidebar'] }, position: { left: 0, top: 0, width: 100, height: 100 } },
    { data: { id: 'f2', views: ['graph'] }, position: { left: 0, top: 0, width: 100, height: 100 } }
  ],
  popoutGroups: []
})

describe('layout migration', () => {
  it('strips sidebar/unknown panels and prunes the grid', () => {
    const sanitized = sanitizeDockLayout(layoutWithSidebar()) as unknown as {
      panels: Record<string, unknown>
      grid: { root: { data: Array<{ data: { views: string[] } }> } }
      floatingGroups: Array<{ data: { views: string[] } }>
    }
    expect(sanitized).not.toBeNull()
    expect(Object.keys(sanitized.panels).sort()).toEqual(['entities', 'graph'])
    // The all-sidebar leaf is gone; the mixed leaf keeps entities.
    const leaves = sanitized.grid.root.data
    expect(leaves).toHaveLength(2)
    expect(leaves[0].data.views).toEqual(['entities'])
    expect(leaves[1].data.views).toEqual(['graph'])
    // Floating groups referencing only removed panels are dropped.
    expect(sanitized.floatingGroups).toHaveLength(1)
    expect(sanitized.floatingGroups[0].data.views).toEqual(['graph'])
  })

  it('collapses a branch left with a single child', () => {
    const layout = layoutWithSidebar()
    layout.grid.root.data = [leaf('g-only', ['graph']), leaf('g-gone', ['sidebar'])]
    const sanitized = sanitizeDockLayout(layout) as unknown as {
      grid: { root: { type: string; data: { views: string[] } } }
    }
    expect(sanitized.grid.root.type).toBe('leaf')
    expect(sanitized.grid.root.data.views).toEqual(['graph'])
  })

  it('returns null for unusable layouts so callers use a preset', () => {
    expect(sanitizeDockLayout(null)).toBeNull()
    expect(sanitizeDockLayout('nope')).toBeNull()
    expect(sanitizeDockLayout({ panels: {}, grid: { root: leaf('g', []) } })).toBeNull()
    expect(
      sanitizeDockLayout({
        panels: { sidebar: { id: 'sidebar', component: 'sidebar' } },
        grid: { root: leaf('g', ['sidebar']) }
      })
    ).toBeNull()
  })

  it('keeps a graph-less layout (workspace re-opens the graph)', () => {
    const sanitized = sanitizeDockLayout({
      grid: { root: leaf('g', ['entities']) },
      panels: { entities: { id: 'entities', component: 'entities' } }
    })
    expect(sanitized).not.toBeNull()
  })

  it('migrates whole workspace storage, dropping bad sketches only', () => {
    const migrated = migrateWorkspaceStorage({
      layouts: {
        'sketch-good': layoutWithSidebar(),
        'sketch-bad': { panels: { sidebar: {} }, grid: { root: leaf('g', ['sidebar']) } },
        'sketch-junk': 42
      },
      defaultLayout: layoutWithSidebar(),
      activePreset: { 'sketch-good': 'Review', 'sketch-bad': 7 },
      lastPlacements: {
        'sketch-good': {
          review: { location: 'grid', groupPanelIds: ['entities'], index: 0 },
          sidebar: { location: 'grid', groupPanelIds: [], index: 0 }
        }
      },
      isSidebarCollapsed: true
    })
    expect(Object.keys(migrated.layouts)).toEqual(['sketch-good'])
    expect(migrated.defaultLayout).not.toBeNull()
    expect(migrated.activePreset).toEqual({ 'sketch-good': 'Review' })
    expect(Object.keys(migrated.lastPlacements['sketch-good'])).toEqual(['review'])
  })

  it('migrates empty/garbage storage to defaults', () => {
    expect(migrateWorkspaceStorage(undefined)).toEqual({
      layouts: {},
      defaultLayout: null,
      activePreset: {},
      lastPlacements: {}
    })
  })
})
