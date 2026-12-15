import { describe, it, expect } from 'vitest'
import {
  dateExtent,
  extractLocationPoints,
  filterByDateWindow,
  nodeDateMs
} from './map-timeline'
import type { GraphNode } from '@/types'

const node = (overrides: Partial<GraphNode>): GraphNode =>
  ({
    id: 'n1',
    nodeType: 'Location',
    nodeLabel: 'Locust St',
    nodeProperties: {},
    nodeSize: 5,
    nodeColor: null,
    nodeIcon: null,
    nodeImage: null,
    nodeFlag: null,
    nodeShape: null,
    nodeMetadata: {},
    x: 0,
    y: 0,
    ...overrides
  }) as GraphNode

describe('nodeDateMs', () => {
  it('prefers reported_at over collected_at', () => {
    const ms = nodeDateMs(
      node({
        nodeProperties: { reported_at: '2024-03-01', collected_at: '2026-01-01' }
      })
    )
    expect(new Date(ms!).toISOString().slice(0, 10)).toBe('2024-03-01')
  })
  it('handles epoch seconds and junk', () => {
    expect(nodeDateMs(node({ nodeProperties: { collected_at: 1700000000 } }))).toBe(
      1700000000000
    )
    expect(nodeDateMs(node({ nodeProperties: { reported_at: 'unknown' } }))).toBeNull()
    expect(nodeDateMs(node({}))).toBeNull()
  })
})

describe('extractLocationPoints', () => {
  it('includes location/address/imagery/lat-lon nodes, excludes people', () => {
    const points = extractLocationPoints(
      [
        node({ id: 'a', nodeType: 'Location', nodeProperties: { address: '1 Main St', city: 'Terre Haute', state: 'IN', reported_at: '2023-05-01' } }),
        node({ id: 'b', nodeType: 'Imagery', nodeImage: 'https://x/img.jpg', nodeProperties: { latitude: '39.46', longitude: '-87.41', captured_at: '2025-06-15' } }),
        node({ id: 'c', nodeType: 'Individual', nodeProperties: { address: '2 Oak Ave' } }),
        node({ id: 'd', nodeType: 'Individual', nodeProperties: {} })
      ],
      () => '#123456'
    )
    expect(points.map((p) => p.nodeId)).toEqual(['a', 'b', 'c'])
    expect(points[0].address).toBe('1 Main St, Terre Haute, IN')
    expect(points[0].dateLabel).toBe('2023-05-01')
    expect(points[1]).toMatchObject({ lat: 39.46, lon: -87.41, imageUrl: 'https://x/img.jpg' })
    expect(points[2].dateMs).toBeNull()
  })
})

describe('dateExtent + filterByDateWindow', () => {
  const points = extractLocationPoints(
    [
      node({ id: 'a', nodeProperties: { reported_at: '2020-01-01' } }),
      node({ id: 'b', nodeProperties: { reported_at: '2024-01-01' } }),
      node({ id: 'c', nodeProperties: {} })
    ],
    () => null
  )
  it('computes extent and counts', () => {
    const extent = dateExtent(points)!
    expect(new Date(extent.minMs).getUTCFullYear()).toBe(2020)
    expect(new Date(extent.maxMs).getUTCFullYear()).toBe(2024)
    expect(extent).toMatchObject({ datedCount: 2, undatedCount: 1 })
    expect(dateExtent([])).toBeNull()
  })
  it('filters by window, undated only on request', () => {
    const from = Date.parse('2023-01-01')
    const to = Date.parse('2025-01-01')
    expect(filterByDateWindow(points, from, to, false).map((p) => p.nodeId)).toEqual(['b'])
    expect(filterByDateWindow(points, from, to, true).map((p) => p.nodeId)).toEqual([
      'b',
      'c'
    ])
  })
})
