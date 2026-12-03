import { describe, it, expect } from 'vitest'
import {
  clusterMemberIds,
  clusterNodeId,
  clusterNodeType,
  descendantsOf,
  isClusterNode,
  projectClusters,
  subtreeCollapsedCount
} from './cluster-projection'
import { computeFocusSets } from './focus'
import type { GraphEdge, GraphNode } from '@/types'

const makeNode = (id: string, nodeType: string, overrides?: Partial<GraphNode>): GraphNode => ({
  id,
  uuid: `uuid-${id}`,
  nodeType,
  nodeLabel: `Node ${id}`,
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
})

const makeEdge = (id: string, source: string, target: string, label = 'HAS'): GraphEdge => ({
  id,
  uuid: `edge-uuid-${id}`,
  source,
  target,
  label
})

describe('descendantsOf', () => {
  it('walks transitive children and is cycle-safe', () => {
    const children = { a: ['b'], b: ['c', 'a'], c: ['d'] }
    expect([...descendantsOf('a', children)].sort()).toEqual(['b', 'c', 'd'])
  })

  it('returns empty for a leaf', () => {
    expect(descendantsOf('z', { a: ['b'] }).size).toBe(0)
  })
})

describe('projectClusters — type clusters', () => {
  const nodes = [
    makeNode('p1', 'individual', { x: 0, y: 0 }),
    makeNode('ph1', 'phone', { x: 10, y: 0 }),
    makeNode('ph2', 'phone', { x: 30, y: 0 }),
    makeNode('ph3', 'phone', { x: 20, y: 10 }),
    makeNode('em1', 'email', { x: 50, y: 50 })
  ]
  const edges = [
    makeEdge('e1', 'p1', 'ph1'),
    makeEdge('e2', 'p1', 'ph2'),
    makeEdge('e3', 'ph1', 'ph2'),
    makeEdge('e4', 'p1', 'em1')
  ]

  it('folds a collapsed type into one supernode at the centroid', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: ['phone'],
      collapsedSubtrees: [],
      lineageChildren: {}
    })
    expect(result.nodes).toHaveLength(3)
    const cluster = result.nodes.find((n) => isClusterNode(n))!
    expect(cluster.id).toBe(clusterNodeId('phone'))
    expect(clusterNodeType(cluster)).toBe('phone')
    expect(cluster.x).toBe(20)
    expect(cluster.y).toBeCloseTo(10 / 3)
    expect(clusterMemberIds(cluster).sort()).toEqual(['ph1', 'ph2', 'ph3'])
    expect(result.hiddenNodeIds).toEqual(new Set(['ph1', 'ph2', 'ph3']))
    expect(result.representativeOf['ph1']).toBe(clusterNodeId('phone'))
  })

  it('rewires and dedupes edges; internal edges drop', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: ['phone'],
      collapsedSubtrees: [],
      lineageChildren: {}
    })
    // e1+e2 fold into one p1->cluster edge; e3 internal drops; e4 untouched.
    expect(result.edges).toHaveLength(2)
    const folded = result.edges.find((e) => e.target === clusterNodeId('phone'))!
    expect(folded.source).toBe('p1')
    expect((folded as GraphEdge & { mergedEdgeIds?: string[] }).mergedEdgeIds).toEqual(['e2'])
  })

  it('skips types with fewer than two visible members', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: ['email'],
      collapsedSubtrees: [],
      lineageChildren: {}
    })
    expect(result.nodes).toHaveLength(nodes.length)
    expect(result.hiddenNodeIds.size).toBe(0)
  })

  it('is a no-op with no clusters requested', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: [],
      collapsedSubtrees: [],
      lineageChildren: {}
    })
    expect(result.nodes).toBe(nodes)
    expect(result.edges).toBe(edges)
  })
})

describe('projectClusters — subtree collapse', () => {
  const nodes = [
    makeNode('root', 'individual'),
    makeNode('c1', 'phone'),
    makeNode('c2', 'email'),
    makeNode('g1', 'document'),
    makeNode('other', 'individual')
  ]
  const edges = [
    makeEdge('e1', 'root', 'c1'),
    makeEdge('e2', 'c1', 'g1'),
    makeEdge('e3', 'other', 'g1', 'MENTIONS')
  ]
  const lineageChildren = { root: ['c1', 'c2'], c1: ['g1'] }

  it('hides descendants, rewires their edges to the root, annotates the count', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: [],
      collapsedSubtrees: ['root'],
      lineageChildren
    })
    expect(result.nodes.map((n) => n.id).sort()).toEqual(['other', 'root'])
    const root = result.nodes.find((n) => n.id === 'root')!
    expect(subtreeCollapsedCount(root)).toBe(3)
    expect(result.subtreeCounts).toEqual({ root: 3 })
    // e1/e2 internal; e3 rewires other->g1 to other->root.
    expect(result.edges).toHaveLength(1)
    expect(result.edges[0].source).toBe('other')
    expect(result.edges[0].target).toBe('root')
    expect(result.representativeOf['g1']).toBe('root')
  })

  it('outermost root wins when roots nest', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: [],
      collapsedSubtrees: ['c1', 'root'],
      lineageChildren
    })
    expect(result.subtreeCounts).toEqual({ root: 3 })
    expect(result.representativeOf['g1']).toBe('root')
  })

  it('descendants of a root folded into a type cluster report to the supernode', () => {
    const result = projectClusters({
      nodes,
      edges,
      collapsedTypes: ['individual'],
      collapsedSubtrees: ['root'],
      lineageChildren
    })
    const cluster = result.nodes.find((n) => isClusterNode(n))!
    expect(cluster.id).toBe(clusterNodeId('individual'))
    expect(result.representativeOf['g1']).toBe(clusterNodeId('individual'))
    expect(result.nodes).toHaveLength(1)
  })
})

describe('computeFocusSets', () => {
  const nodes = ['a', 'b', 'c', 'd', 'e'].map((id) => ({ id }))
  const edges = [
    { source: 'a', target: 'b' },
    { source: 'b', target: 'c' },
    { source: 'c', target: 'd' },
    { source: 'd', target: 'e' }
  ]

  it('computes the N-hop ego network', () => {
    const sets = computeFocusSets(nodes, edges, 'c', 1, [])
    expect([...sets.egoNodes].sort()).toEqual(['b', 'c', 'd'])
    expect(sets.egoLinks.has('b-c')).toBe(true)
    expect(sets.egoLinks.has('c-b')).toBe(true)
    expect(sets.egoLinks.has('d-e')).toBe(false)
  })

  it('highlights the shortest path to the primary subject', () => {
    const sets = computeFocusSets(nodes, edges, 'e', 1, ['a'])
    expect([...sets.pathNodes].sort()).toEqual(['a', 'b', 'c', 'd', 'e'])
    expect(sets.pathLinks.has('a-b')).toBe(true)
    expect(sets.pathLinks.has('d-e')).toBe(true)
    // Path nodes beyond ego depth are still in pathNodes (rendered full-strength).
    expect(sets.egoNodes.has('a')).toBe(false)
  })

  it('resolves a clustered focus node to its representative', () => {
    const sets = computeFocusSets(nodes, edges, 'hidden', 1, [], { hidden: 'b' })
    expect(sets.rootId).toBe('b')
    expect([...sets.egoNodes].sort()).toEqual(['a', 'b', 'c'])
  })

  it('returns empty sets for an unknown focus node', () => {
    const sets = computeFocusSets(nodes, edges, 'nope', 2, ['a'])
    expect(sets.rootId).toBeNull()
    expect(sets.egoNodes.size).toBe(0)
  })
})
