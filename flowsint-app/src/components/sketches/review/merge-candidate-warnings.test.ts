import { describe, expect, it } from 'vitest'
import { executionWarnings } from './merge-candidate-warnings'

describe('executionWarnings', () => {
  it('returns recorded warnings for a failed candidate', () => {
    expect(
      executionWarnings({
        execution_result: {
          status: 'failed',
          warnings: ['host API HTTP 400: node_id is not a valid identifier']
        }
      })
    ).toEqual(['host API HTTP 400: node_id is not a valid identifier'])
  })

  it('extracts error text from object warnings', () => {
    expect(
      executionWarnings({
        execution_result: {
          warnings: [{ operation: 'apply_merge', error: 'node not found' }]
        }
      })
    ).toEqual(['node not found'])
  })

  it('returns empty for missing or malformed results', () => {
    expect(executionWarnings({ execution_result: null })).toEqual([])
    expect(executionWarnings({ execution_result: {} })).toEqual([])
    expect(
      executionWarnings({ execution_result: { warnings: 'nope' } })
    ).toEqual([])
    expect(
      executionWarnings({ execution_result: { warnings: ['', '  ', 42] } })
    ).toEqual([])
  })
})
