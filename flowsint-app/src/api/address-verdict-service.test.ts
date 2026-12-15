import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('./api', () => ({
  fetchWithAuth: vi.fn(async (url: string) => ({ url }))
}))

import { fetchWithAuth } from './api'
import {
  addressVerdictService,
  formatVerdictDate,
  formatVerdictScore,
  peopleFromNodes,
  verdictCategoryMeta
} from './address-verdict-service'
import type { GraphNode } from '@/types'

describe('addressVerdictService URLs', () => {
  beforeEach(() => vi.mocked(fetchWithAuth).mockClear())
  it('omits person_uuid so the backend picks the primary subject', async () => {
    await addressVerdictService.getAddressVerdict('sk1')
    expect(vi.mocked(fetchWithAuth).mock.calls[0][0]).toBe(
      '/api/sketches/sk1/address-verdict'
    )
    await addressVerdictService.getAddressVerdict('sk1', null)
    expect(vi.mocked(fetchWithAuth).mock.calls[1][0]).toBe(
      '/api/sketches/sk1/address-verdict'
    )
  })
  it('passes person_uuid when a person is picked', async () => {
    await addressVerdictService.getAddressVerdict('sk1', 'u-amy')
    expect(vi.mocked(fetchWithAuth).mock.calls[0][0]).toBe(
      '/api/sketches/sk1/address-verdict?person_uuid=u-amy'
    )
  })
})

describe('verdictCategoryMeta', () => {
  it('labels and color-codes every contract category', () => {
    expect(verdictCategoryMeta('verified_current').label).toBe('Verified current')
    expect(verdictCategoryMeta('verified_current').className).toContain('green')
    expect(verdictCategoryMeta('latest_reported').label).toBe('Latest reported')
    expect(verdictCategoryMeta('latest_reported').className).toContain('blue')
    expect(verdictCategoryMeta('stale').label).toBe('Stale')
    expect(verdictCategoryMeta('stale').className).toContain('orange')
    expect(verdictCategoryMeta('unverified_lead').label).toBe('Unverified lead')
    expect(verdictCategoryMeta('unverified_lead').className).toContain('yellow')
    expect(verdictCategoryMeta('conflict').label).toBe('Conflict')
    expect(verdictCategoryMeta('conflict').className).toContain('red')
    expect(verdictCategoryMeta('no_data').label).toBe('No data')
  })
  it('falls back for unknown or missing categories', () => {
    expect(verdictCategoryMeta('something_new').label).toBe('something new')
    expect(verdictCategoryMeta(null).label).toBe('Unknown')
    expect(verdictCategoryMeta(undefined).label).toBe('Unknown')
  })
})

describe('formatVerdictScore', () => {
  it('renders the backend 0-100 scale explicitly', () => {
    expect(formatVerdictScore(82)).toBe('82/100')
    expect(formatVerdictScore(1)).toBe('1/100')
    expect(formatVerdictScore(0)).toBe('0/100')
    expect(formatVerdictScore(82.6)).toBe('83/100')
  })
  it('renders missing scores as a dash', () => {
    expect(formatVerdictScore(null)).toBe('—')
    expect(formatVerdictScore(undefined)).toBe('—')
    expect(formatVerdictScore(Number.NaN)).toBe('—')
  })
})

describe('formatVerdictDate', () => {
  it('trims ISO datetimes to the date', () => {
    expect(formatVerdictDate('2026-12-01T10:30:00Z')).toBe('2026-12-01')
    expect(formatVerdictDate('2026-12-01')).toBe('2026-12-01')
  })
  it('passes through unparseable values and dashes missing ones', () => {
    expect(formatVerdictDate('circa 2024')).toBe('circa 2024')
    expect(formatVerdictDate(null)).toBe('—')
    expect(formatVerdictDate(undefined)).toBe('—')
  })
})

const node = (
  uuid: string | undefined,
  nodeType: string,
  nodeLabel: string,
  role?: string
): Pick<GraphNode, 'uuid' | 'nodeType' | 'nodeLabel' | 'nodeProperties'> => ({
  uuid,
  nodeType,
  nodeLabel,
  nodeProperties: role ? { investigation_role: role } : {}
})

describe('peopleFromNodes', () => {
  it('keeps Individuals with uuids, primary first, then by label', () => {
    const people = peopleFromNodes([
      node('u-bob', 'Individual', 'Bob'),
      node('u-amy', 'Individual', 'Amy', 'primary_subject'),
      node('u-loc', 'Location', '123 Main St'),
      node(undefined, 'Individual', 'No Uuid'),
      node('u-cid', 'individual', 'Cid', 'family_member')
    ])
    expect(people.map((p) => p.label)).toEqual(['Amy', 'Bob', 'Cid'])
    expect(people[0]).toMatchObject({ uuid: 'u-amy', isPrimary: true, role: 'primary_subject' })
    expect(people[2]).toMatchObject({ isPrimary: false, role: 'family_member' })
  })
  it('dedupes by uuid', () => {
    const people = peopleFromNodes([
      node('u-amy', 'Individual', 'Amy'),
      node('u-amy', 'Individual', 'Amy Again')
    ])
    expect(people).toHaveLength(1)
    expect(people[0].label).toBe('Amy')
  })
})
