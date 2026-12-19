import { describe, expect, it } from 'vitest'
import { summarizeResolveAll } from './resolve-all-summary'
import type { ResolveAllMergesResult } from './sketch-commands-service'

const base: ResolveAllMergesResult = {
  individuals_checked: 62,
  individuals_total: 62,
  candidates_created: 4,
  candidates_existing: 0,
  pairs_reviewed: 100,
  errors: [],
  stopped: false
}

describe('summarizeResolveAll', () => {
  it('success summary without errors', () => {
    const summary = summarizeResolveAll(base)
    expect(summary.hasErrors).toBe(false)
    expect(summary.text).toContain('4 new merge candidate(s)')
    expect(summary.text).toContain('Review tab')
  })

  it('names failing people and their errors', () => {
    const summary = summarizeResolveAll({
      ...base,
      candidates_created: 0,
      errors: [
        { label: 'Scott Stevens', error: 'node_id is not a valid identifier' },
        { label: 'Jane Doe', error: 'merge service HTTP 429' }
      ]
    })
    expect(summary.hasErrors).toBe(true)
    expect(summary.text).toContain('2 error(s)')
    expect(summary.text).toContain(
      'Scott Stevens: node_id is not a valid identifier'
    )
    expect(summary.text).toContain('Jane Doe: merge service HTTP 429')
  })

  it('caps named errors and points at Activity for the rest', () => {
    const errors = Array.from({ length: 62 }, (_, index) => ({
      label: `Person ${index}`,
      error: 'boom'
    }))
    const summary = summarizeResolveAll({ ...base, errors })
    expect(summary.hasErrors).toBe(true)
    expect(summary.text).toContain('62 error(s)')
    expect(summary.text).toContain('+59 more in Activity')
  })
})
