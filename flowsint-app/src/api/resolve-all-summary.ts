import type { ResolveAllMergesResult } from './sketch-commands-service'

/**
 * Toast text for a resolve-all duplicate check.
 *
 * Per-node errors must be visible in the command result itself:
 * a success toast carrying only an error count hid a total
 * candidate-generation outage (62/62 anchors failing) behind
 * "0 new merge candidate(s), 62 error(s)". When errors exist the
 * summary names the first few failing people with their error
 * text and is flagged so the caller can use an error toast;
 * the full per-node list stays in the Activity panel.
 */
export interface ResolveAllSummary {
  text: string
  hasErrors: boolean
}

const MAX_NAMED_ERRORS = 3

export const summarizeResolveAll = (
  result: ResolveAllMergesResult
): ResolveAllSummary => {
  const base =
    `Checked ${result.individuals_checked} of ${result.individuals_total} people: ` +
    `${result.candidates_created} new merge candidate(s), ` +
    `${result.candidates_existing} already open` +
    (result.stopped ? ' (stopped early)' : '')
  if (result.errors.length === 0) {
    return {
      text: `${base}. Approve candidates in the Review tab.`,
      hasErrors: false
    }
  }
  const named = result.errors
    .slice(0, MAX_NAMED_ERRORS)
    .map((entry) => `${entry.label ?? 'Unknown'}: ${entry.error}`)
    .join('; ')
  const remainder =
    result.errors.length > MAX_NAMED_ERRORS
      ? `; +${result.errors.length - MAX_NAMED_ERRORS} more in Activity`
      : ''
  return {
    text:
      `${base}, ${result.errors.length} error(s) — ${named}${remainder}. ` +
      'Approve candidates in the Review tab.',
    hasErrors: true
  }
}
