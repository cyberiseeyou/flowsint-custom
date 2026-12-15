import { describe, it, expect } from 'vitest'
import {
  buildCollectionTree,
  collectionSubtreeIds,
  isVirtualCollectionNode,
  projectGraphData,
  resolveCollectionMembers,
  virtualNodeId,
  type ProjectGraphDataParams
} from './collection-graph-projection'
import type { GraphEdge, GraphNode } from '@/types'
import type { Collection, CollectionMember } from '@/api/collection-service'

const makeNode = (id: string, uuid: string, overrides?: Partial<GraphNode>): GraphNode => ({
  id,
  uuid,
  nodeType: 'Individual',
  nodeLabel: `Node ${id}`,
  nodeProperties: {},
  nodeSize: 5,
  nodeColor: null,
  nodeIcon: null,
  nodeImage: null,
  nodeFlag: null,
  nodeShape: null,
  nodeMetadata: {},
  x: 10,
  y: 20,
  ...overrides
})

const makeEdge = (id: string, source: string, target: string, label: string, uuid?: string): GraphEdge => ({
  id,
  uuid: uuid ?? `edge-uuid-${id}`,
  source,
  target,
  label
})

const makeCollection = (id: string, name: string, parentId: string | null = null): Collection => ({
  id,
  sketch_id: 'sketch-1',
  parent_collection_id: parentId,
  name,
  description: null,
  color: null,
  icon: null,
  is_automatic: false,
  created_by: null,
  created_at: '2026-11-26T00:00:00Z',
  updated_at: '2026-11-26T00:00:00Z'
})

const makeMember = (
  collectionId: string,
  memberType: 'node' | 'relationship',
  memberId: string
): CollectionMember => ({
  id: `member-${collectionId}-${memberId}`,
  collection_id: collectionId,
  member_type: memberType,
  member_id: memberId,
  added_by: null,
  added_at: '2026-11-26T00:00:00Z'
})

const baseParams = (overrides?: Partial<ProjectGraphDataParams>): ProjectGraphDataParams => ({
  nodes: [
    makeNode('n1', 'uuid-n1'),
    makeNode('n2', 'uuid-n2', { x: 30, y: 40 }),
    makeNode('n3', 'uuid-n3')
  ],
  edges: [makeEdge('e1', 'n1', 'n2', 'KNOWS'), makeEdge('e2', 'n2', 'n3', 'LIVES_AT')],
  collections: [makeCollection('c1', 'Family')],
  membersByCollection: {
    c1: [makeMember('c1', 'node', 'uuid-n1'), makeMember('c1', 'node', 'uuid-n2')]
  },
  collapsedIds: {},
  filterCollectionId: null,
  ...overrides
})

describe('buildCollectionTree', () => {
  it('nests children under parents and sorts by name', () => {
    const tree = buildCollectionTree([
      makeCollection('c2', 'Zebra', 'c1'),
      makeCollection('c1', 'Family'),
      makeCollection('c3', 'Alpha', 'c1')
    ])
    expect(tree).toHaveLength(1)
    expect(tree[0].collection.name).toBe('Family')
    expect(tree[0].children.map((c) => c.collection.name)).toEqual(['Alpha', 'Zebra'])
  })

  it('treats orphans (missing parent) as roots', () => {
    const tree = buildCollectionTree([makeCollection('c1', 'Orphan', 'missing-parent')])
    expect(tree).toHaveLength(1)
    expect(tree[0].collection.name).toBe('Orphan')
  })
})

describe('projectGraphData', () => {
  it('returns the graph unchanged when nothing is collapsed or filtered', () => {
    const { nodes, edges } = projectGraphData(baseParams())
    expect(nodes).toHaveLength(3)
    expect(edges).toHaveLength(2)
    expect(nodes.every((n) => !isVirtualCollectionNode(n))).toBe(true)
  })

  it('replaces collapsed members with one virtual node at the centroid', () => {
    const { nodes, edges } = projectGraphData(baseParams({ collapsedIds: { c1: true } }))
    expect(nodes).toHaveLength(2)
    const virtual = nodes.find((n) => n.id === virtualNodeId('c1'))
    expect(virtual).toBeDefined()
    expect(isVirtualCollectionNode(virtual!)).toBe(true)
    expect(virtual!.nodeLabel).toBe('Family')
    expect(virtual!.nodeShape).toBe('square')
    // Centroid of (10,20) and (30,40)
    expect(virtual!.x).toBe(20)
    expect(virtual!.y).toBe(30)
    expect(virtual!.nodeProperties.memberCount).toBe(2)
    // The internal edge n1 -> n2 disappears; the outside edge is rewired.
    expect(edges).toHaveLength(1)
    expect(edges[0].source).toBe(virtualNodeId('c1'))
    expect(edges[0].target).toBe('n3')
    expect(edges[0].label).toBe('LIVES_AT')
  })

  it('hides edges that are members of a collapsed collection', () => {
    const params = baseParams({
      collapsedIds: { c1: true },
      membersByCollection: {
        c1: [makeMember('c1', 'relationship', 'edge-uuid-e2')]
      }
    })
    const { nodes, edges } = projectGraphData(params)
    expect(nodes).toHaveLength(3)
    expect(edges.map((e) => e.id)).toEqual(['e1'])
  })

  it('dedupes rewired edges with the same endpoints and label', () => {
    const params = baseParams({
      nodes: [
        makeNode('n1', 'uuid-n1'),
        makeNode('n2', 'uuid-n2'),
        makeNode('n3', 'uuid-n3'),
        makeNode('n4', 'uuid-n4')
      ],
      edges: [
        makeEdge('e1', 'n1', 'n3', 'KNOWS'),
        makeEdge('e2', 'n2', 'n3', 'KNOWS'),
        makeEdge('e3', 'n2', 'n4', 'OTHER')
      ],
      collapsedIds: { c1: true }
    })
    const { edges } = projectGraphData(params)
    const knows = edges.filter((e) => e.label === 'KNOWS')
    expect(knows).toHaveLength(1)
    expect(knows[0].mergedEdgeIds).toEqual(['e2'])
    expect(edges.map((e) => e.id)).toContain('e3')
  })

  it('keeps edges with different labels apart when rewiring', () => {
    const params = baseParams({
      nodes: [makeNode('n1', 'uuid-n1'), makeNode('n2', 'uuid-n2'), makeNode('n3', 'uuid-n3')],
      edges: [
        makeEdge('e1', 'n1', 'n3', 'KNOWS'),
        makeEdge('e2', 'n2', 'n3', 'LIVES_AT')
      ],
      collapsedIds: { c1: true }
    })
    const { edges } = projectGraphData(params)
    expect(edges).toHaveLength(2)
  })

  it('filters the graph to one collection, including edge endpoints', () => {
    const params = baseParams({
      membersByCollection: {
        c1: [makeMember('c1', 'node', 'uuid-n1'), makeMember('c1', 'relationship', 'edge-uuid-e1')]
      },
      filterCollectionId: 'c1'
    })
    const { nodes, edges } = projectGraphData(params)
    // n1 (member) + n2 (endpoint of member edge e1); n3 is outside the collection.
    expect(nodes.map((n) => n.id).sort()).toEqual(['n1', 'n2'])
    expect(edges.map((e) => e.id)).toEqual(['e1'])
  })

  it('filtering to a node-only collection hides all edges', () => {
    const params = baseParams({
      membersByCollection: {
        c1: [makeMember('c1', 'node', 'uuid-n1')]
      },
      filterCollectionId: 'c1'
    })
    const { nodes, edges } = projectGraphData(params)
    expect(nodes.map((n) => n.id)).toEqual(['n1'])
    expect(edges).toHaveLength(0)
  })

  it('does not collapse the filtered collection itself', () => {
    const { nodes } = projectGraphData(
      baseParams({ collapsedIds: { c1: true }, filterCollectionId: 'c1' })
    )
    expect(nodes.map((n) => n.id).sort()).toEqual(['n1', 'n2'])
    expect(nodes.every((n) => !isVirtualCollectionNode(n))).toBe(true)
  })

  it('does not mutate its inputs', () => {
    const params = baseParams({ collapsedIds: { c1: true } })
    const nodesBefore = params.nodes.map((n) => n.id)
    projectGraphData(params)
    expect(params.nodes.map((n) => n.id)).toEqual(nodesBefore)
    expect(params.edges[0].source).toBe('n1')
  })
})

describe('resolveCollectionMembers', () => {
  it('resolves every node member to label + type, sorted by label', () => {
    const nodes = [
      makeNode('n2', 'uuid-n2', { nodeLabel: 'Zoe Zed', nodeType: 'Individual' }),
      makeNode('n1', 'uuid-n1', { nodeLabel: 'Amy Apple', nodeType: 'Individual' }),
      makeNode('n3', 'uuid-n3', { nodeLabel: 'Locust St', nodeType: 'Location' })
    ]
    const membersByCollection = {
      c1: [
        makeMember('c1', 'node', 'uuid-n2'),
        makeMember('c1', 'node', 'uuid-n1'),
        makeMember('c1', 'node', 'uuid-n3')
      ]
    }
    const resolved = resolveCollectionMembers('c1', membersByCollection, nodes)
    expect(resolved.members.map((m) => m.label)).toEqual(['Amy Apple', 'Locust St', 'Zoe Zed'])
    expect(resolved.members.find((m) => m.label === 'Locust St')?.type).toBe('Location')
    expect(resolved.memberTypes).toEqual({ Individual: 2, Location: 1 })
    expect(resolved.relationshipCount).toBe(0)
  })

  it('counts relationship members instead of listing them', () => {
    const resolved = resolveCollectionMembers(
      'c1',
      {
        c1: [
          makeMember('c1', 'node', 'uuid-n1'),
          makeMember('c1', 'relationship', 'edge-uuid-e1'),
          makeMember('c1', 'relationship', 'edge-uuid-e2')
        ]
      },
      [makeNode('n1', 'uuid-n1')]
    )
    expect(resolved.members).toHaveLength(1)
    expect(resolved.relationshipCount).toBe(2)
  })

  it('falls back to a short uuid for members whose node left the graph', () => {
    const resolved = resolveCollectionMembers(
      'c1',
      { c1: [makeMember('c1', 'node', 'uuid-missing-node-abcdef')] },
      [makeNode('n1', 'uuid-n1')]
    )
    expect(resolved.members).toHaveLength(1)
    expect(resolved.members[0].label).toBe('uuid-mis')
    expect(resolved.members[0].type).toBe('unknown')
  })

  it('returns empty lists for an unknown collection', () => {
    const resolved = resolveCollectionMembers('nope', {}, [makeNode('n1', 'uuid-n1')])
    expect(resolved).toEqual({ members: [], memberTypes: {}, relationshipCount: 0 })
  })
})

describe('multi-collection collapse (bridge members)', () => {
  const twoCollections = (overrides?: Partial<ProjectGraphDataParams>) =>
    baseParams({
      nodes: [
        makeNode('n1', 'uuid-n1'),
        makeNode('n2', 'uuid-n2', { x: 30, y: 40 }),
        makeNode('n3', 'uuid-n3'),
        makeNode('n4', 'uuid-n4')
      ],
      edges: [
        makeEdge('e1', 'n1', 'n4', 'KNOWS'),
        makeEdge('e2', 'n2', 'n4', 'KNOWS'),
        makeEdge('e3', 'n3', 'n4', 'KNOWS')
      ],
      collections: [makeCollection('c1', 'Family'), makeCollection('c2', 'Work')],
      membersByCollection: {
        // n2 is shared between both collapsed collections.
        c1: [makeMember('c1', 'node', 'uuid-n1'), makeMember('c1', 'node', 'uuid-n2')],
        c2: [makeMember('c2', 'node', 'uuid-n2'), makeMember('c2', 'node', 'uuid-n3')]
      },
      collapsedIds: { c1: true, c2: true },
      ...overrides
    })

  it('shared member stays visible as a bridge, not swallowed by the first', () => {
    const { nodes, edges } = projectGraphData(twoCollections())
    const bridge = nodes.find((n) => n.id === 'n2')
    expect(bridge).toBeDefined()
    expect(bridge!.nodeProperties.__collectionBridge).toEqual({
      collectionIds: ['c1', 'c2'],
      collectionNames: ['Family', 'Work']
    })
    // Folded members are gone; both virtuals + outside node remain.
    expect(nodes.map((n) => n.id).sort()).toEqual(
      ['collection:c1', 'collection:c2', 'n2', 'n4'].sort()
    )
    // Bridge counted in both virtuals.
    const v1 = nodes.find((n) => n.id === 'collection:c1')!
    const v2 = nodes.find((n) => n.id === 'collection:c2')!
    expect(v1.nodeProperties.memberCount).toBe(2)
    expect(v2.nodeProperties.memberCount).toBe(2)
    expect(v1.nodeProperties.bridgeMemberUuids).toEqual(['uuid-n2'])
    // Synthetic membership edges to both virtuals; real edge kept.
    const bridgeEdges = edges.filter((e) => e.bridge)
    expect(bridgeEdges.map((e) => e.target).sort()).toEqual([
      'collection:c1',
      'collection:c2'
    ])
    expect(edges.some((e) => e.id === 'e2' && e.source === 'n2')).toBe(true)
  })

  it('does not mutate the shared node input', () => {
    const params = twoCollections()
    projectGraphData(params)
    expect(params.nodes[1].nodeProperties.__collectionBridge).toBeUndefined()
  })
})

describe('recursive descendant filtering and collapse', () => {
  const nested = (overrides?: Partial<ProjectGraphDataParams>) =>
    baseParams({
      nodes: [
        makeNode('n1', 'uuid-n1'),
        makeNode('n2', 'uuid-n2'),
        makeNode('n3', 'uuid-n3'),
        makeNode('n4', 'uuid-n4')
      ],
      edges: [makeEdge('e1', 'n2', 'n4', 'KNOWS')],
      collections: [
        makeCollection('parent', 'Parent'),
        makeCollection('child', 'Child', 'parent'),
        makeCollection('grandchild', 'Grandchild', 'child')
      ],
      membersByCollection: {
        parent: [makeMember('parent', 'node', 'uuid-n1')],
        child: [makeMember('child', 'node', 'uuid-n2')],
        grandchild: [
          makeMember('grandchild', 'node', 'uuid-n3'),
          makeMember('grandchild', 'relationship', 'edge-uuid-e1')
        ]
      },
      ...overrides
    })

  it('collectionSubtreeIds walks descendants cycle-safely', () => {
    const cols = [
      makeCollection('a', 'A', 'b'),
      makeCollection('b', 'B', 'a'),
      makeCollection('c', 'C', 'a')
    ]
    expect([...collectionSubtreeIds(cols, 'a')].sort()).toEqual(['a', 'b', 'c'])
  })

  it('filtering a parent includes descendant members and member-edge endpoints', () => {
    const { nodes } = projectGraphData(nested({ filterCollectionId: 'parent' }))
    // n1+n2+n3 recursive members, n4 endpoint of grandchild member edge.
    expect(nodes.map((n) => n.id).sort()).toEqual(['n1', 'n2', 'n3', 'n4'])
  })

  it('collapsing a parent folds the whole subtree into one virtual', () => {
    const { nodes } = projectGraphData(nested({ collapsedIds: { parent: true } }))
    const virtual = nodes.find((n) => n.id === 'collection:parent')!
    expect(virtual.nodeProperties.memberCount).toBe(3)
    expect(nodes.map((n) => n.id).sort()).toEqual(['collection:parent', 'n4'])
  })

  it('collapsed descendant of a collapsed ancestor is subsumed, no bridges', () => {
    const { nodes, edges } = projectGraphData(
      nested({ collapsedIds: { parent: true, child: true } })
    )
    expect(nodes.some((n) => n.id === 'collection:child')).toBe(false)
    expect(nodes.every((n) => !n.nodeProperties.__collectionBridge)).toBe(true)
    expect(edges.some((e) => e.bridge)).toBe(false)
  })
})
