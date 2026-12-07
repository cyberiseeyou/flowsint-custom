import { describe, expect, it } from 'vitest'
import {
  classifyLayoutRegions,
  createRegionSnapshot,
  findHiddenRegionForPanel,
  flattenEntryBuild,
  insertRegionIntoLayout,
  leafTargets,
  reconcileHiddenRegions,
  regionForPanelDefault,
  regionPanelIdsFromLayout,
  removePanelFromSnapshot,
  sanitizeHiddenRegions,
  verifyRegionRestored,
  type HiddenRegions
} from './group-state'

/**
 * Panel-group hide/show (left/right/bottom dock groups): region
 * classification over preset-shaped split trees, exact hide→show
 * round-trips, sequential multi-region toggles, and storage
 * sanitizing. The imperative rebuild in workspace-actions is a thin
 * shell over these functions and is exercised live by the
 * coordinator; the serialized merge verified here is its fallback.
 */

const leaf = (id: string, views: string[], size: number, activeView?: string) => ({
  type: 'leaf',
  data: { id, views, activeView: activeView ?? views[0] },
  size
})

const branch = (data: unknown[], size: number) => ({ type: 'branch', data, size })

const panelRecord = (id: string) => ({ id, component: id, title: id })

const layout = (root: unknown, panelIds: string[], activeGroup?: string) => ({
  grid: { root, width: 1600, height: 900, orientation: 'HORIZONTAL' },
  panels: Object.fromEntries(panelIds.map((id) => [id, panelRecord(id)])),
  activeGroup,
  floatingGroups: [] as unknown[],
  popoutGroups: [] as unknown[]
})

/** Investigate preset shape: left stack, graph, right column. */
const investigateLayout = (activeGroup = 'g-graph') =>
  layout(
    branch(
      [
        leaf(
          'g-left',
          ['entities', 'collections', 'review', 'activity', 'enrichers', 'add'],
          320
        ),
        leaf('g-graph', ['graph'], 600),
        branch(
          [leaf('g-details', ['details', 'notes'], 420), leaf('g-chat', ['chat'], 300)],
          340
        )
      ],
      1260
    ),
    ['entities', 'collections', 'review', 'activity', 'enrichers', 'add', 'graph', 'details', 'notes', 'chat'],
    activeGroup
  )

/** Review preset shape: review stack, graph over activity, details. */
const reviewLayout = () =>
  layout(
    branch(
      [
        leaf('g-review', ['review', 'entities', 'enrichers', 'collections'], 500),
        branch([leaf('g-graph', ['graph'], 560), leaf('g-activity', ['activity'], 240)], 420),
        leaf('g-details', ['details'], 340)
      ],
      1260
    ),
    ['review', 'entities', 'enrichers', 'collections', 'graph', 'activity', 'details'],
    'g-review'
  )

/** Timeline preset shape: graph over timeline stack, details stack. */
const timelineLayout = () =>
  layout(
    branch(
      [
        branch(
          [leaf('g-graph', ['graph'], 480), leaf('g-timeline', ['timeline', 'activity'], 320)],
          820
        ),
        leaf('g-details', ['details', 'entities', 'review'], 340)
      ],
      1160
    ),
    ['graph', 'timeline', 'activity', 'details', 'entities', 'review'],
    'g-timeline'
  )

describe('region classification', () => {
  it('classifies the Investigate preset (left stack + right column)', () => {
    const classification = classifyLayoutRegions(investigateLayout())
    expect(classification?.centerPanelId).toBe('graph')
    expect(
      classification?.regions.left.flatMap((e) => e.node.type === 'leaf' ? e.node.views : [])
    ).toEqual(['entities', 'collections', 'review', 'activity', 'enrichers', 'add'])
    // The right column is one subtree holding both right groups.
    expect(classification?.regions.right).toHaveLength(1)
    expect(classification?.regions.right[0].node.type).toBe('branch')
    expect(classification?.regions.bottom).toEqual([])
  })

  it('classifies the Review preset (bottom activity under the graph)', () => {
    const classification = classifyLayoutRegions(reviewLayout())
    expect(classification?.regions.left).toHaveLength(1)
    expect(classification?.regions.right).toHaveLength(1)
    expect(classification?.regions.bottom).toHaveLength(1)
    expect(classification?.regions.bottom[0].anchorPanelId).toBe('graph')
  })

  it('classifies the Timeline preset (no left group)', () => {
    const classification = classifyLayoutRegions(timelineLayout())
    expect(classification?.regions.left).toEqual([])
    expect(classification?.regions.bottom).toHaveLength(1)
    expect(classification?.regions.right).toHaveLength(1)
  })

  it('falls back to a view panel as center when the graph is closed', () => {
    const noGraph = layout(
      branch(
        [leaf('g-left', ['entities'], 320), leaf('g-table', ['table'], 600), leaf('g-details', ['details'], 340)],
        1260
      ),
      ['entities', 'table', 'details']
    )
    const classification = classifyLayoutRegions(noGraph)
    expect(classification?.centerPanelId).toBe('table')
    expect(classification?.regions.left).toHaveLength(1)
    expect(classification?.regions.right).toHaveLength(1)
  })

  it('returns null without any center panel', () => {
    const noCenter = layout(
      branch([leaf('g-left', ['entities'], 320), leaf('g-details', ['details'], 340)], 660),
      ['entities', 'details']
    )
    expect(classifyLayoutRegions(noCenter)).toBeNull()
    expect(createRegionSnapshot(noCenter, 'left')).toBeNull()
  })

  it('never classifies panels above the center into a region', () => {
    const withTop = {
      grid: {
        root: branch(
          [
            leaf('g-top', ['activity'], 200),
            branch([leaf('g-left', ['entities'], 320), leaf('g-graph', ['graph'], 600)], 700)
          ],
          900
        ),
        width: 1200,
        height: 900,
        orientation: 'VERTICAL'
      },
      panels: { activity: panelRecord('activity'), entities: panelRecord('entities'), graph: panelRecord('graph') },
      floatingGroups: [],
      popoutGroups: []
    }
    const classification = classifyLayoutRegions(withTop)
    expect(classification?.regions.left).toHaveLength(1)
    expect(classification?.regions.bottom).toEqual([])
    const hidden = createRegionSnapshot(withTop, 'left')
    const visible = hidden?.visibleLayout as unknown as {
      grid: { root: { data: Array<{ data: { views: string[] } }> } }
    }
    // Activity (above center) survives hiding the left group.
    expect(JSON.stringify(visible)).toContain('activity')
  })
})

describe('hide/show round-trips', () => {
  it('hiding the right group removes its panels and expands the center', () => {
    const created = createRegionSnapshot(investigateLayout(), 'right')
    expect(created).not.toBeNull()
    expect(created?.snapshot.panelIds).toEqual(['details', 'notes', 'chat'])
    const visible = created?.visibleLayout as unknown as {
      panels: Record<string, unknown>
      grid: { root: { data: unknown[] } }
    }
    expect(Object.keys(visible.panels)).not.toContain('details')
    expect(visible.grid.root.data).toHaveLength(2)
  })

  it('show restores the exact prior arrangement (Investigate right)', () => {
    const original = investigateLayout()
    const created = createRegionSnapshot(original, 'right')
    const restored = insertRegionIntoLayout(created?.visibleLayout, created!.snapshot)
    expect(restored?.grid).toEqual(original.grid)
    expect(Object.keys(restored!.panels).sort()).toEqual(
      Object.keys(original.panels).sort()
    )
    expect(verifyRegionRestored(restored, created!.snapshot)).toBe(true)
    expect(verifyRegionRestored(created?.visibleLayout, created!.snapshot)).toBe(false)
  })

  it('restores the active group when the active panel was hidden', () => {
    const original = investigateLayout('g-details')
    const created = createRegionSnapshot(original, 'right')
    expect(created?.snapshot.activePanelId).toBe('details')
    const visible = created?.visibleLayout as unknown as { activeGroup?: string }
    expect(visible.activeGroup).toBe('g-graph')
    const restored = insertRegionIntoLayout(created?.visibleLayout, created!.snapshot)
    expect(restored?.activeGroup).toBe('g-details')
    expect(restored?.grid).toEqual(original.grid)
  })

  it('round-trips the Review bottom group', () => {
    const original = reviewLayout()
    const created = createRegionSnapshot(original, 'bottom')
    expect(created?.snapshot.panelIds).toEqual(['activity'])
    const restored = insertRegionIntoLayout(created?.visibleLayout, created!.snapshot)
    expect(restored?.grid).toEqual(original.grid)
  })

  it('round-trips the Timeline bottom and right groups', () => {
    const original = timelineLayout()
    for (const region of ['bottom', 'right'] as const) {
      const created = createRegionSnapshot(original, region)
      const restored = insertRegionIntoLayout(created?.visibleLayout, created!.snapshot)
      expect(restored?.grid).toEqual(original.grid)
    }
  })

  it('sequential hides restore exactly in either show order', () => {
    const original = investigateLayout()
    const hideLeft = createRegionSnapshot(original, 'left')!
    const hideRight = createRegionSnapshot(hideLeft.visibleLayout, 'right')!
    // Show left first, then right.
    const leftFirst = insertRegionIntoLayout(hideRight.visibleLayout, hideLeft.snapshot)!
    const bothA = insertRegionIntoLayout(leftFirst, hideRight.snapshot)
    expect(bothA?.grid).toEqual(original.grid)
    // Show right first, then left.
    const rightFirst = insertRegionIntoLayout(hideRight.visibleLayout, hideRight.snapshot)!
    const bothB = insertRegionIntoLayout(rightFirst, hideLeft.snapshot)
    expect(bothB?.grid).toEqual(original.grid)
  })

  it('preserves panels opened while a group was hidden', () => {
    const original = investigateLayout()
    const created = createRegionSnapshot(original, 'right')!
    // Simulate the live dock after hiding: graph expanded to 940 and
    // the user opened Table within the graph group.
    const visible = created.visibleLayout as unknown as {
      grid: { root: { data: Array<{ data: { views: string[]; activeView: string }; size: number }> } }
      panels: Record<string, unknown>
    }
    visible.grid.root.data[1].size = 940
    visible.grid.root.data[1].data.views = ['graph', 'table']
    visible.grid.root.data[1].data.activeView = 'table'
    visible.panels.table = panelRecord('table')

    const restored = insertRegionIntoLayout(visible, created.snapshot) as unknown as {
      grid: { root: { data: Array<{ data?: { views?: string[] }; size: number }> } }
      panels: Record<string, unknown>
    }
    expect(Object.keys(restored.panels)).toContain('table')
    expect(JSON.stringify(restored.grid)).toContain('table')
    // Right group returns at its recorded width; graph shrinks back.
    expect(restored.grid.root.data[2].size).toBe(340)
    expect(restored.grid.root.data[1].size).toBeCloseTo(600, 5)
    expect(restored.grid.root.data[0].size).toBeCloseTo(320, 5)
  })

  it('leaves floating groups untouched', () => {
    const original = investigateLayout()
    original.floatingGroups = [
      { data: { id: 'f1', views: ['chat'] }, position: { left: 0, top: 0, width: 100, height: 100 } }
    ]
    // Chat lives in the floating group in this variant, not the grid.
    const created = createRegionSnapshot(original, 'right')!
    const visible = created.visibleLayout as unknown as { floatingGroups: unknown[] }
    expect(visible.floatingGroups).toEqual(original.floatingGroups)
  })

  it('returns null when the region is empty', () => {
    expect(createRegionSnapshot(timelineLayout(), 'left')).toBeNull()
  })

  it('round-trips a region split into two groups', () => {
    // User split the left side into two side-by-side groups.
    const original = layout(
      branch(
        [
          leaf('g-a', ['entities', 'collections'], 260),
          leaf('g-b', ['review', 'activity'], 300),
          leaf('g-graph', ['graph'], 560),
          leaf('g-details', ['details'], 340)
        ],
        1460
      ),
      ['entities', 'collections', 'review', 'activity', 'graph', 'details'],
      'g-graph'
    )
    const created = createRegionSnapshot(original, 'left')!
    expect(created.snapshot.entries).toHaveLength(2)
    const restored = insertRegionIntoLayout(created.visibleLayout, created.snapshot)
    expect(restored?.grid).toEqual(original.grid)
    expect(verifyRegionRestored(restored, created.snapshot)).toBe(true)
  })
})

describe('imperative rebuild plan', () => {
  it('plans leaf splits from the anchor for the right column', () => {
    const created = createRegionSnapshot(investigateLayout(), 'right')!
    const steps = flattenEntryBuild(created.snapshot.entries[0])
    expect(steps.map((s) => [s.panelId, s.referencePanelId, s.direction])).toEqual([
      ['details', 'graph', 'right'],
      ['notes', 'details', 'within'],
      ['chat', 'details', 'below']
    ])
    expect(steps[1].inactive).toBe(true)
    expect(steps[0].initialWidth).toBe(340)
  })

  it('computes per-group target sizes', () => {
    const created = createRegionSnapshot(investigateLayout(), 'right')!
    const targets = leafTargets(created.snapshot.entries[0])
    expect(targets).toEqual([
      { views: ['details', 'notes'], activeView: 'details', width: 340, height: 420 },
      { views: ['chat'], activeView: 'chat', width: 340, height: 300 }
    ])
  })
})

describe('snapshot mutation and lookup', () => {
  it('removes a panel closed while its group was hidden', () => {
    const created = createRegionSnapshot(investigateLayout(), 'right')!
    const pruned = removePanelFromSnapshot(created.snapshot, 'notes')
    expect(pruned?.panelIds).toEqual(['details', 'chat'])
    const restored = insertRegionIntoLayout(created.visibleLayout, pruned!)
    expect(Object.keys(restored!.panels)).not.toContain('notes')
    expect(verifyRegionRestored(restored, pruned!)).toBe(true)
  })

  it('returns null when the last hidden panel is removed', () => {
    const created = createRegionSnapshot(reviewLayout(), 'bottom')!
    expect(removePanelFromSnapshot(created.snapshot, 'activity')).toBeNull()
  })

  it('finds hidden panels and default regions', () => {
    const created = createRegionSnapshot(investigateLayout(), 'left')!
    const hidden: HiddenRegions = { left: created.snapshot }
    expect(findHiddenRegionForPanel(hidden, 'review')).toBe('left')
    expect(findHiddenRegionForPanel(hidden, 'details')).toBeNull()
    expect(regionForPanelDefault('entities')).toBe('left')
    expect(regionForPanelDefault('chat')).toBe('right')
    expect(regionForPanelDefault('timeline')).toBe('bottom')
    expect(regionForPanelDefault('graph')).toBeNull()
  })
})

describe('reconcile and storage sanitizing', () => {
  it('merges a snapshot back when the restored layout occupies its territory', () => {
    const original = investigateLayout()
    const created = createRegionSnapshot(original, 'right')!
    // Restored layout has a right group again (details only): the
    // snapshot's remaining panels merge in and the region shows.
    const layoutWithDetails = insertRegionIntoLayout(
      created.visibleLayout,
      removePanelFromSnapshot(
        removePanelFromSnapshot(created.snapshot, 'notes')!,
        'chat'
      )!
    )!
    const reconciled = reconcileHiddenRegions(layoutWithDetails, {
      right: created.snapshot
    })
    expect(reconciled.hidden).toEqual({})
    expect(Object.keys(reconciled.layout.panels).sort()).toEqual(
      Object.keys(original.panels).sort()
    )
    // Recovery path: every panel is back in the right region, even
    // though the merged grouping follows the pruned subtrees.
    expect(
      regionPanelIdsFromLayout(reconciled.layout, 'right').sort()
    ).toEqual(['chat', 'details', 'notes'])
  })

  it('keeps snapshots whose territory is still empty', () => {
    const created = createRegionSnapshot(investigateLayout(), 'right')!
    const reconciled = reconcileHiddenRegions(created.visibleLayout, {
      right: created.snapshot
    })
    expect(reconciled.hidden.right?.panelIds).toEqual(['details', 'notes', 'chat'])
  })

  it('sanitizes stored hidden regions and drops garbage', () => {
    const created = createRegionSnapshot(investigateLayout(), 'left')!
    const stored = JSON.parse(
      JSON.stringify({ 'sketch-1': { left: created.snapshot }, 'sketch-2': 42 })
    )
    const sanitized = sanitizeHiddenRegions(stored)
    expect(sanitized['sketch-1'].left?.panelIds).toEqual(created.snapshot.panelIds)
    expect(sanitized['sketch-2']).toBeUndefined()
    expect(sanitizeHiddenRegions(undefined)).toEqual({})
    expect(
      sanitizeHiddenRegions({ s: { left: { entries: 'nope' } } })
    ).toEqual({})
  })
})
