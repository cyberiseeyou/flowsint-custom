import { describe, expect, it } from 'vitest'
import type {
  Contradiction,
  EnrichmentJob,
  MergeCandidate,
  ReviewQueue
} from '@/api/investigation-records-service'
import {
  buildTriageQueues,
  bulkEligible,
  contradictionAcceptPlan,
  formatAge,
  isStale,
  keyActionFor,
  promotableHolder,
  recommendedHolderUuid,
  sortItems,
  type TriageItem
} from './triage-queue'

const NOW = Date.parse('2026-12-02T12:00:00Z')

const candidate = (over: Partial<MergeCandidate> = {}): MergeCandidate => ({
  id: 'cand-1',
  sketch_id: 'sketch-1',
  node_a_uuid: 'uuid-a',
  node_b_uuid: 'uuid-b',
  node_a_label: 'Denise Conder',
  node_b_label: 'Denise Dunkley',
  confidence: 0.9,
  matching_identifiers: [{ field: 'phone', shared: ['8125550100'] }],
  conflicting_identifiers: [],
  reasons: ['name variant'],
  decision_source: null,
  status: 'proposed',
  decided_by: null,
  decided_at: null,
  merge_operation_id: null,
  execution_result: null,
  created_at: '2026-11-25T00:00:00Z',
  updated_at: '2026-11-25T00:00:00Z',
  ...over
})

const contradiction = (over: Partial<Contradiction> = {}): Contradiction => ({
  kind: 'conflicting_values',
  node_uuid: 'uuid-a',
  property: 'full_name',
  values: [
    { value: 'Denise Conder', sources: ['tps'] },
    { value: 'Denise Dunkley', sources: ['idcrawl'] }
  ],
  first_seen_at: '2026-11-18T00:00:00Z',
  ...over
})

const job = (over: Partial<EnrichmentJob> = {}): EnrichmentJob => ({
  id: 'job-1',
  sketch_id: 'sketch-1',
  celery_task_id: null,
  enricher_name: 'individual_to_tps',
  target_node_uuids: ['uuid-a'],
  target_labels: ['Denise Conder'],
  status: 'failed',
  records_returned: null,
  nodes_before: null,
  nodes_after: null,
  edges_before: null,
  edges_after: null,
  error: 'boom',
  created_by: null,
  started_at: null,
  completed_at: null,
  created_at: '2026-11-22T00:00:00Z',
  ...over
})

const queue = (over: Partial<ReviewQueue> = {}): ReviewQueue => ({
  merge_candidates: [],
  collection_suggestions: [],
  relationship_suggestions: [],
  shared_identifiers: [],
  contradictions: [],
  flagged_nodes: [],
  failed_jobs: [],
  next_steps: [],
  ...over
})

describe('buildTriageQueues', () => {
  it('includes only undecided items', () => {
    const queues = buildTriageQueues(
      queue({
        contradictions: [
          contradiction(),
          contradiction({
            property: 'birth_date',
            resolution: { action: 'accept_value', resolved_at: '2026-12-01' },
            resolved: true
          })
        ]
      }),
      [candidate(), candidate({ id: 'cand-2', status: 'executed' })],
      [job(), job({ id: 'job-2', status: 'succeeded' })]
    )
    expect(queues.merge).toHaveLength(1)
    expect(queues.contradiction).toHaveLength(1)
    expect(queues.failed_job).toHaveLength(1)
    expect(queues.all).toHaveLength(3)
  })

  it('ages merges from first_seen_at, falling back to created_at', () => {
    const queues = buildTriageQueues(null, [candidate()], [])
    expect(queues.merge[0].firstSeenAt).toBe('2026-11-25T00:00:00Z')
    const withFirst = buildTriageQueues(
      null,
      [candidate({ first_seen_at: '2026-11-20T00:00:00Z' })],
      []
    )
    expect(withFirst.merge[0].firstSeenAt).toBe('2026-11-20T00:00:00Z')
  })

  it('keeps contradictions whose resolution went stale (resolved=false)', () => {
    const queues = buildTriageQueues(
      queue({
        contradictions: [
          contradiction({
            resolution: { action: 'accept_value', resolved_at: '2026-12-01' },
            resolved: false
          })
        ]
      }),
      [],
      []
    )
    expect(queues.contradiction).toHaveLength(1)
  })
})

describe('age formatting', () => {
  it('formats compact ages', () => {
    expect(formatAge('2026-12-02T11:59:30Z', NOW)).toBe('just now')
    expect(formatAge('2026-12-02T11:30:00Z', NOW)).toBe('30m old')
    expect(formatAge('2026-12-02T09:00:00Z', NOW)).toBe('3h old')
    expect(formatAge('2026-11-30T12:00:00Z', NOW)).toBe('2d old')
    expect(formatAge('2026-11-10T12:00:00Z', NOW)).toBe('3w old')
    expect(formatAge(null, NOW)).toBeNull()
    expect(formatAge('garbage', NOW)).toBeNull()
  })

  it('flags items older than 7 days as stale', () => {
    expect(isStale('2026-11-24T12:00:00Z', NOW)).toBe(true)
    expect(isStale('2026-11-26T12:00:00Z', NOW)).toBe(false)
    expect(isStale(null, NOW)).toBe(false)
  })

  it('sorts oldest first with unknown ages last', () => {
    const items: TriageItem[] = [
      { key: 'b', kind: 'merge', title: 'b', firstSeenAt: '2026-12-01T00:00:00Z', nodeUuids: [] },
      { key: 'a', kind: 'merge', title: 'a', firstSeenAt: null, nodeUuids: [] },
      { key: 'c', kind: 'merge', title: 'c', firstSeenAt: '2026-11-20T00:00:00Z', nodeUuids: [] }
    ]
    expect(sortItems(items, 'oldest').map((i) => i.key)).toEqual(['c', 'b', 'a'])
    expect(sortItems(items, 'queue').map((i) => i.key)).toEqual(['b', 'a', 'c'])
  })
})

describe('keyActionFor', () => {
  const item = (kind: TriageItem['kind'], extra: Partial<TriageItem> = {}): TriageItem => ({
    key: `${kind}:x`,
    kind,
    title: 'x',
    firstSeenAt: null,
    nodeUuids: [],
    ...extra
  })

  it('maps merge keys', () => {
    expect(keyActionFor(item('merge'), 'a')).toBe('accept')
    expect(keyActionFor(item('merge'), 'm')).toBe('accept')
    expect(keyActionFor(item('merge'), 'r')).toBe('reject')
    expect(keyActionFor(item('merge'), 'e')).toBe('exclude')
    expect(keyActionFor(item('merge'), 'p')).toBe('none')
  })

  it('maps contradiction keys by kind', () => {
    const values = item('contradiction', { contradiction: contradiction() })
    expect(keyActionFor(values, 'a')).toBe('accept')
    expect(keyActionFor(values, 'm')).toBe('none')
    expect(keyActionFor(values, 'r')).toBe('skip')
    const identity = item('contradiction', {
      contradiction: contradiction({ kind: 'identity_conflict' })
    })
    expect(keyActionFor(identity, 'm')).toBe('merge')
  })

  it('maps suggestion and step keys', () => {
    expect(keyActionFor(item('relationship'), 'a')).toBe('accept')
    expect(keyActionFor(item('relationship'), 'r')).toBe('reject')
    expect(keyActionFor(item('shared_identifier'), 'p')).toBe('promote')
    expect(keyActionFor(item('shared_identifier'), 'a')).toBe('none')
    const promoteStep = item('next_step', {
      nextStep: {
        kind: 'promote',
        detail: 'd',
        action: { type: 'promote', node_uuid: 'u', roles: ['family_member'] }
      }
    })
    expect(keyActionFor(promoteStep, 'p')).toBe('promote')
    expect(keyActionFor(promoteStep, 'r')).toBe('skip')
    expect(keyActionFor(item('flagged'), 'e')).toBe('exclude')
    expect(keyActionFor(item('failed_job'), 'a')).toBe('accept')
  })
})

describe('contradictionAcceptPlan', () => {
  const review = (over: Record<string, unknown> = {}) => ({
    key: 'k',
    verdict: 'accept_value' as const,
    recommended_value: 'Denise Dunkley',
    confidence: 0.9,
    reasoning: 'r',
    recommended_action: 'accept_value' as const,
    suggested_enricher: null,
    model: 'm',
    reviewed_at: '2026-12-01',
    ...over
  })

  it('runs AI review when no verdict exists', () => {
    expect(contradictionAcceptPlan(contradiction()).type).toBe('ai_review')
  })

  it('applies conclusive recommendations', () => {
    expect(
      contradictionAcceptPlan(contradiction({ ai_review: review() }))
    ).toEqual({ type: 'resolve', action: 'accept_value', value: 'Denise Dunkley' })
    expect(
      contradictionAcceptPlan(
        contradiction({
          ai_review: review({
            verdict: 'different_people',
            recommended_action: 'mark_distinct',
            recommended_value: null
          })
        })
      )
    ).toEqual({ type: 'resolve', action: 'mark_distinct' })
  })

  it('never resolves an investigator-decision verdict blindly', () => {
    expect(
      contradictionAcceptPlan(
        contradiction({
          ai_review: review({
            verdict: 'ambiguous',
            recommended_action: 'investigator_decision',
            recommended_value: null
          })
        })
      ).type
    ).toBe('investigator_decision')
  })
})

describe('bulkEligible', () => {
  const item = (kind: TriageItem['kind'], extra: Partial<TriageItem> = {}): TriageItem => ({
    key: `${kind}:x`,
    kind,
    title: 'x',
    firstSeenAt: null,
    nodeUuids: [],
    ...extra
  })

  it('bulks only server-decidable accepts', () => {
    const conclusive = item('contradiction', {
      contradiction: contradiction({
        ai_review: {
          key: 'k',
          verdict: 'different_people',
          recommended_value: null,
          confidence: 0.95,
          reasoning: 'r',
          recommended_action: 'mark_distinct',
          suggested_enricher: null,
          model: 'm',
          reviewed_at: '2026-12-01'
        }
      })
    })
    const unreviewed = item('contradiction', { contradiction: contradiction() })
    const items = [item('merge'), conclusive, unreviewed, item('flagged'), item('shared_identifier')]
    expect(bulkEligible(items, 'accept').map((i) => i.kind)).toEqual([
      'merge',
      'contradiction'
    ])
    expect(bulkEligible(items, 'reject').map((i) => i.kind)).toEqual([
      'merge',
      'shared_identifier'
    ])
    expect(bulkEligible(items, 'exclude')).toEqual([])
  })

  it('promotes only shared identifiers with a promotable holder', () => {
    const shared = {
      key: 's',
      kind: 'shared_identifier' as const,
      identifier: { type: 'Phone', label: '8125550100', uuid: 'p', node_id: 'n' },
      holders: [
        {
          uuid: 'u1',
          node_id: 'n1',
          label: 'Primary',
          role: 'primary_subject',
          holder_kind: null,
          last_reported: null,
          temporal_relevance: 'reference' as const,
          temporal_basis: ''
        },
        {
          uuid: 'u2',
          node_id: 'n2',
          label: 'Associate',
          role: 'associate',
          holder_kind: null,
          last_reported: null,
          temporal_relevance: 'temporal_overlap' as const,
          temporal_basis: ''
        }
      ],
      verdict: 'temporal_overlap' as const,
      evidence: 'e',
      possible_connection_edge_ids: []
    }
    expect(promotableHolder(shared)?.uuid).toBe('u2')
    const items = [item('shared_identifier', { sharedIdentifier: shared })]
    expect(bulkEligible(items, 'promote')).toHaveLength(1)
  })

  it('prefers the family-evidence holder for promotion', () => {
    const holder = (uuid: string, label: string, role: string) => ({
      uuid,
      node_id: `n-${uuid}`,
      label,
      role,
      holder_kind: null,
      last_reported: null,
      temporal_relevance: 'temporal_overlap' as const,
      temporal_basis: ''
    })
    const shared = {
      key: 's2',
      kind: 'shared_identifier' as const,
      identifier: { type: 'Phone', label: '8125550100', uuid: 'p', node_id: 'n' },
      holders: [
        holder('u1', 'Primary', 'primary_subject'),
        holder('u2', 'Namesake', 'associate'),
        holder('u3', 'Mother', 'associate')
      ],
      verdict: 'temporal_overlap' as const,
      evidence: 'e',
      possible_connection_edge_ids: []
    }
    const suggestion = {
      key: 'r1',
      kind: 'relationship' as const,
      node_a_uuid: 'u1',
      node_b_uuid: 'u3',
      node_a_label: 'Primary',
      node_b_label: 'Mother',
      shared_locations: [],
      shared_identifiers: [],
      evidence: 'same surname; 24-year gap',
      proposed_label: 'PARENT_OF'
    }
    expect(recommendedHolderUuid(shared, [suggestion])).toBe('u3')
    expect(promotableHolder(shared, 'u3')?.uuid).toBe('u3')
    expect(promotableHolder(shared)?.uuid).toBe('u2')
    expect(recommendedHolderUuid(shared, [])).toBeNull()
  })
})
