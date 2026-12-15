import { describe, it, expect } from 'vitest'
import {
  admiraltyGrade,
  buildEpistemicMap,
  collectionBridgeForNode,
  epistemicForEdge,
  roleBadgeForNode
} from './epistemic'
import type { RelationshipClassification } from '@/api/collection-service'

const classification = (
  overrides?: Partial<RelationshipClassification>
): RelationshipClassification => ({
  id: 'c1',
  relationship_uuid: 'edge-uuid-1',
  label: 'KNOWS',
  classification: 'personal',
  custom_type: null,
  verification_status: 'unverified',
  confidence_source: 'B',
  confidence_credibility: 2,
  notes: null,
  valid_from: null,
  valid_until: null,
  classified_by: null,
  created_at: '2026-12-15T00:00:00Z',
  updated_at: '2026-12-15T00:00:00Z',
  ...overrides
})

describe('admiraltyGrade', () => {
  it('formats letter + credibility', () => {
    expect(admiraltyGrade('B', 2)).toBe('B2')
    expect(admiraltyGrade('a', 1)).toBe('A1')
    expect(admiraltyGrade('F', 6)).toBe('F6')
  })
  it('rejects missing or invalid halves', () => {
    expect(admiraltyGrade(null, 2)).toBeNull()
    expect(admiraltyGrade('B', null)).toBeNull()
    expect(admiraltyGrade('G', 2)).toBeNull()
    expect(admiraltyGrade('B', 0)).toBeNull()
    expect(admiraltyGrade('B', 7)).toBeNull()
    expect(admiraltyGrade('B', 2.5)).toBeNull()
  })
})

describe('epistemicForEdge', () => {
  it('verified classification renders solid with grade', () => {
    const info = epistemicForEdge(null, classification({ verification_status: 'verified' }))
    expect(info).toMatchObject({ state: 'verified', admiralty: 'B2', dashed: false })
    expect(info.strokeOverride).toBeNull()
  })
  it('unverified/reported are dashed, disputed/false muted red', () => {
    expect(epistemicForEdge(null, classification()).dashed).toBe(true)
    expect(
      epistemicForEdge(null, classification({ verification_status: 'reported' })).dashed
    ).toBe(true)
    const disputed = epistemicForEdge(
      null,
      classification({ verification_status: 'disputed' })
    )
    expect(disputed.strokeOverride).toContain('185, 28, 28')
    expect(disputed.dashed).toBe(false)
  })
  it('classification wins over edge payload fields', () => {
    const info = epistemicForEdge(
      { verification_status: 'verified' },
      classification({ verification_status: 'disputed' })
    )
    expect(info.state).toBe('disputed')
  })
  it('falls back to payload fields incl. inferred/false flags', () => {
    expect(epistemicForEdge({ inferred: true })).toMatchObject({
      state: 'inferred',
      dashed: true
    })
    expect(epistemicForEdge({ properties: { epistemic_status: 'refuted' } }).state).toBe(
      'false'
    )
    expect(
      epistemicForEdge({ confidence_source: 'C', confidence_credibility: 3 }).admiralty
    ).toBe('C3')
  })
  it('no signal is unknown, solid, no override (legacy look)', () => {
    expect(epistemicForEdge({ label: 'KNOWS' })).toEqual({
      state: 'unknown',
      admiralty: null,
      dashed: false,
      strokeOverride: null
    })
    expect(epistemicForEdge(null).state).toBe('unknown')
  })
})

describe('buildEpistemicMap', () => {
  it('keys by relationship uuid', () => {
    const map = buildEpistemicMap({ 'edge-uuid-1': classification() })
    expect(map.get('edge-uuid-1')?.admiralty).toBe('B2')
    expect(map.size).toBe(1)
  })
})

describe('roleBadgeForNode', () => {
  const node = (nodeType: string, role?: string) => ({
    nodeType,
    nodeProperties: role ? { investigation_role: role } : {}
  })
  it('maps roles to POI/FAM/ASSOC on Individuals', () => {
    expect(roleBadgeForNode(node('Individual', 'primary_subject'))?.kind).toBe('POI')
    expect(roleBadgeForNode(node('individual', 'family_member'))?.kind).toBe('FAM')
    expect(roleBadgeForNode(node('Individual', 'associate'))?.kind).toBe('ASSOC')
    expect(roleBadgeForNode(node('Individual', 'related_person'))?.kind).toBe('ASSOC')
  })
  it('no badge for non-Individuals, missing or unknown roles', () => {
    expect(roleBadgeForNode(node('Location', 'primary_subject'))).toBeNull()
    expect(roleBadgeForNode(node('Individual'))).toBeNull()
    expect(roleBadgeForNode(node('Individual', 'suspect'))).toBeNull()
    expect(roleBadgeForNode(null)).toBeNull()
  })
})

describe('collectionBridgeForNode', () => {
  it('reads a valid bridge annotation, rejects singletons', () => {
    const bridge = { collectionIds: ['c1', 'c2'], collectionNames: ['A', 'B'] }
    expect(
      collectionBridgeForNode({ nodeProperties: { __collectionBridge: bridge } })
    ).toEqual(bridge)
    expect(
      collectionBridgeForNode({
        nodeProperties: { __collectionBridge: { collectionIds: ['c1'], collectionNames: ['A'] } }
      })
    ).toBeNull()
    expect(collectionBridgeForNode({ nodeProperties: {} })).toBeNull()
  })
})
