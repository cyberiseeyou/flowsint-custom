import type { GraphNode } from '@/types'
import type { LocationPoint } from './map'

/**
 * Geospatial timeline slice (review P4.11): every address/imagery
 * node that can sit on the map, dated from its provenance
 * properties, filterable by a date window. Pure + unit-tested; the
 * panel owns slider state and rendering.
 */

const DATE_FIELDS = [
  'reported_at',
  'last_reported',
  'captured_at',
  'valid_from',
  'first_seen_at',
  'collected_at',
  'date'
] as const

/** First parseable date among the provenance fields, as epoch ms. */
export const nodeDateMs = (node: GraphNode): number | null => {
  const props = node.nodeProperties ?? {}
  for (const field of DATE_FIELDS) {
    const raw = props[field]
    if (typeof raw === 'string' && raw.trim()) {
      const ms = Date.parse(raw)
      if (!Number.isNaN(ms)) return ms
    } else if (typeof raw === 'number' && raw > 0) {
      // Epoch seconds vs milliseconds heuristic.
      return raw < 1e12 ? raw * 1000 : raw
    }
  }
  return null
}

const isMappable = (node: GraphNode): boolean => {
  const props = node.nodeProperties ?? {}
  const type = node.nodeType?.toLowerCase() ?? ''
  return (
    type === 'location' ||
    type === 'address' ||
    type === 'imagery' ||
    (props.latitude != null && props.longitude != null) ||
    typeof props.address === 'string'
  )
}

/**
 * All mappable nodes as LocationPoints with date + imagery attached.
 * `colorFor` resolves the display color per node type.
 */
export const extractLocationPoints = (
  nodes: GraphNode[],
  colorFor: (node: GraphNode) => string | null
): LocationPoint[] =>
  nodes.filter(isMappable).map((node) => {
    const props = node.nodeProperties ?? {}
    const dateMs = nodeDateMs(node)
    const imageUrl =
      node.nodeImage ||
      (typeof props.image_url === 'string' ? props.image_url : null) ||
      (typeof props.thumbnail_url === 'string' ? props.thumbnail_url : null)
    return {
      nodeId: node.id,
      lat: props.latitude != null ? Number(props.latitude) : undefined,
      lon: props.longitude != null ? Number(props.longitude) : undefined,
      address:
        [props.address, props.city, props.state, props.country].filter(Boolean).join(', ') ||
        '',
      label: props.nodeLabel || node.nodeLabel || props.address || '',
      nodeType: node.nodeType,
      color: colorFor(node),
      icon: node.nodeIcon,
      dateMs,
      dateLabel: dateMs != null ? new Date(dateMs).toISOString().slice(0, 10) : null,
      imageUrl
    }
  })

export interface DateExtent {
  minMs: number
  maxMs: number
  datedCount: number
  undatedCount: number
}

export const dateExtent = (points: LocationPoint[]): DateExtent | null => {
  const dated = points.filter((p) => p.dateMs != null)
  if (dated.length === 0) return null
  const times = dated.map((p) => p.dateMs!)
  return {
    minMs: Math.min(...times),
    maxMs: Math.max(...times),
    datedCount: dated.length,
    undatedCount: points.length - dated.length
  }
}

/**
 * Points inside [fromMs, toMs]; undated points included only when
 * `includeUndated` (they cannot be placed on the timeline honestly).
 */
export const filterByDateWindow = (
  points: LocationPoint[],
  fromMs: number,
  toMs: number,
  includeUndated: boolean
): LocationPoint[] =>
  points.filter((p) => {
    if (p.dateMs == null) return includeUndated
    return p.dateMs >= fromMs && p.dateMs <= toMs
  })
