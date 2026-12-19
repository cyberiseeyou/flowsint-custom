import type { MergeCandidate } from '@/api/investigation-records-service'

/**
 * Execution warnings recorded on a merge candidate.
 *
 * The decide/retry toast says "see the candidate for details" on
 * a failed or partial merge, so the card must actually render
 * `execution_result.warnings` — before this helper existed the
 * warnings were stored but never shown anywhere, and execution
 * failures were undiagnosable from the Review tab.
 */
export const executionWarnings = (
  candidate: Pick<MergeCandidate, 'execution_result'>
): string[] => {
  const result = candidate.execution_result
  if (!result || typeof result !== 'object') return []
  const warnings = (result as { warnings?: unknown }).warnings
  if (!Array.isArray(warnings)) return []
  return warnings
    .map((warning) => {
      if (typeof warning === 'string') return warning.trim()
      if (warning && typeof warning === 'object') {
        const record = warning as Record<string, unknown>
        const text = record.error ?? record.message ?? record.warning
        return typeof text === 'string' ? text.trim() : ''
      }
      return ''
    })
    .filter((warning) => warning.length > 0)
}
