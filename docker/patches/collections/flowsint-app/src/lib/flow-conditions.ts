/**
 * Step conditions for conditional flow recipes.
 *
 * Mirrors the backend evaluator
 * (`flowsint_core.core.flow_conditions`): filters narrow a
 * step's inputs (`verified_only`, `if_property`,
 * `min_confidence`), gates decide whether it runs
 * (`if_new_nodes`, `if_inputs_at_least`). Conditions compose
 * as AND; evaluation order is filters in list order, then
 * gates on the filtered set, then the per-step input cap.
 * Summaries here must stay worded like the backend's
 * `summarize_condition` so editor, execution view, and
 * recorded step summaries read identically.
 */

export type FlowConditionType =
  | 'verified_only'
  | 'if_property'
  | 'min_confidence'
  | 'if_new_nodes'
  | 'if_inputs_at_least'

export type FlowPropertyOp = 'exists' | 'equals' | 'contains'

export interface FlowCondition {
  type: FlowConditionType
  /** if_inputs_at_least: minimum surviving inputs. */
  count?: number
  /** min_confidence: 0–1 threshold. */
  threshold?: number
  /** if_property: property key (dotted paths allowed). */
  key?: string
  op?: FlowPropertyOp
  value?: string
}

export interface ConditionDef {
  type: FlowConditionType
  label: string
  kind: 'filter' | 'gate'
  description: string
  defaultCondition: FlowCondition
}

export const CONDITION_DEFS: ConditionDef[] = [
  {
    type: 'verified_only',
    label: 'Verified people only',
    kind: 'filter',
    description:
      'Keep only inputs whose identity verification passed. Unverified inputs are recorded as skipped (condition_unverified).',
    defaultCondition: { type: 'verified_only' }
  },
  {
    type: 'if_property',
    label: 'Property match',
    kind: 'filter',
    description:
      'Keep only inputs whose property exists, equals, or contains a value. Dotted paths work (current_address.city).',
    defaultCondition: { type: 'if_property', key: '', op: 'exists', value: '' }
  },
  {
    type: 'min_confidence',
    label: 'Minimum confidence',
    kind: 'filter',
    description:
      'Keep only inputs at or above a 0–1 confidence (explicit confidence, else the verification score). Inputs with no confidence signal are filtered out.',
    defaultCondition: { type: 'min_confidence', threshold: 0.8 }
  },
  {
    type: 'if_new_nodes',
    label: 'Only if new nodes found',
    kind: 'gate',
    description:
      'Run only when earlier steps in this branch created at least one graph node.',
    defaultCondition: { type: 'if_new_nodes' }
  },
  {
    type: 'if_inputs_at_least',
    label: 'Minimum inputs',
    kind: 'gate',
    description:
      'Run only when at least N inputs survive the filters above.',
    defaultCondition: { type: 'if_inputs_at_least', count: 2 }
  }
]

export function conditionDef(type: FlowConditionType): ConditionDef {
  return CONDITION_DEFS.find((d) => d.type === type) ?? CONDITION_DEFS[0]
}

/** Plain-language one-liner (matches the backend wording). */
export function summarizeCondition(condition: FlowCondition): string {
  switch (condition.type) {
    case 'verified_only':
      return 'Run only on verified people'
    case 'if_new_nodes':
      return 'Run only if earlier steps found new nodes'
    case 'if_inputs_at_least':
      return `Run only with at least ${condition.count ?? '?'} inputs`
    case 'min_confidence':
      return `Run only at confidence ≥ ${condition.threshold ?? '?'}`
    case 'if_property': {
      const key = condition.key ?? ''
      const op = condition.op ?? 'exists'
      if (op === 'exists') return `Run only where ${key} is set`
      return `Run only where ${key} ${op} '${condition.value ?? ''}'`
    }
    default:
      return `Unknown condition ${String(condition.type)}`
  }
}

export function summarizeConditions(
  conditions: FlowCondition[] | undefined | null
): string[] {
  return (conditions ?? []).map(summarizeCondition)
}

/** Client-side mirror of backend validation (save also checks). */
export function validateConditions(
  conditions: FlowCondition[] | undefined | null
): string[] {
  const problems: string[] = []
  ;(conditions ?? []).forEach((condition, index) => {
    const prefix = `Condition ${index + 1}`
    switch (condition.type) {
      case 'if_inputs_at_least':
        if (
          condition.count === undefined ||
          !Number.isInteger(condition.count) ||
          condition.count < 1
        ) {
          problems.push(`${prefix}: needs a whole-number count of at least 1`)
        }
        break
      case 'min_confidence':
        if (
          condition.threshold === undefined ||
          Number.isNaN(condition.threshold) ||
          condition.threshold < 0 ||
          condition.threshold > 1
        ) {
          problems.push(`${prefix}: threshold must be between 0 and 1`)
        }
        break
      case 'if_property':
        if (!condition.key?.trim()) {
          problems.push(`${prefix}: needs a property key`)
        }
        if (
          (condition.op === 'equals' || condition.op === 'contains') &&
          !condition.value?.trim()
        ) {
          problems.push(`${prefix}: ${condition.op} needs a value`)
        }
        break
      default:
        break
    }
  })
  return problems
}

/** New stable step UUID (editor-assigned at node creation). */
export function newStepId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `step-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}
