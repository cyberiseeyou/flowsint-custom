import { describe, expect, it, vi } from 'vitest'

vi.mock('./api', () => ({
  fetchWithAuth: vi.fn(async (endpoint: string) => ({
    sketch_id: 'sk-1',
    endpoint,
    enrichers: []
  }))
}))

import { lineageService } from './lineage-service'

// Regression: lineage-service treated fetchWithAuth's parsed JSON as
// a Response (`res.ok` undefined → always threw "HTTP undefined").
// fetchWithAuth already throws on non-OK and returns the body, so
// the service must return it directly.
describe('lineageService', () => {
  it('returns the parsed enricher tree body', async () => {
    const tree = await lineageService.getEnricherTree('sk-1')
    expect(tree.sketch_id).toBe('sk-1')
    expect(tree.enrichers).toEqual([])
  })

  it('returns the parsed lineage body', async () => {
    const lineage = await lineageService.getLineage('sk-1')
    expect(lineage.sketch_id).toBe('sk-1')
  })
})
