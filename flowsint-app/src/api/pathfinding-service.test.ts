import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('./api', () => ({
  fetchWithAuth: vi.fn(async (url: string) => ({ url }))
}))

import { fetchWithAuth } from './api'
import {
  mapBackendPath,
  nodesByUuid,
  pathfindingService,
  resolveSharedNeighbors
} from './pathfinding-service'
import type { GraphNode } from '@/types'

const node = (id: string, uuid: string, label: string): GraphNode =>
  ({
    id,
    uuid,
    nodeType: 'Individual',
    nodeLabel: label,
    nodeProperties: {},
    nodeSize: 5,
    nodeColor: null,
    nodeIcon: null,
    nodeImage: null,
    nodeFlag: null,
    nodeShape: null,
    nodeMetadata: {},
    x: 0,
    y: 0
  }) as GraphNode

describe('pathfindingService URLs', () => {
  beforeEach(() => vi.mocked(fetchWithAuth).mockClear())
  it('builds the paths query', async () => {
    await pathfindingService.findPaths('sk1', 'u-a', 'u-b', 5, 4)
    expect(vi.mocked(fetchWithAuth).mock.calls[0][0]).toBe(
      '/api/sketches/sk1/pathfinding/paths?from_uuid=u-a&to_uuid=u-b&k=5&max_hops=4'
    )
  })
  it('builds the shared-neighbors query', async () => {
    await pathfindingService.sharedNeighbors('sk1', 'u-a', 'u-b')
    expect(vi.mocked(fetchWithAuth).mock.calls[0][0]).toBe(
      '/api/sketches/sk1/pathfinding/shared-neighbors?a=u-a&b=u-b'
    )
  })
})

describe('mapBackendPath', () => {
  const byUuid = nodesByUuid([node('n1', 'u1', 'Amy'), node('n2', 'u2', 'Bob')])
  it('maps uuids to viewer ids with hop labels', () => {
    const path = mapBackendPath(
      {
        node_uuids: ['u1', 'u2'],
        node_labels: ['Amy', 'Bob'],
        hops: [{ from: 'u1', to: 'u2', label: 'KNOWS' }]
      },
      byUuid
    )
    expect(path.ids).toEqual(['n1', 'n2'])
    expect(path.nodes.map((n) => n.label)).toEqual(['Amy', 'Bob'])
    expect(path.edges).toEqual([
      { id: 'path-hop-0-u1-u2', source: 'n1', target: 'n2', label: 'KNOWS' }
    ])
  })
  it('keeps uuid + backend label for nodes outside the loaded graph', () => {
    const path = mapBackendPath(
      { node_uuids: ['u1', 'u-missing'], node_labels: ['Amy', 'Ghost'], hops: [{ from: 'u1', to: 'u-missing', label: 'X' }] },
      byUuid
    )
    expect(path.ids).toEqual(['n1', 'u-missing'])
    expect(path.nodes[1]).toMatchObject({ label: 'Ghost', node_type: 'unknown' })
  })
})

describe('resolveSharedNeighbors', () => {
  it('resolves viewer id/type, falls back to uuid', () => {
    const byUuid = nodesByUuid([node('n9', 'u9', 'Shared Sam')])
    const resolved = resolveSharedNeighbors(
      [
        { node_id: 'u9', label: null, labels_from_a: ['KNOWS'], labels_from_b: ['LIVES_AT'] },
        { node_id: 'u-x', label: 'Elsewhere', labels_from_a: [], labels_from_b: [] }
      ],
      byUuid
    )
    expect(resolved[0]).toMatchObject({
      graphNodeId: 'n9',
      label: 'Shared Sam',
      nodeType: 'Individual'
    })
    expect(resolved[1]).toMatchObject({ graphNodeId: 'u-x', label: 'Elsewhere' })
  })
})
