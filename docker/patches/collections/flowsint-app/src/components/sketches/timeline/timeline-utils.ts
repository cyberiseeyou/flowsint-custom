import type {
  SketchTimeline,
  TimelineEvent
} from '@/api/timeline-service'
import type { TemporalBrush } from '@/stores/graph-declutter-store'

/**
 * Pure timeline helpers: date scaling, brush math, active-set
 * computation, and dossier claim entity matching. Kept free of
 * React/store imports so vitest covers the coordination logic.
 */

export const parseDateMs = (iso: string): number => {
  const [year, month = '1', day = '1'] = iso.split('-')
  return Date.UTC(Number(year), Number(month) - 1, Number(day))
}

export const formatDateLabel = (iso: string): string => {
  const [year, month, day] = iso.split('-')
  if (!month) return year
  const monthName = new Date(Date.UTC(Number(year), Number(month) - 1, 1)).toLocaleString(
    'en-US',
    { month: 'short', timeZone: 'UTC' }
  )
  return day ? `${monthName} ${Number(day)}, ${year}` : `${monthName} ${year}`
}

export interface TimeScale {
  startMs: number
  endMs: number
  /** Position of a date as a 0..1 fraction of the scale. */
  fraction: (iso: string) => number
  /** Inverse: fraction -> ISO date (day precision). */
  dateAt: (fraction: number) => string
  /** Year tick positions for the axis. */
  yearTicks: { year: number; fraction: number }[]
}

export const buildTimeScale = (bounds: { start: string; end: string }): TimeScale => {
  let startMs = parseDateMs(bounds.start)
  let endMs = parseDateMs(bounds.end)
  if (endMs <= startMs) endMs = startMs + 24 * 60 * 60 * 1000
  // Pad by 2% so edge events are not clipped.
  const span = endMs - startMs
  startMs -= span * 0.02
  endMs += span * 0.02
  const fraction = (iso: string) =>
    Math.min(1, Math.max(0, (parseDateMs(iso) - startMs) / (endMs - startMs)))
  const dateAt = (f: number) => {
    const ms = startMs + Math.min(1, Math.max(0, f)) * (endMs - startMs)
    return new Date(ms).toISOString().slice(0, 10)
  }
  const yearTicks: { year: number; fraction: number }[] = []
  const firstYear = new Date(startMs).getUTCFullYear()
  const lastYear = new Date(endMs).getUTCFullYear()
  const step = lastYear - firstYear > 40 ? 10 : lastYear - firstYear > 15 ? 5 : 1
  for (let year = firstYear; year <= lastYear; year += step) {
    yearTicks.push({ year, fraction: fraction(`${year}-01-01`) })
  }
  return { startMs, endMs, fraction, dateAt, yearTicks }
}

export const overlapsWindow = (
  start: string,
  end: string,
  windowStart: string,
  windowEnd: string
): boolean => start <= windowEnd && end >= windowStart

/**
 * Compute the graph active sets for a brush window: nodes/edges
 * with activity intervals or events overlapping the window.
 * Primary subjects always stay lit as context anchors.
 */
export const computeTemporalBrush = (
  timeline: SketchTimeline,
  windowStart: string,
  windowEnd: string,
  graphEdges: { id: string; source: string; target: string }[]
): TemporalBrush => {
  const nodeIds = new Set<string>(timeline.primary_node_ids)
  const edgeIds = new Set<string>()

  timeline.activity.nodes.forEach((interval) => {
    if (overlapsWindow(interval.start, interval.end, windowStart, windowEnd)) {
      nodeIds.add(interval.node_id)
    }
  })
  timeline.activity.edges.forEach((interval) => {
    if (overlapsWindow(interval.start, interval.end, windowStart, windowEnd)) {
      edgeIds.add(interval.edge_id)
    }
  })
  timeline.events.forEach((event) => {
    if (!event.historical) return
    if (overlapsWindow(event.start, event.end, windowStart, windowEnd)) {
      event.entity_ids.forEach((id) => nodeIds.add(id))
      event.edge_ids.forEach((id) => edgeIds.add(id))
    }
  })

  const linkKeys = new Set<string>()
  graphEdges.forEach((edge) => {
    if (edgeIds.has(edge.id) || (nodeIds.has(edge.source) && nodeIds.has(edge.target))) {
      edgeIds.add(edge.id)
      linkKeys.add(`${edge.source}-${edge.target}`)
      linkKeys.add(`${edge.target}-${edge.source}`)
    }
  })

  return {
    start: windowStart,
    end: windowEnd,
    label: `${formatDateLabel(windowStart)} – ${formatDateLabel(windowEnd)}`,
    nodeIds: [...nodeIds],
    edgeIds: [...edgeIds],
    linkKeys: [...linkKeys]
  }
}

/** Events visible under the panel filters, chronological. */
export const visibleEvents = (
  timeline: SketchTimeline,
  includeRecords: boolean
): TimelineEvent[] =>
  timeline.events.filter((e) => includeRecords || e.historical)

/** Bounds for a set of events (null when empty). */
export const eventsBounds = (
  events: TimelineEvent[]
): { start: string; end: string } | null => {
  if (events.length === 0) return null
  return {
    start: events.reduce((min, e) => (e.start < min ? e.start : min), events[0].start),
    end: events.reduce((max, e) => (e.end > max ? e.end : max), events[0].end)
  }
}

// --- Dossier claim matching ---

export interface EntityNameIndex {
  /** Lowercased name/alias -> node id. Longest names win. */
  byName: { name: string; nodeId: string }[]
}

const nameVariants = (node: {
  nodeLabel: string
  nodeProperties?: Record<string, unknown> | null
}): string[] => {
  const props = node.nodeProperties ?? {}
  const names = new Set<string>()
  const add = (value: unknown) => {
    if (typeof value === 'string' && value.trim().length >= 3) {
      names.add(value.trim())
    }
  }
  add(node.nodeLabel)
  add(props.full_name)
  add(props.legal_name)
  add(props.preferred_name)
  add(props.name)
  add(props.title)
  const aliases = props.aliases
  if (Array.isArray(aliases)) aliases.forEach(add)
  // "Johnson, Farrah" court-party form -> "Farrah Johnson".
  ;[...names].forEach((name) => {
    const comma = name.match(/^([^,]+),\s*(.+)$/)
    if (comma) names.add(`${comma[2]} ${comma[1]}`)
  })
  return [...names]
}

export const buildEntityNameIndex = (
  nodes: { id: string; nodeLabel: string; nodeProperties?: Record<string, unknown> | null }[]
): EntityNameIndex => {
  const byName: { name: string; nodeId: string }[] = []
  nodes.forEach((node) => {
    nameVariants(node).forEach((name) =>
      byName.push({ name: name.toLowerCase(), nodeId: node.id })
    )
  })
  byName.sort((a, b) => b.name.length - a.name.length)
  return { byName }
}

const isWordChar = (ch: string): boolean => /[a-z0-9]/i.test(ch)

export interface EntityMentionRange {
  nodeId: string
  start: number
  end: number
}

/**
 * Find entity mention ranges in text (longest names win, word
 * boundaries required, overlaps resolved in favor of longer
 * names). Used by the dossier editor's clickable decorations.
 */
export const findEntityMentions = (
  text: string,
  index: EntityNameIndex
): EntityMentionRange[] => {
  const haystack = text.toLowerCase()
  const claimed: [number, number][] = []
  const ranges: EntityMentionRange[] = []
  index.byName.forEach(({ name, nodeId }) => {
    let from = 0
    while (from < haystack.length) {
      const at = haystack.indexOf(name, from)
      if (at === -1) break
      const end = at + name.length
      const beforeOk = at === 0 || !isWordChar(haystack[at - 1])
      const afterOk = end >= haystack.length || !isWordChar(haystack[end])
      const overlaps = claimed.some(([s, e]) => at < e && end > s)
      if (beforeOk && afterOk && !overlaps) {
        claimed.push([at, end])
        ranges.push({ nodeId, start: at, end })
      }
      from = at + 1
    }
  })
  return ranges.sort((a, b) => a.start - b.start)
}

/**
 * Match graph entities mentioned in a text block. Longest names
 * win; matches must sit on word boundaries so "Johnson" does not
 * fire inside "Johnsonville". Returns node ids in match order.
 */
export const matchEntitiesInText = (
  text: string,
  index: EntityNameIndex
): string[] => {
  const seen = new Set<string>()
  const out: string[] = []
  findEntityMentions(text, index).forEach(({ nodeId }) => {
    if (!seen.has(nodeId)) {
      seen.add(nodeId)
      out.push(nodeId)
    }
  })
  return out
}

/** A dossier claim extracted from tiptap content. */
export interface DossierClaim {
  id: string
  section: string
  text: string
  nodeIds: string[]
}

const nodeText = (node: any): string => {
  if (!node || typeof node !== 'object') return ''
  if (node.type === 'text') return String(node.text ?? '')
  if (node.type === 'mention') {
    return String(node.attrs?.nodeLabel ?? node.attrs?.label ?? '')
  }
  const content = Array.isArray(node.content) ? node.content : []
  return content.map(nodeText).join('')
}

const mentionIds = (node: any, out: string[]): void => {
  if (!node || typeof node !== 'object') return
  if (node.type === 'mention' && node.attrs?.nodeId) {
    out.push(String(node.attrs.nodeId))
  }
  const content = Array.isArray(node.content) ? node.content : []
  content.forEach((child: any) => mentionIds(child, out))
}

/**
 * Extract clickable claims from tiptap JSON: each paragraph or
 * list item with at least one matched graph entity becomes a
 * claim row, grouped under its nearest heading.
 */
export const extractDossierClaims = (
  doc: any,
  index: EntityNameIndex
): DossierClaim[] => {
  const claims: DossierClaim[] = []
  if (!doc || !Array.isArray(doc.content)) return claims
  let section = 'Document'
  const seen = new Set<string>()

  const addClaim = (block: any) => {
    const text = nodeText(block).replace(/\s+/g, ' ').trim()
    if (text.length < 8) return
    const mentions: string[] = []
    mentionIds(block, mentions)
    const matched = matchEntitiesInText(text, index)
    const nodeIds = [...new Set([...mentions, ...matched])]
    if (nodeIds.length === 0) return
    const key = `${section}|${text}`
    if (seen.has(key)) return
    seen.add(key)
    claims.push({
      id: `claim-${claims.length}`,
      section,
      text,
      nodeIds
    })
  }

  const walk = (block: any) => {
    if (!block || typeof block !== 'object') return
    if (block.type === 'heading') {
      section = nodeText(block).trim() || section
      return
    }
    if (block.type === 'paragraph') {
      addClaim(block)
      return
    }
    if (block.type === 'listItem') {
      addClaim(block)
      return
    }
    const content = Array.isArray(block.content) ? block.content : []
    content.forEach(walk)
  }
  doc.content.forEach(walk)
  return claims
}
