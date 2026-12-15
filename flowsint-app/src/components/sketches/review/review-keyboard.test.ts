import { describe, it, expect } from 'vitest'
import {
  buildReviewFocusItems,
  lowConfidenceCandidates,
  moveReviewFocus
} from './review-keyboard'
import type { MergeCandidate, ReviewQueue } from '@/api/investigation-records-service'

const candidate = (id: string, confidence: number | null, status = 'proposed') =>
  ({
    id,
    confidence,
    status
  }) as unknown as MergeCandidate

const queue = {
  shared_identifiers: [{ key: 's1' }],
  relationship_suggestions: [{ key: 'r1', proposed_label: 'RELATED_TO' }],
  contradictions: [{ kind: 'conflicting_values', node_uuid: 'n1', property: 'age' }]
} as unknown as ReviewQueue

describe('buildReviewFocusItems', () => {
  it('orders merges, shared, relationships, contradictions with a/r rules', () => {
    const items = buildReviewFocusItems(
      [candidate('m1', 0.9), candidate('m2', 0.5, 'failed')],
      queue
    )
    expect(items.map((i) => i.key)).toEqual([
      'merge:m1',
      'shared:s1',
      'relationship:r1',
      'contradiction:conflicting_values:n1:age'
    ])
    expect(items[0]).toMatchObject({ canAccept: true, canReject: true })
    expect(items[1]).toMatchObject({ canAccept: false, canReject: true })
    expect(items[3]).toMatchObject({ canAccept: false, canReject: false })
  })
  it('handles a null queue', () => {
    expect(buildReviewFocusItems([], null)).toEqual([])
  })
})

describe('moveReviewFocus', () => {
  const items = buildReviewFocusItems([candidate('m1', 0.9)], queue)
  it('starts at either end from no focus', () => {
    expect(moveReviewFocus(items, null, 1)).toBe('merge:m1')
    expect(moveReviewFocus(items, null, -1)).toBe('contradiction:conflicting_values:n1:age')
  })
  it('wraps around both ends', () => {
    expect(moveReviewFocus(items, 'contradiction:conflicting_values:n1:age', 1)).toBe(
      'merge:m1'
    )
    expect(moveReviewFocus(items, 'merge:m1', -1)).toBe(
      'contradiction:conflicting_values:n1:age'
    )
    expect(moveReviewFocus(items, 'merge:m1', 1)).toBe('shared:s1')
  })
  it('empty list stays unfocused', () => {
    expect(moveReviewFocus([], null, 1)).toBeNull()
  })
})

describe('lowConfidenceCandidates', () => {
  it('selects proposed candidates strictly below the threshold', () => {
    const list = [
      candidate('a', 0.69),
      candidate('b', 0.7),
      candidate('c', 0.95),
      candidate('d', null),
      candidate('e', 0.4, 'failed')
    ]
    expect(lowConfidenceCandidates(list).map((c) => c.id)).toEqual(['a'])
    expect(lowConfidenceCandidates(list, 0.96).map((c) => c.id)).toEqual(['a', 'b', 'c'])
  })
})
