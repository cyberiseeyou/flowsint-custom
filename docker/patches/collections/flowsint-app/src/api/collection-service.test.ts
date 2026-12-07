import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { collectionService } from './collection-service'

/**
 * Request-shape tests for the collections API service: every method must
 * hit the Phase 2 route with the right HTTP method, path, and JSON body.
 * fetch is stubbed; the auth store has no token in this environment, so
 * no Authorization header is expected here. fetchWithAuth prefixes
 * VITE_API_URL (http://localhost:5001/api in the test env), so URL
 * assertions match the path suffix rather than the full URL.
 */

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  fetchMock.mockImplementation(async () => ({
    ok: true,
    status: 200,
    json: async () => ({})
  }))
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const lastCall = () => {
  const [url, init] = fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [
    string,
    RequestInit
  ]
  return { url, init, body: init.body ? JSON.parse(init.body as string) : undefined }
}

describe('collectionService request shapes', () => {
  it('lists collections for a sketch', async () => {
    await collectionService.listCollections('sketch-1')
    const { url, init } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/collections/?top_level_only=false')).toBe(true)
    expect(init.method).toBe('GET')
  })

  it('creates a collection with the Phase 2 payload', async () => {
    await collectionService.createCollection('sketch-1', {
      name: 'Family',
      description: 'Relatives',
      color: '#ef4444',
      parent_collection_id: null
    })
    const { url, init, body } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/collections/')).toBe(true)
    expect(init.method).toBe('POST')
    expect(body).toEqual({
      name: 'Family',
      description: 'Relatives',
      color: '#ef4444',
      parent_collection_id: null
    })
  })

  it('adds a member by durable uuid', async () => {
    await collectionService.addMember('sketch-1', 'c1', {
      member_type: 'node',
      member_id: '9b61334b-6b5b-453e-9192-a3386fcc0bce'
    })
    const { url, init, body } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/collections/c1/members')).toBe(true)
    expect(init.method).toBe('POST')
    expect(body).toEqual({ member_type: 'node', member_id: '9b61334b-6b5b-453e-9192-a3386fcc0bce' })
  })

  it('moves a collection to top level with a null parent', async () => {
    await collectionService.moveCollection('sketch-1', 'c1', null)
    const { url, init, body } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/collections/c1/move')).toBe(true)
    expect(init.method).toBe('POST')
    expect(body).toEqual({ parent_collection_id: null })
  })

  it('generates suggestions and reviews them', async () => {
    await collectionService.generateSuggestions('sketch-1')
    expect(lastCall().url.endsWith('/api/sketches/sketch-1/collections/suggestions/generate')).toBe(true)
    await collectionService.listSuggestions('sketch-1', 'pending')
    expect(lastCall().url.endsWith('/api/sketches/sketch-1/collections/suggestions?status=pending')).toBe(true)
    await collectionService.acceptSuggestion('sketch-1', 's1')
    expect(lastCall().url.endsWith('/api/sketches/sketch-1/collections/suggestions/s1/accept')).toBe(true)
    await collectionService.rejectSuggestion('sketch-1', 's1')
    expect(lastCall().url.endsWith('/api/sketches/sketch-1/collections/suggestions/s1/reject')).toBe(true)
  })

  it('classifies an edge by durable uuid (upsert payload)', async () => {
    await collectionService.classify('sketch-1', {
      relationship_uuid: 'a2af21e4-de71-4932-9c9a-52d3f48cfec1',
      label: 'ASSOCIATED_WITH',
      classification: 'family',
      verification_status: 'corroborated',
      confidence_source: 'B',
      confidence_credibility: 4,
      notes: 'Confirmed by marriage license.'
    })
    const { url, init, body } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/relationship-classifications/')).toBe(true)
    expect(init.method).toBe('POST')
    expect(body).toMatchObject({
      relationship_uuid: 'a2af21e4-de71-4932-9c9a-52d3f48cfec1',
      classification: 'family',
      confidence_source: 'B',
      confidence_credibility: 4
    })
  })

  it('creates evidence and links it to a node uuid', async () => {
    await collectionService.createEvidence('sketch-1', {
      title: 'Parcel report',
      source_type: 'document',
      source_url: 'https://example.test/parcel.pdf'
    })
    expect(lastCall().url.endsWith('/api/sketches/sketch-1/evidence/')).toBe(true)
    await collectionService.linkEvidence('sketch-1', 'ev-1', {
      target_type: 'node',
      target_uuid: '9b61334b-6b5b-453e-9192-a3386fcc0bce'
    })
    const { url, init, body } = lastCall()
    expect(url.endsWith('/api/sketches/sketch-1/evidence/ev-1/links')).toBe(true)
    expect(init.method).toBe('POST')
    expect(body).toMatchObject({ target_type: 'node' })
    await collectionService.listEvidenceByTarget(
      'sketch-1',
      'node',
      '9b61334b-6b5b-453e-9192-a3386fcc0bce'
    )
    expect(lastCall().url.endsWith(
      '/api/sketches/sketch-1/evidence/target/node/9b61334b-6b5b-453e-9192-a3386fcc0bce'
    )).toBe(true)
  })

  it('surfaces API error details as Error messages', async () => {
    fetchMock.mockImplementationOnce(async () => ({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Unknown member uuid.' })
    }))
    await expect(
      collectionService.addMember('sketch-1', 'c1', { member_type: 'node', member_id: 'nope' })
    ).rejects.toThrow('Unknown member uuid.')
  })
})
