/**
 * Pure triage-queue logic for the Review workspace.
 *
 * Builds keyboard-triage queues from the review-queue payload,
 * ages items from their ``first_seen_at`` evidence timestamps,
 * and maps keys to per-kind actions. No React, no fetching —
 * everything here is unit-tested in triage-queue.test.ts. The
 * component (triage-mode.tsx) owns effects; decision semantics
 * stay in the existing backend services.
 */
import type {
  Contradiction,
  EnrichmentJob,
  MergeCandidate,
  NextStep,
  RelationshipSuggestion,
  ReviewQueue,
  SharedIdentifierItem
} from '@/api/investigation-records-service'

export type TriageKind =
  | 'merge'
  | 'contradiction'
  | 'relationship'
  | 'shared_identifier'
  | 'next_step'
  | 'flagged'
  | 'failed_job'

export type TriageQueueId = 'all' | TriageKind

export interface TriageItem {
  /** Stable identity within a queue snapshot (kind + source key). */
  key: string
  kind: TriageKind
  title: string
  /** ISO timestamp of the underlying evidence, when known. */
  firstSeenAt: string | null
  /** Graph node uuids the item concerns (for graph highlighting). */
  nodeUuids: string[]
  merge?: MergeCandidate
  contradiction?: Contradiction
  relationship?: RelationshipSuggestion
  sharedIdentifier?: SharedIdentifierItem
  /** Holder a relationship suggestion backs with family evidence. */
  recommendedHolderUuid?: string | null
  nextStep?: NextStep
  nextStepIndex?: number
  flagged?: { node_uuid: string | null; label: string; reason: string | null }
  failedJob?: EnrichmentJob
}

export const QUEUE_ORDER: TriageKind[] = [
  'merge',
  'contradiction',
  'relationship',
  'shared_identifier',
  'next_step',
  'flagged',
  'failed_job'
]

export const QUEUE_LABELS: Record<TriageQueueId, string> = {
  all: 'All',
  merge: 'Merges',
  contradiction: 'Contradictions',
  relationship: 'Relationships',
  shared_identifier: 'Shared IDs',
  next_step: 'Next steps',
  flagged: 'Flagged',
  failed_job: 'Failed jobs'
}

/** Stable contradiction key (mirrors review-panel's derivation). */
export const contradictionKeyOf = (c: Contradiction): string | null =>
  c.key ??
  (c.kind === 'conflicting_values'
    ? c.node_uuid && c.property
      ? `conflicting_values:${c.node_uuid}:${c.property}`
      : null
    : c.node_a_uuid && c.node_b_uuid
      ? `identity_conflict:${c.node_a_uuid}:${c.node_b_uuid}`
      : null)

const nextStepTitle = (step: NextStep): string =>
  step.title ?? step.label ?? step.enricher ?? step.kind.split('_').join(' ')

/**
 * Build per-kind triage queues from one review snapshot.
 *
 * Resolved contradictions and non-proposed merge candidates are
 * excluded — triage is only for items still awaiting a decision.
 * Failed jobs come from the jobs list (richer than the queue's
 * failed_jobs summary) so retry + error detail are available.
 */
export function buildTriageQueues(
  queue: ReviewQueue | null,
  candidates: MergeCandidate[],
  jobs: EnrichmentJob[]
): Record<TriageQueueId, TriageItem[]> {
  const queues: Record<TriageKind, TriageItem[]> = {
    merge: [],
    contradiction: [],
    relationship: [],
    shared_identifier: [],
    next_step: [],
    flagged: [],
    failed_job: []
  }

  for (const candidate of candidates) {
    if (candidate.status !== 'proposed') continue
    queues.merge.push({
      key: `merge:${candidate.id}`,
      kind: 'merge',
      title: `${candidate.node_a_label ?? 'Unknown'} ↔ ${candidate.node_b_label ?? 'Unknown'}`,
      firstSeenAt: candidate.first_seen_at ?? candidate.created_at ?? null,
      nodeUuids: [candidate.node_a_uuid, candidate.node_b_uuid],
      merge: candidate
    })
  }

  for (const [index, contradiction] of (queue?.contradictions ?? []).entries()) {
    const resolved =
      contradiction.resolved === false ? null : (contradiction.resolution ?? null)
    if (resolved) continue
    const key = contradictionKeyOf(contradiction) ?? `contradiction-${index}`
    queues.contradiction.push({
      key: `contradiction:${key}`,
      kind: 'contradiction',
      title:
        contradiction.kind === 'conflicting_values'
          ? `${contradiction.property ?? 'Value'} conflicts`
          : `${contradiction.node_a_label ?? '?'} vs ${contradiction.node_b_label ?? '?'}`,
      firstSeenAt: contradiction.first_seen_at ?? null,
      nodeUuids: [
        contradiction.node_uuid,
        contradiction.node_a_uuid,
        contradiction.node_b_uuid
      ].filter((u): u is string => Boolean(u)),
      contradiction
    })
  }

  for (const suggestion of queue?.relationship_suggestions ?? []) {
    queues.relationship.push({
      key: `relationship:${suggestion.key}`,
      kind: 'relationship',
      title: `${suggestion.node_a_label} ↔ ${suggestion.node_b_label}`,
      firstSeenAt: suggestion.first_seen_at ?? null,
      nodeUuids: [suggestion.node_a_uuid, suggestion.node_b_uuid],
      relationship: suggestion
    })
  }

  for (const item of queue?.shared_identifiers ?? []) {
    queues.shared_identifier.push({
      key: `shared_identifier:${item.key}`,
      kind: 'shared_identifier',
      title: `${item.identifier.type} ${item.identifier.label}`,
      firstSeenAt: item.first_seen_at ?? null,
      nodeUuids: [
        ...(item.identifier.uuid ? [item.identifier.uuid] : []),
        ...item.holders.map((h) => h.uuid)
      ],
      sharedIdentifier: item,
      recommendedHolderUuid: recommendedHolderUuid(
        item,
        queue?.relationship_suggestions ?? []
      )
    })
  }

  for (const [index, step] of (queue?.next_steps ?? []).entries()) {
    queues.next_step.push({
      key: `next_step:${step.id ?? `step-${index}`}`,
      kind: 'next_step',
      title: nextStepTitle(step),
      firstSeenAt: step.first_seen_at ?? null,
      nodeUuids: step.node_uuid ? [step.node_uuid] : [],
      nextStep: step,
      nextStepIndex: index
    })
  }

  for (const [index, flagged] of (queue?.flagged_nodes ?? []).entries()) {
    queues.flagged.push({
      key: `flagged:${flagged.node_uuid ?? `flagged-${index}`}`,
      kind: 'flagged',
      title: flagged.label,
      firstSeenAt: flagged.first_seen_at ?? null,
      nodeUuids: flagged.node_uuid ? [flagged.node_uuid] : [],
      flagged
    })
  }

  for (const job of jobs) {
    if (job.status !== 'failed') continue
    queues.failed_job.push({
      key: `failed_job:${job.id}`,
      kind: 'failed_job',
      title: job.enricher_name,
      firstSeenAt: job.created_at ?? null,
      nodeUuids: job.target_node_uuids ?? [],
      failedJob: job
    })
  }

  const all = QUEUE_ORDER.flatMap((kind) => queues[kind])
  return { all, ...queues }
}

const MINUTE_MS = 60_000
const HOUR_MS = 60 * MINUTE_MS
const DAY_MS = 24 * HOUR_MS

/** Items older than this render with stale highlighting. */
export const STALE_AFTER_MS = 7 * DAY_MS

const parseTime = (iso: string | null): number | null => {
  if (!iso) return null
  const parsed = Date.parse(iso)
  return Number.isNaN(parsed) ? null : parsed
}

/** Compact age label: "just now", "5m old", "3h old", "2d old", "3w old". */
export function formatAge(iso: string | null, now: number = Date.now()): string | null {
  const at = parseTime(iso)
  if (at === null) return null
  const age = Math.max(0, now - at)
  if (age < MINUTE_MS) return 'just now'
  if (age < HOUR_MS) return `${Math.floor(age / MINUTE_MS)}m old`
  if (age < DAY_MS) return `${Math.floor(age / HOUR_MS)}h old`
  if (age < 7 * DAY_MS) return `${Math.floor(age / DAY_MS)}d old`
  return `${Math.floor(age / (7 * DAY_MS))}w old`
}

/** True when the item's evidence is older than the stale threshold. */
export function isStale(iso: string | null, now: number = Date.now()): boolean {
  const at = parseTime(iso)
  return at !== null && now - at > STALE_AFTER_MS
}

export type TriageSortMode = 'queue' | 'oldest'

/** Sort a copy of items; 'oldest' puts unknown ages last. */
export function sortItems(items: TriageItem[], mode: TriageSortMode): TriageItem[] {
  if (mode === 'queue') return [...items]
  return [...items].sort((a, b) => {
    const at = parseTime(a.firstSeenAt)
    const bt = parseTime(b.firstSeenAt)
    if (at === null && bt === null) return 0
    if (at === null) return 1
    if (bt === null) return -1
    return at - bt
  })
}

export type TriageAction =
  | 'accept'
  | 'reject'
  | 'merge'
  | 'promote'
  | 'exclude'
  | 'details'
  | 'skip'
  | 'none'

/**
 * Map one key press to an action for one item kind.
 *
 * Semantics per kind (server effect in parentheses):
 * - merge: A/M approve (decide), R reject (decide), E exclude
 * - contradiction: A apply AI recommendation (or run AI review
 *   when none), M propose merge (identity only), R skip locally
 * - relationship: A accept, R dismiss
 * - shared_identifier: P promote first promotable holder,
 *   R dismiss
 * - next_step: A run the step (launch / promote-family / retry /
 *   open queue), P promote (promote steps), R skip locally
 * - flagged: E exclude, A/Enter details, R skip locally
 * - failed_job: A retry, R skip locally
 *
 * "Skip locally" never writes: the item stays in the queue; it
 * only advances the triage cursor. Kinds with a real dismiss
 * endpoint use it instead.
 */
export function keyActionFor(item: TriageItem, key: string): TriageAction {
  const k = key.toLowerCase()
  switch (item.kind) {
    case 'merge':
      if (k === 'a' || k === 'm') return 'accept'
      if (k === 'r') return 'reject'
      if (k === 'e') return 'exclude'
      break
    case 'contradiction':
      if (k === 'a') return 'accept'
      if (k === 'm')
        return item.contradiction?.kind === 'identity_conflict' ? 'merge' : 'none'
      if (k === 'r') return 'skip'
      break
    case 'relationship':
      if (k === 'a') return 'accept'
      if (k === 'r') return 'reject'
      break
    case 'shared_identifier':
      if (k === 'p') return 'promote'
      if (k === 'r') return 'reject'
      break
    case 'next_step':
      if (k === 'a') return 'accept'
      if (k === 'p')
        return item.nextStep?.action?.type === 'promote' ? 'promote' : 'none'
      if (k === 'r') return 'skip'
      break
    case 'flagged':
      if (k === 'e') return 'exclude'
      if (k === 'a') return 'details'
      if (k === 'r') return 'skip'
      break
    case 'failed_job':
      if (k === 'a') return 'accept'
      if (k === 'r') return 'skip'
      break
  }
  return 'none'
}

export type ContradictionPlan =
  | { type: 'resolve'; action: 'accept_value' | 'propose_merge' | 'mark_distinct'; value?: string }
  | { type: 'run_enricher'; enricher: string }
  | { type: 'ai_review' }
  | { type: 'investigator_decision' }

/**
 * What pressing A on a contradiction does.
 *
 * With a conclusive AI recommendation, A applies it. Without a
 * review (or an ambiguous one), A runs the AI review so the next
 * A can apply a recommendation — never a blind write.
 */
export function contradictionAcceptPlan(c: Contradiction): ContradictionPlan {
  const review = c.ai_review ?? null
  if (!review) return { type: 'ai_review' }
  switch (review.recommended_action) {
    case 'accept_value':
      return review.recommended_value
        ? { type: 'resolve', action: 'accept_value', value: review.recommended_value }
        : { type: 'ai_review' }
    case 'propose_merge':
      return { type: 'resolve', action: 'propose_merge' }
    case 'mark_distinct':
      return { type: 'resolve', action: 'mark_distinct' }
    case 'run_enricher':
      return review.suggested_enricher
        ? { type: 'run_enricher', enricher: review.suggested_enricher }
        : { type: 'ai_review' }
    default:
      return { type: 'investigator_decision' }
  }
}

/** First holder of a shared identifier that P would promote. */
/**
 * Holder backed by family evidence: a relationship suggestion whose
 * pair both hold this identifier. P promotes this holder first —
 * the evidence (shared identifier + surname + age gap) is cited on
 * the suggestion, so the promotion is never a blind first-match.
 */
export function recommendedHolderUuid(
  item: SharedIdentifierItem,
  suggestions: RelationshipSuggestion[]
): string | null {
  const byUuid = new Map(item.holders.map((h) => [h.uuid, h]))
  for (const suggestion of suggestions) {
    const a = byUuid.get(suggestion.node_a_uuid)
    const b = byUuid.get(suggestion.node_b_uuid)
    if (!a || !b) continue
    const candidate = [b, a].find((h) => h.role !== 'primary_subject')
    if (candidate) return candidate.uuid
  }
  return null
}

export function promotableHolder(
  item: SharedIdentifierItem,
  recommendedUuid?: string | null
) {
  const isPromotable = (h: SharedIdentifierItem['holders'][number]) =>
    h.temporal_relevance !== 'reference' &&
    h.role !== 'primary_subject' &&
    h.role !== 'family_member'
  if (recommendedUuid) {
    const recommended = item.holders.find((h) => h.uuid === recommendedUuid)
    if (recommended && isPromotable(recommended)) return recommended
  }
  return item.holders.find(isPromotable) ?? null
}

/**
 * Items a bulk action can actually decide server-side.
 *
 * Bulk never invents semantics: an item is eligible only when
 * the same key press on it alone would write a decision.
 * Contradictions need a conclusive plan (bulk never triggers
 * AI reviews); exclusions are never bulked.
 */
export function bulkEligible(items: TriageItem[], action: TriageAction): TriageItem[] {
  return items.filter((item) => {
    if (action === 'exclude' || action === 'details' || action === 'skip') return false
    if (item.kind === 'contradiction') {
      if (action === 'merge')
        return item.contradiction?.kind === 'identity_conflict'
      if (action !== 'accept') return false
      return contradictionAcceptPlan(item.contradiction as Contradiction).type === 'resolve'
    }
    if (action === 'accept') return keyActionFor(item, 'a') === 'accept'
    if (action === 'reject') return keyActionFor(item, 'r') === 'reject'
    if (action === 'merge') return keyActionFor(item, 'm') === 'accept'
    if (action === 'promote') {
      if (item.kind === 'shared_identifier')
        return (
          promotableHolder(
            item.sharedIdentifier as SharedIdentifierItem,
            item.recommendedHolderUuid
          ) !== null
        )
      return keyActionFor(item, 'p') === 'promote'
    }
    return false
  })
}

/** Human label for what a key does on the current item (footer hints). */
export function actionHint(item: TriageItem, action: TriageAction): string | null {
  switch (item.kind) {
    case 'merge':
      if (action === 'accept') return 'Approve merge'
      if (action === 'reject') return 'Reject candidate'
      if (action === 'exclude') return 'Exclude wrong person'
      return null
    case 'contradiction': {
      if (action === 'accept') {
        const plan = contradictionAcceptPlan(item.contradiction as Contradiction)
        if (plan.type === 'resolve')
          return plan.action === 'accept_value'
            ? 'Accept recommended value'
            : plan.action === 'propose_merge'
              ? 'Propose merge'
              : 'Mark distinct'
        if (plan.type === 'run_enricher') return `Run ${plan.enricher}`
        if (plan.type === 'ai_review') return 'Run AI review'
        return 'Needs your decision (Enter)'
      }
      if (action === 'merge') return 'Propose merge'
      if (action === 'skip') return 'Skip'
      return null
    }
    case 'relationship':
      if (action === 'accept') return 'Accept relationship'
      if (action === 'reject') return 'Ignore suggestion'
      return null
    case 'shared_identifier': {
      if (action === 'promote') {
        const holder = promotableHolder(
          item.sharedIdentifier as SharedIdentifierItem,
          item.recommendedHolderUuid
        )
        return holder ? `Promote ${holder.label}` : null
      }
      if (action === 'reject') return 'Ignore'
      return null
    }
    case 'next_step': {
      const step = item.nextStep as NextStep
      if (action === 'accept') {
        if (step.action?.type === 'launch_enricher')
          return `Run ${step.action.enricher}`
        if (step.action?.type === 'promote') return 'Promote (family)'
        if (step.action?.type === 'retry_job') return 'Retry job'
        if (step.action?.type === 'open_review') return 'Open queue'
        return step.enricher ? `Run ${step.enricher}` : null
      }
      if (action === 'promote') return 'Promote (family)'
      if (action === 'skip') return 'Skip'
      return null
    }
    case 'flagged':
      if (action === 'exclude') return 'Exclude wrong person'
      if (action === 'details') return 'Inspect node'
      if (action === 'skip') return 'Skip'
      return null
    case 'failed_job':
      if (action === 'accept') return 'Retry job'
      if (action === 'skip') return 'Skip'
      return null
  }
}
