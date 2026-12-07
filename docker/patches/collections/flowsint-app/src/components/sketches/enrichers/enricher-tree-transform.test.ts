import { describe, expect, it } from 'vitest'
import type {
  EnricherGroup,
  EnricherRun,
  TreeNodeSummary
} from '@/api/lineage-service'
import {
  filterEnricherTree,
  groupRunsByPair,
  hasActiveJobs,
  pairStatusCounts,
  runKey
} from './enricher-tree-transform'

const node = (over: Partial<TreeNodeSummary> = {}): TreeNodeSummary => ({
  uuid: 'uuid-node',
  element_id: 'el-node',
  label: 'Node',
  type: 'individual',
  is_record_document: false,
  ...over
})

const PRIMARY = node({ uuid: 'uuid-primary', label: 'Jane Doe' })
const PHONE = node({
  uuid: 'uuid-phone',
  element_id: 'el-phone',
  label: '812-555-0100',
  type: 'phone'
})
const RECORD = node({
  uuid: 'uuid-record',
  label: 'TPS search record: Jane Doe',
  type: 'document',
  is_record_document: true
})
const LOCATION = node({
  uuid: 'uuid-location',
  label: 'Terre Haute, IN',
  type: 'location'
})

const run = (over: Partial<EnricherRun> = {}): EnricherRun => ({
  job_id: 'job-1',
  target: PRIMARY,
  canonical_target_uuid: 'uuid-primary',
  status: 'succeeded',
  state: 'executed',
  last_status: 'succeeded',
  retryable: false,
  run_count: 1,
  is_latest: true,
  evidence_id: 'ev-1',
  records_returned: 2,
  outcome_reason: null,
  error: null,
  sources_checked: ['truepeoplesearch'],
  sources_unchecked: [],
  suggested_prerequisites: [],
  started_at: '2026-12-02T10:04:00Z',
  finished_at: '2026-12-02T10:06:00Z',
  created_nodes: [PHONE, RECORD],
  created_count: 1,
  created_total: 2,
  record_documents: 1,
  updated_nodes: [PRIMARY],
  updated_count: 1,
  created_edges: 2,
  created_edge_ids: ['e1', 'e2'],
  basis: 'recorded',
  ...over
})

const group = (over: Partial<EnricherGroup> = {}): EnricherGroup => ({
  enricher: 'individual_to_tps',
  runs_count: 1,
  jobs_count: 1,
  total_created: 1,
  total_updated: 1,
  total_record_documents: 1,
  settled_pairs: 1,
  retryable_pairs: 0,
  runs: [run()],
  ...over
})

describe('filterEnricherTree', () => {
  it('returns the tree untouched for an empty filter', () => {
    const groups = [group()]
    const result = filterEnricherTree(groups, '  ')
    expect(result.groups).toBe(groups)
    expect(result.autoExpandGroups.size).toBe(0)
    expect(result.autoExpandRuns.size).toBe(0)
  })

  it('narrows to matching nodes and recomputes counts', () => {
    const result = filterEnricherTree([group()], '812-555')
    expect(result.groups).toHaveLength(1)
    const filteredRun = result.groups[0].runs[0]
    expect(filteredRun.created_nodes).toEqual([PHONE])
    expect(filteredRun.created_count).toBe(1)
    expect(filteredRun.created_total).toBe(1)
    expect(filteredRun.record_documents).toBe(0)
    expect(filteredRun.updated_nodes).toEqual([])
    expect(filteredRun.updated_count).toBe(0)
    expect(result.groups[0].total_created).toBe(1)
    expect(result.groups[0].total_record_documents).toBe(0)
    expect(result.groups[0].total_updated).toBe(0)
    expect(result.autoExpandGroups).toEqual(new Set(['individual_to_tps']))
    expect(result.autoExpandRuns).toEqual(new Set([runKey(run())]))
  })

  it('keeps the run whole on a target-label match', () => {
    const result = filterEnricherTree([group()], 'jane doe')
    const filteredRun = result.groups[0].runs[0]
    expect(filteredRun.created_nodes).toEqual([PHONE, RECORD])
    expect(filteredRun.updated_nodes).toEqual([PRIMARY])
    expect(result.groups[0].total_created).toBe(1)
    expect(result.groups[0].total_record_documents).toBe(1)
  })

  it('matches by status and by unchecked source reason', () => {
    const incomplete = run({
      job_id: 'job-2',
      status: 'incomplete',
      last_status: 'incomplete',
      outcome_reason: 'carrier lookup unavailable',
      sources_unchecked: [{ source: 'carrier', reason: 'no key configured' }],
      created_nodes: [LOCATION],
      created_count: 1,
      created_total: 1,
      record_documents: 0,
      updated_nodes: [PHONE],
      updated_count: 1
    })
    const groups = [group(), group({ enricher: 'phone_to_validator', runs: [incomplete] })]
    const byStatus = filterEnricherTree(groups, 'incomplete')
    expect(byStatus.groups).toHaveLength(1)
    expect(byStatus.groups[0].enricher).toBe('phone_to_validator')
    const byReason = filterEnricherTree(groups, 'no key')
    expect(byReason.groups).toHaveLength(1)
    expect(byReason.groups[0].runs[0].created_nodes).toEqual([LOCATION])
  })

  it('matches by enricher name and drops non-matching groups', () => {
    const groups = [
      group(),
      group({ enricher: 'individual_to_mycase', runs: [run({ job_id: 'job-3' })] })
    ]
    const result = filterEnricherTree(groups, 'mycase')
    expect(result.groups).toHaveLength(1)
    expect(result.groups[0].enricher).toBe('individual_to_mycase')
    expect(result.groups[0].runs[0].created_nodes).toEqual([PHONE, RECORD])
  })

  it('finds updated nodes (update-only runs stay visible)', () => {
    const updateOnly = run({
      job_id: 'job-4',
      created_nodes: [],
      created_count: 0,
      created_total: 0,
      record_documents: 0,
      updated_nodes: [LOCATION],
      updated_count: 1
    })
    const result = filterEnricherTree(
      [group({ runs: [updateOnly] })],
      'terre haute'
    )
    expect(result.groups).toHaveLength(1)
    expect(result.groups[0].runs[0].updated_nodes).toEqual([LOCATION])
    expect(result.groups[0].total_updated).toBe(1)
  })
})

describe('groupRunsByPair', () => {
  it('groups retries into one settled pair with the latest verdict', () => {
    const failed = run({
      job_id: 'job-fail',
      status: 'failed',
      last_status: 'failed',
      retryable: true,
      run_count: 2,
      is_latest: false,
      error: 'chrome exploded',
      started_at: '2026-12-02T10:04:00Z',
      finished_at: '2026-12-02T10:05:00Z',
      created_nodes: [],
      created_count: 0,
      created_total: 0,
      record_documents: 0,
      updated_nodes: [],
      updated_count: 0
    })
    const retried = run({
      job_id: 'job-retry',
      run_count: 2,
      is_latest: true,
      started_at: '2026-12-02T11:04:00Z',
      finished_at: '2026-12-02T11:06:00Z'
    })
    const pairs = groupRunsByPair(group({ runs: [failed, retried] }))
    expect(pairs).toHaveLength(1)
    expect(pairs[0].runCount).toBe(2)
    expect(pairs[0].latest.job_id).toBe('job-retry')
    expect(pairs[0].retryable).toBe(false)
    expect(pairs[0].runs.map((r) => r.job_id)).toEqual([
      'job-retry',
      'job-fail'
    ])
    expect(pairs[0].totalCreated).toBe(1)
    expect(pairs[0].totalUpdated).toBe(1)
    expect(pairStatusCounts(pairs)).toEqual({ succeeded: 1 })
  })

  it('marks a failed latest run retryable', () => {
    const failed = run({
      job_id: 'job-fail',
      status: 'failed',
      last_status: 'failed',
      retryable: true,
      error: 'rate limited'
    })
    const pairs = groupRunsByPair(group({ runs: [failed] }))
    expect(pairs[0].retryable).toBe(true)
    expect(pairStatusCounts(pairs)).toEqual({ failed: 1 })
  })
})

describe('hasActiveJobs', () => {
  it('is false when every run is terminal', () => {
    expect(hasActiveJobs([group()])).toBe(false)
    expect(hasActiveJobs([])).toBe(false)
  })

  it('is true while a run is queued or running', () => {
    const running = group({
      runs: [run({ status: 'running', last_status: 'running' })]
    })
    expect(hasActiveJobs([group(), running])).toBe(true)
    const queued = group({
      runs: [run({ status: 'queued', last_status: 'queued' })]
    })
    expect(hasActiveJobs([queued])).toBe(true)
  })
})
