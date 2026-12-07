import { describe, it, expect } from 'vitest'
import {
  summarizeCondition,
  summarizeConditions,
  validateConditions,
  newStepId
} from './flow-conditions'

/**
 * Condition summary wording must match the backend evaluator
 * (`flowsint_core.core.flow_conditions.summarize_condition`)
 * so the editor, execution view, and recorded step summaries
 * read identically.
 */

describe('summarizeCondition', () => {
  it('words each condition type like the backend', () => {
    expect(summarizeCondition({ type: 'verified_only' })).toBe(
      'Run only on verified people'
    )
    expect(summarizeCondition({ type: 'if_new_nodes' })).toBe(
      'Run only if earlier steps found new nodes'
    )
    expect(
      summarizeCondition({ type: 'if_inputs_at_least', count: 3 })
    ).toBe('Run only with at least 3 inputs')
    expect(
      summarizeCondition({ type: 'min_confidence', threshold: 0.8 })
    ).toBe('Run only at confidence ≥ 0.8')
    expect(
      summarizeCondition({ type: 'if_property', key: 'email', op: 'exists' })
    ).toBe('Run only where email is set')
    expect(
      summarizeCondition({
        type: 'if_property',
        key: 'current_address.city',
        op: 'equals',
        value: 'Terre Haute'
      })
    ).toBe("Run only where current_address.city equals 'Terre Haute'")
  })

  it('summarizes a list in order', () => {
    expect(
      summarizeConditions([
        { type: 'verified_only' },
        { type: 'if_new_nodes' }
      ])
    ).toEqual([
      'Run only on verified people',
      'Run only if earlier steps found new nodes'
    ])
    expect(summarizeConditions(undefined)).toEqual([])
  })
})

describe('validateConditions', () => {
  it('accepts valid conditions', () => {
    expect(
      validateConditions([
        { type: 'verified_only' },
        { type: 'if_inputs_at_least', count: 2 },
        { type: 'min_confidence', threshold: 0.5 },
        { type: 'if_property', key: 'email', op: 'contains', value: 'x' }
      ])
    ).toEqual([])
  })

  it('flags bad counts, thresholds, and property specs', () => {
    expect(
      validateConditions([{ type: 'if_inputs_at_least', count: 0 }])
    ).toHaveLength(1)
    expect(
      validateConditions([{ type: 'min_confidence', threshold: 1.5 }])
    ).toHaveLength(1)
    expect(
      validateConditions([{ type: 'if_property', key: '', op: 'exists' }])
    ).toHaveLength(1)
    expect(
      validateConditions([{ type: 'if_property', key: 'email', op: 'equals' }])
    ).toHaveLength(1)
  })
})

describe('newStepId', () => {
  it('produces unique ids', () => {
    const ids = new Set(Array.from({ length: 50 }, () => newStepId()))
    expect(ids.size).toBe(50)
  })
})
