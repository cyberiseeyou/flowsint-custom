import type { GraphNode } from '@/types'
import type { RelationshipClassification } from '@/api/collection-service'

/**
 * Epistemic visuals (review P2.7 / E2–E3): how sure are we about an
 * edge, and what role does a person play in the investigation?
 *
 * Pure derivation + style decisions, unit-tested; the canvas
 * renderers only consume the result. Sources, in priority order:
 *  1. The relationship classification record (verification_status +
 *     Admiralty confidence_source/credibility), bulk-loaded by the
 *     collection store.
 *  2. Epistemic fields carried on the edge payload itself
 *     (verification_status / epistemic_status / inferred / disputed /
 *     false flags some enrichers stamp).
 * No signal at all => 'unknown', which renders exactly as before —
 * unclassified edges are not silently re-labelled unverified.
 */

export type EpistemicState =
  | 'verified'
  | 'corroborated'
  | 'reported'
  | 'unverified'
  | 'inferred'
  | 'disputed'
  | 'false'
  | 'unknown'

export interface EpistemicInfo {
  state: EpistemicState
  /** Admiralty grade, e.g. "B2"; null when either half is missing. */
  admiralty: string | null
  /** Dashed stroke for inferred/unverified/reported edges. */
  dashed: boolean
  /** Muted-red override for disputed/false edges; null = normal color. */
  strokeOverride: string | null
}

export const DISPUTED_STROKE = 'rgba(185, 28, 28, 0.55)'
export const FALSE_STROKE = 'rgba(185, 28, 28, 0.35)'

const DASHED_STATES: ReadonlySet<EpistemicState> = new Set([
  'reported',
  'unverified',
  'inferred'
])

const normalizeState = (raw: unknown): EpistemicState | null => {
  if (typeof raw !== 'string') return null
  const value = raw.trim().toLowerCase().replace(/[\s-]+/g, '_')
  switch (value) {
    case 'verified':
    case 'corroborated':
    case 'reported':
    case 'unverified':
    case 'inferred':
    case 'disputed':
    case 'false':
      return value
    case 'confirmed':
      return 'verified'
    case 'refuted':
    case 'debunked':
      return 'false'
    case 'possible':
    case 'candidate':
      return 'inferred'
    default:
      return null
  }
}

/** "B" + 2 => "B2"; either half missing/invalid => null. */
export const admiraltyGrade = (
  source: string | null | undefined,
  credibility: number | null | undefined
): string | null => {
  if (!source || credibility == null) return null
  const letter = source.trim().toUpperCase()
  if (!/^[A-F]$/.test(letter)) return null
  if (!Number.isInteger(credibility) || credibility < 1 || credibility > 6) return null
  return `${letter}${credibility}`
}

const infoFor = (state: EpistemicState, admiralty: string | null): EpistemicInfo => ({
  state,
  admiralty,
  dashed: DASHED_STATES.has(state),
  strokeOverride:
    state === 'disputed' ? DISPUTED_STROKE : state === 'false' ? FALSE_STROKE : null
})

/**
 * Derive the epistemic info for one edge. `edge` is the renderer's
 * link object (extra payload fields are read defensively).
 */
export const epistemicForEdge = (
  edge: Record<string, unknown> | null | undefined,
  classification?: RelationshipClassification | null
): EpistemicInfo => {
  if (classification) {
    const state = normalizeState(classification.verification_status) ?? 'unknown'
    return infoFor(
      state,
      admiraltyGrade(classification.confidence_source, classification.confidence_credibility)
    )
  }
  if (!edge) return infoFor('unknown', null)
  const props =
    edge.properties && typeof edge.properties === 'object'
      ? (edge.properties as Record<string, unknown>)
      : {}
  const pick = (key: string): unknown => edge[key] ?? props[key]

  let state =
    normalizeState(pick('verification_status')) ??
    normalizeState(pick('epistemic_status')) ??
    normalizeState(pick('epistemic_state'))
  if (!state) {
    if (pick('false') === true || pick('is_false') === true) state = 'false'
    else if (pick('disputed') === true) state = 'disputed'
    else if (pick('inferred') === true || pick('is_inferred') === true) state = 'inferred'
    else if (pick('verified') === true) state = 'verified'
  }
  const source = pick('confidence_source')
  const credibility = pick('confidence_credibility')
  return infoFor(
    state ?? 'unknown',
    admiraltyGrade(
      typeof source === 'string' ? source : null,
      typeof credibility === 'number' ? credibility : null
    )
  )
}

/**
 * Build the per-frame lookup the link renderer consumes: edge uuid ->
 * epistemic info, for every classified edge. Unclassified edges are
 * absent (renderer falls back to payload fields / unknown).
 */
export const buildEpistemicMap = (
  classifications: Record<string, RelationshipClassification>
): Map<string, EpistemicInfo> => {
  const map = new Map<string, EpistemicInfo>()
  Object.values(classifications).forEach((classification) => {
    if (classification.relationship_uuid) {
      map.set(classification.relationship_uuid, epistemicForEdge(null, classification))
    }
  })
  return map
}

// --- Investigation role badges (Individual nodes only) ---

export type RoleBadgeKind = 'POI' | 'FAM' | 'ASSOC'

export interface RoleBadge {
  kind: RoleBadgeKind
  /** Canvas fill for the badge pill. */
  fill: string
  /** Human label for tooltips/menus. */
  label: string
}

const ROLE_BADGES: Record<string, RoleBadge> = {
  primary_subject: { kind: 'POI', fill: 'rgba(220, 38, 38, 0.95)', label: 'Primary subject' },
  secondary_subject: { kind: 'POI', fill: 'rgba(234, 88, 12, 0.95)', label: 'Secondary subject' },
  candidate_subject: { kind: 'POI', fill: 'rgba(234, 88, 12, 0.75)', label: 'Candidate subject' },
  family_member: { kind: 'FAM', fill: 'rgba(22, 163, 74, 0.95)', label: 'Family member' },
  associate: { kind: 'ASSOC', fill: 'rgba(37, 99, 235, 0.9)', label: 'Associate' },
  related_person: { kind: 'ASSOC', fill: 'rgba(37, 99, 235, 0.75)', label: 'Related person' },
  witness: { kind: 'ASSOC', fill: 'rgba(37, 99, 235, 0.75)', label: 'Witness' },
  organization_contact: {
    kind: 'ASSOC',
    fill: 'rgba(37, 99, 235, 0.75)',
    label: 'Organization contact'
  }
}

/**
 * Role badge for a node, or null. Only Individual nodes carry
 * investigation roles; the role comes from the mirrored
 * `investigation_role` node property (authoritative record lives in
 * primary_subjects — see subject_service).
 */
export const roleBadgeForNode = (
  node: Pick<GraphNode, 'nodeType' | 'nodeProperties'> | null | undefined
): RoleBadge | null => {
  if (!node || node.nodeType?.toLowerCase() !== 'individual') return null
  const role = node.nodeProperties?.investigation_role
  if (typeof role !== 'string') return null
  return ROLE_BADGES[role] ?? null
}

/** Shared-collection bridge annotation set by the projection. */
export interface CollectionBridge {
  collectionIds: string[]
  collectionNames: string[]
}

export const collectionBridgeForNode = (
  node: Pick<GraphNode, 'nodeProperties'> | null | undefined
): CollectionBridge | null => {
  const bridge = node?.nodeProperties?.__collectionBridge
  if (!bridge || typeof bridge !== 'object') return null
  const ids = (bridge as CollectionBridge).collectionIds
  if (!Array.isArray(ids) || ids.length < 2) return null
  return bridge as CollectionBridge
}
