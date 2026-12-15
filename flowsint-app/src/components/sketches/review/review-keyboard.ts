import type {
  MergeCandidate,
  RelationshipSuggestion,
  ReviewQueue,
  SharedIdentifierItem
} from '@/api/investigation-records-service'
import { contradictionKey } from './review-shared'

/**
 * List-mode keyboard model for the review panel (j/k/a/r) and the
 * batch low-confidence dismiss rule. Pure + unit-tested; the panel
 * owns the actual actions.
 *
 * Focus order matches the rendered section order: merge candidates,
 * shared identifiers, relationship suggestions, contradictions.
 * a/r semantics per kind:
 *  - merge: a = approve merge, r = reject candidate
 *  - relationship: a = accept with proposed label, r = dismiss
 *  - shared: r = dismiss (no accept — shared identifiers never
 *    become direct edges)
 *  - contradiction: focus only (resolution needs the card's choices)
 */

export type ReviewFocusKind = 'merge' | 'shared' | 'relationship' | 'contradiction'

export interface ReviewFocusItem {
  /** Stable focus key, also the DOM id suffix `review-item-<key>`. */
  key: string
  kind: ReviewFocusKind
  /** Merge candidate id / suggestion key / contradiction key. */
  id: string
  canAccept: boolean
  canReject: boolean
}

export const buildReviewFocusItems = (
  candidates: MergeCandidate[],
  queue: ReviewQueue | null
): ReviewFocusItem[] => {
  const items: ReviewFocusItem[] = []
  candidates.forEach((c) => {
    if (c.status !== 'proposed') return
    items.push({
      key: `merge:${c.id}`,
      kind: 'merge',
      id: c.id,
      canAccept: true,
      canReject: true
    })
  })
  ;(queue?.shared_identifiers ?? []).forEach((item: SharedIdentifierItem) => {
    items.push({
      key: `shared:${item.key}`,
      kind: 'shared',
      id: item.key,
      canAccept: false,
      canReject: true
    })
  })
  ;(queue?.relationship_suggestions ?? []).forEach((s: RelationshipSuggestion) => {
    items.push({
      key: `relationship:${s.key}`,
      kind: 'relationship',
      id: s.key,
      canAccept: true,
      canReject: true
    })
  })
  ;(queue?.contradictions ?? []).forEach((c, i) => {
    const key = contradictionKey(c) ?? `contradiction-${i}`
    items.push({
      key: `contradiction:${key}`,
      kind: 'contradiction',
      id: key,
      canAccept: false,
      canReject: false
    })
  })
  return items
}

/** Move focus by delta with wraparound; null current starts at an end. */
export const moveReviewFocus = (
  items: ReviewFocusItem[],
  currentKey: string | null,
  delta: 1 | -1
): string | null => {
  if (items.length === 0) return null
  const index = items.findIndex((item) => item.key === currentKey)
  if (index === -1) return delta === 1 ? items[0].key : items[items.length - 1].key
  const next = (index + delta + items.length) % items.length
  return items[next].key
}

/** Proposed merge candidates below this confidence are batch-dismissable. */
export const LOW_CONFIDENCE_THRESHOLD = 0.7

export const lowConfidenceCandidates = (
  candidates: MergeCandidate[],
  threshold: number = LOW_CONFIDENCE_THRESHOLD
): MergeCandidate[] =>
  candidates.filter(
    (c) => c.status === 'proposed' && c.confidence != null && c.confidence < threshold
  )
