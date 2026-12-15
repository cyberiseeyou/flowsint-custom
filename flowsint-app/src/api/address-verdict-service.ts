import { fetchWithAuth } from './api'
import type { GraphNode } from '@/types'

/**
 * Address verdict: which reported address for a person is current,
 * how strongly the evidence supports it, and what would confirm it.
 *   GET /api/sketches/{id}/address-verdict?person_uuid=<uuid>
 * Omitting person_uuid lets the backend pick the primary subject.
 * Node identity on the wire is the durable uuid, as in pathfinding.
 */

export type AddressVerdictCategory =
  | 'verified_current'
  | 'latest_reported'
  | 'stale'
  | 'unverified_lead'
  | 'conflict'
  | 'no_data'

export interface AddressVerdict {
  category: AddressVerdictCategory
  address: string | null
  /** Admiralty Code grade, e.g. "B2" (source reliability + info credibility). */
  confidence_admiralty: string | null
  score: number | null
  rationale: string[]
  what_would_confirm: string[]
}

export interface AddressCandidateSource {
  source: string
  tier: string | number | null
  reported_date: string | null
  collected_at: string | null
  url: string | null
}

export interface AddressCandidate {
  address: string
  normalized: string | null
  category: AddressVerdictCategory
  score: number | null
  independent_sources: number
  source_tiers: (string | number)[]
  latest_reported_date: string | null
  is_current_flag: boolean
  stale_flag: boolean
  sources: AddressCandidateSource[]
}

export interface AddressVerdictResponse {
  sketch_id: string
  person_uuid: string | null
  person_label: string | null
  verdict: AddressVerdict
  candidates: AddressCandidate[]
  generated_at: string | null
}

export const addressVerdictService = {
  getAddressVerdict: async (
    sketchId: string,
    personUuid?: string | null
  ): Promise<AddressVerdictResponse> => {
    const params = new URLSearchParams()
    if (personUuid) params.set('person_uuid', personUuid)
    const query = params.toString()
    return fetchWithAuth(
      `/api/sketches/${sketchId}/address-verdict${query ? `?${query}` : ''}`,
      { method: 'GET' }
    )
  }
}

/** Badge label + colors per verdict category (also used for candidates). */
export interface VerdictCategoryMeta {
  label: string
  className: string
}

const CATEGORY_META: Record<AddressVerdictCategory, VerdictCategoryMeta> = {
  verified_current: {
    label: 'Verified current',
    className:
      'bg-green-500/15 text-green-600 dark:text-green-400 border-green-500/30'
  },
  latest_reported: {
    label: 'Latest reported',
    className: 'bg-blue-500/15 text-blue-600 dark:text-blue-400 border-blue-500/30'
  },
  stale: {
    label: 'Stale',
    className:
      'bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/30'
  },
  unverified_lead: {
    label: 'Unverified lead',
    className:
      'bg-yellow-500/15 text-yellow-600 dark:text-yellow-400 border-yellow-500/30'
  },
  conflict: {
    label: 'Conflict',
    className: 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/30'
  },
  no_data: {
    label: 'No data',
    className: 'bg-muted text-muted-foreground border-border'
  }
}

export const verdictCategoryMeta = (
  category: string | null | undefined
): VerdictCategoryMeta =>
  (category && CATEGORY_META[category as AddressVerdictCategory]) || {
    label: category ? category.split('_').join(' ') : 'Unknown',
    className: 'bg-muted text-muted-foreground border-border'
  }

/**
 * Backend scores are integers on a 0–100 scale (capped at 100);
 * render with the scale so a bare number is never misread.
 */
export const formatVerdictScore = (score: number | null | undefined): string => {
  if (score == null || Number.isNaN(score)) return '—'
  return `${Math.round(score)}/100`
}

/** ISO date/datetime -> YYYY-MM-DD; unparseable values pass through. */
export const formatVerdictDate = (value: string | null | undefined): string => {
  if (!value) return '—'
  // Only ISO dates are trimmed; free text (e.g. "circa 2024") passes
  // through rather than being parsed into a fabricated exact date.
  const iso = value.match(/^(\d{4}-\d{2}-\d{2})/)
  return iso ? iso[1] : value
}

export interface AddressVerdictPerson {
  uuid: string
  label: string
  role: string | null
  isPrimary: boolean
}

/**
 * People eligible for the verdict picker: Individual nodes with a
 * durable uuid, deduped, primary subject first, then by label.
 */
export const peopleFromNodes = (
  nodes: Pick<GraphNode, 'uuid' | 'nodeType' | 'nodeLabel' | 'nodeProperties'>[]
): AddressVerdictPerson[] => {
  const byUuid = new Map<string, AddressVerdictPerson>()
  for (const node of nodes) {
    if (!node.uuid || node.nodeType?.toLowerCase() !== 'individual') continue
    if (byUuid.has(node.uuid)) continue
    const role =
      typeof node.nodeProperties?.investigation_role === 'string'
        ? node.nodeProperties.investigation_role
        : null
    byUuid.set(node.uuid, {
      uuid: node.uuid,
      label: node.nodeLabel || node.uuid.slice(0, 8),
      role,
      isPrimary: role === 'primary_subject'
    })
  }
  return [...byUuid.values()].sort((a, b) =>
    a.isPrimary === b.isPrimary
      ? a.label.localeCompare(b.label)
      : a.isPrimary
        ? -1
        : 1
  )
}
