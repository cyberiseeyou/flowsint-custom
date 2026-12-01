import { describe, it, expect } from 'vitest'
import { computeAddableItems } from './addable-selection'
import type { GraphEdge, GraphNode } from '@/types'

const makeNode = (id: string, uuid?: string): GraphNode =>
  ({
    id,
    uuid: uuid ?? `uuid-${id}`,
    nodeType: 'Individual',
    nodeLabel: `Node ${id}`,
    nodeProperties: {},
    nodeSize: 5,
    nodeColor: null,
    nodeIcon: null,
    nodeImage: null,
    nodeFlag: null,
    nodeShape: null,
    nodeMetadata: {}
  }) as GraphNode

const makeEdge = (id: string, uuid?: string): GraphEdge =>
  ({
    id,
    uuid: uuid ?? `edge-uuid-${id}`,
    source: 'n1',
    target: 'n2',
    label: 'KNOWS'
  }) as GraphEdge

describe('computeAddableItems', () => {
  it('includes the inspector-selected node when the multi-selection is empty (single click)', () => {
    const node = makeNode('n1')
    const { addableNodes, addableEdges } = computeAddableItems(
      [],
      [],
      node,
      null,
      new Set()
    )
    expect(addableNodes).toEqual([node])
    expect(addableEdges).toEqual([])
  })

  it('includes the inspector-selected edge when the multi-selection is empty', () => {
    const edge = makeEdge('e1')
    const { addableNodes, addableEdges } = computeAddableItems([], [], null, edge, new Set())
    expect(addableNodes).toEqual([])
    expect(addableEdges).toEqual([edge])
  })

  it('unions multi-selection and inspector selection without duplicates', () => {
    const n1 = makeNode('n1')
    const n2 = makeNode('n2')
    const { addableNodes } = computeAddableItems([n1, n2], [], n1, null, new Set())
    expect(addableNodes).toHaveLength(2)
  })

  it('excludes items already in the collection', () => {
    const n1 = makeNode('n1')
    const n2 = makeNode('n2')
    const { addableNodes } = computeAddableItems([n1, n2], [], n1, null, new Set(['node:uuid-n1']))
    expect(addableNodes).toEqual([n2])
  })

  it('excludes items without a durable uuid', () => {
    const noUuid = { ...makeNode('n1'), uuid: undefined } as GraphNode
    const { addableNodes } = computeAddableItems([], [], noUuid, null, new Set())
    expect(addableNodes).toEqual([])
  })

  it('returns empty when nothing is selected', () => {
    const { addableNodes, addableEdges } = computeAddableItems([], [], null, null, new Set())
    expect(addableNodes).toEqual([])
    expect(addableEdges).toEqual([])
  })
})
