import { memo } from 'react'
import {
  AlertTriangle,
  ArrowUpRight,
  BadgeCheck,
  CalendarClock,
  GitBranch,
  History as HistoryIcon,
  Link2,
  Lock,
  Puzzle,
  ShieldAlert,
  ShieldCheck,
  Sparkles
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { useGraphStore } from '@/stores/graph-store'
import { useLayoutStore } from '@/stores/layout-store'
import { openPanel } from '../workspace/workspace-actions'
import type { PanelId } from '../workspace/panel-defs'
import type {
  CoverageSummary,
  EdgeProvenanceEntry,
  EvidenceRef,
  HistoryEvent,
  NodeProvenance,
  PropertyProvenance
} from '@/api/provenance-service'

/**
 * Provenance inspector sections (Evidence + History tabs).
 *
 * Evidence answers "where did each value come from"; History
 * answers "what has happened to this entity", led by a coverage
 * summary (sources checked vs unchecked) because coverage
 * provenance supports analyst confidence better than raw logs.
 */

export const formatDateTime = (value: string | null | undefined): string => {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit'
  })
}

export const formatProvValue = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(formatProvValue).join(', ')
  return JSON.stringify(value)
}

/** Open a workspace panel by id, falling back to the legacy tab store. */
export function openWorkspacePanel(id: string): void {
  try {
    openPanel(id as PanelId)
  } catch {
    const layout = useLayoutStore.getState()
    layout.openPanel()
    layout.setActiveTab(id)
  }
}

/** Select a node by durable uuid (provenance cross-links). */
export function useJumpToNode() {
  const nodes = useGraphStore((s) => s.nodes)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)
  return (uuid: string | null | undefined) => {
    if (!uuid) return
    const node = nodes.find((n) => n.uuid === uuid || n.id === uuid)
    if (node) setCurrentNodeId(node.id)
  }
}

/** Select an edge by durable uuid or element id. */
export function useJumpToEdge() {
  const edges = useGraphStore((s) => s.edges)
  const setCurrentEdgeId = useGraphStore((s) => s.setCurrentEdgeId)
  return (edge: EdgeProvenanceEntry) => {
    const found = edges.find(
      (e) => e.uuid === edge.edge_id || e.id === edge.element_id || e.id === edge.edge_id
    )
    if (found) setCurrentEdgeId(found.id)
  }
}

function SectionTitle({
  icon,
  children
}: {
  icon: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <div className="flex items-center gap-1.5 px-6 pt-4 pb-1.5">
      <span className="text-muted-foreground">{icon}</span>
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        {children}
      </span>
    </div>
  )
}

/** Compact provenance strip for the Details tab header area. */
export const ProvenanceSummaryStrip = memo(function ProvenanceSummaryStrip({
  prov
}: {
  prov: NodeProvenance
}) {
  const { node, created_by, grading, coverage } = prov
  return (
    <div className="px-6 pb-3 flex flex-wrap items-center gap-1.5">
      {node.investigation_role && (
        <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
          {node.investigation_role}
        </Badge>
      )}
      {created_by.enricher ? (
        <Badge variant="outline" className="text-[10px] px-1.5 py-0">
          via {created_by.enricher}
        </Badge>
      ) : created_by.basis === 'seed' ? (
        <Badge variant="outline" className="text-[10px] px-1.5 py-0">
          investigator seed
        </Badge>
      ) : null}
      {node.collected_at && (
        <span className="text-[11px] text-muted-foreground">
          collected {formatDateTime(node.collected_at)}
        </span>
      )}
      {grading.edge_grades.map((g) => (
        <Badge key={g.edge_id} variant="outline" className="text-[10px] px-1.5 py-0">
          {g.label ?? 'edge'} · {g.grade}
        </Badge>
      ))}
      {coverage.sources_unchecked_count > 0 && (
        <Badge variant="outline" className="text-[10px] px-1.5 py-0 text-amber-600 border-amber-300">
          {coverage.sources_unchecked_count} source(s) unchecked
        </Badge>
      )}
      {node.seeded_fields.length > 0 && (
        <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
          <Lock className="h-3 w-3" /> {node.seeded_fields.length} seeded field(s)
        </span>
      )}
    </div>
  )
})

/** "Created by" card with lineage parent + panel jumps. */
export const CreatedByCard = memo(function CreatedByCard({
  prov
}: {
  prov: NodeProvenance
}) {
  const jumpToNode = useJumpToNode()
  const { created_by } = prov
  return (
    <div className="px-6">
      <div className="rounded-lg border bg-card px-3 py-2.5 space-y-1.5">
        <div className="flex items-center gap-2 flex-wrap">
          <GitBranch className="h-3.5 w-3.5 text-muted-foreground" />
          <span className="text-xs font-medium">
            {created_by.enricher
              ? `Created by ${created_by.enricher}`
              : created_by.basis === 'seed'
                ? 'Seeded by investigator'
                : 'Origin not recorded'}
          </span>
          {created_by.basis && (
            <Badge variant="secondary" className="text-[9px] px-1 py-0">
              {created_by.basis}
            </Badge>
          )}
          {created_by.job_status && (
            <Badge variant="outline" className="text-[9px] px-1 py-0">
              job {created_by.job_status}
            </Badge>
          )}
        </div>
        <p className="text-[11px] text-muted-foreground">
          {created_by.at ? `Collected ${formatDateTime(created_by.at)}` : 'Collection time unknown'}
          {created_by.depth !== null && created_by.depth !== undefined
            ? ` · lineage depth ${created_by.depth}`
            : ''}
        </p>
        {created_by.parent && (
          <button
            onClick={() => jumpToNode(created_by.parent?.uuid)}
            className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline"
          >
            Derived from {created_by.parent.label ?? created_by.parent.uuid}
            <ArrowUpRight className="h-3 w-3" />
          </button>
        )}
        <div className="flex gap-1.5 pt-0.5">
          <Button
            size="sm"
            variant="outline"
            className="h-6 text-[11px] px-2"
            onClick={() => openWorkspacePanel('activity')}
          >
            Activity
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-6 text-[11px] px-2"
            onClick={() => openWorkspacePanel('enrichers')}
          >
            Enricher tree
          </Button>
        </div>
      </div>
    </div>
  )
})

/** Per-property provenance: every value with its sources. */
export const PropertyProvenanceList = memo(function PropertyProvenanceList({
  properties
}: {
  properties: PropertyProvenance[]
}) {
  const withObs = properties.filter((p) => p.observation_count > 0)
  const withoutObs = properties.filter((p) => p.observation_count === 0)
  return (
    <div>
      <SectionTitle icon={<Puzzle className="h-3.5 w-3.5" />}>
        Value provenance
      </SectionTitle>
      <div className="px-6 space-y-2.5 pb-2">
        {withObs.length === 0 && (
          <p className="text-[11px] text-muted-foreground">
            No source-attributed observations recorded for this entity yet.
          </p>
        )}
        {withObs.map((prop) => (
          <div key={prop.property} className="space-y-1">
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="text-xs font-medium">{prop.property}</span>
              {prop.seeded && (
                <span className="inline-flex items-center gap-0.5 text-[10px] text-muted-foreground">
                  <Lock className="h-3 w-3" /> seeded
                </span>
              )}
              {prop.conflict && (
                <Badge
                  variant="outline"
                  className="text-[9px] px-1 py-0 text-amber-600 border-amber-300"
                >
                  conflicting values
                </Badge>
              )}
              <span className="text-[11px] text-muted-foreground truncate">
                current: {formatProvValue(prop.current_value)}
              </span>
            </div>
            {prop.observations.map((obs, i) => (
              <div
                key={i}
                className="ml-2 border-l-2 border-muted pl-2.5 py-0.5 space-y-0.5"
              >
                <p className="text-[11px] leading-relaxed">
                  <span className="font-medium">{formatProvValue(obs.value)}</span>
                  {obs.seeded && (
                    <span className="text-muted-foreground"> (investigator)</span>
                  )}
                </p>
                <p className="text-[10px] text-muted-foreground flex flex-wrap gap-x-2">
                  <span>{obs.enricher ?? obs.source ?? 'unknown source'}</span>
                  {obs.source && obs.enricher && obs.source !== obs.enricher && (
                    <span>via {obs.source}</span>
                  )}
                  {obs.classification && <span>{obs.classification}</span>}
                  <span>{formatDateTime(obs.collected_at)}</span>
                  {obs.source_reported_at && (
                    <span>reported {formatDateTime(obs.source_reported_at)}</span>
                  )}
                </p>
              </div>
            ))}
          </div>
        ))}
        {withoutObs.length > 0 && (
          <p className="text-[11px] text-muted-foreground">
            {withoutObs.length} propert{withoutObs.length === 1 ? 'y' : 'ies'} without
            recorded observations: {withoutObs.map((p) => p.property).join(', ')}
          </p>
        )}
      </div>
    </div>
  )
})

/** Person-verification block from record Documents. */
export const IdentityVerificationBlock = memo(function IdentityVerificationBlock({
  verification
}: {
  verification: Record<string, unknown> | null
}) {
  if (!verification) return null
  const status = String(
    verification.status ?? verification.verdict ?? verification.result ?? ''
  )
  const verified = /verif|match|accept/i.test(status) && !/unverif|reject|fail/i.test(status)
  return (
    <div>
      <SectionTitle
        icon={
          verified ? (
            <ShieldCheck className="h-3.5 w-3.5" />
          ) : (
            <ShieldAlert className="h-3.5 w-3.5" />
          )
        }
      >
        Identity verification
      </SectionTitle>
      <div className="px-6 pb-2">
        <div
          className={cn(
            'rounded-lg border px-3 py-2 space-y-1',
            verified ? 'border-emerald-300 bg-emerald-50/50' : 'border-amber-300 bg-amber-50/50'
          )}
        >
          {status && <p className="text-xs font-medium">{status}</p>}
          {Object.entries(verification)
            .filter(([k]) => !['status', 'verdict', 'result'].includes(k))
            .slice(0, 8)
            .map(([k, v]) => (
              <p key={k} className="text-[11px] text-muted-foreground">
                <span className="font-medium text-foreground">{k}:</span>{' '}
                {formatProvValue(v)}
              </p>
            ))}
        </div>
      </div>
    </div>
  )
})

/** Enricher values that conflicted with investigator seed facts. */
export const SeedConflictsBlock = memo(function SeedConflictsBlock({
  conflicts
}: {
  conflicts: NodeProvenance['seed_conflicts']
}) {
  if (!conflicts || conflicts.length === 0) return null
  return (
    <div>
      <SectionTitle icon={<AlertTriangle className="h-3.5 w-3.5" />}>
        Seed conflicts
      </SectionTitle>
      <div className="px-6 pb-2 space-y-1.5">
        {conflicts.map((c, i) => (
          <div key={i} className="rounded-lg border border-amber-300 px-3 py-2">
            <p className="text-[11px]">
              <span className="font-medium">{c.field}</span>: seed{' '}
              <span className="font-medium">{c.seed_value}</span> kept;{' '}
              {c.source} reported {c.incoming_value}
            </p>
            <p className="text-[10px] text-muted-foreground">{formatDateTime(c.at)}</p>
          </div>
        ))}
      </div>
    </div>
  )
})

/** Masked identifiers kept for corroboration + later completions. */
export const PartialsBlock = memo(function PartialsBlock({
  partials
}: {
  partials: NodeProvenance['partials']
}) {
  const hasAny =
    partials.partial_phones.length > 0 ||
    partials.partial_emails.length > 0 ||
    partials.completed_partials.length > 0
  if (!hasAny) return null
  const renderList = (label: string, items: unknown[]) =>
    items.length > 0 ? (
      <div key={label}>
        <p className="text-[11px] font-medium">{label}</p>
        {items.map((item, i) => (
          <p key={i} className="text-[11px] text-muted-foreground">
            {formatProvValue(item)}
          </p>
        ))}
      </div>
    ) : null
  return (
    <div>
      <SectionTitle icon={<Puzzle className="h-3.5 w-3.5" />}>
        Partial identifiers
      </SectionTitle>
      <div className="px-6 pb-2 space-y-1.5">
        {renderList('Partial phones', partials.partial_phones)}
        {renderList('Partial emails', partials.partial_emails)}
        {renderList('Completed from partials', partials.completed_partials)}
      </div>
    </div>
  )
})

/** Incident edges with creating-job provenance + Admiralty grade. */
export const EdgeProvenanceList = memo(function EdgeProvenanceList({
  edges
}: {
  edges: EdgeProvenanceEntry[]
}) {
  const jumpToEdge = useJumpToEdge()
  if (edges.length === 0) return null
  return (
    <div>
      <SectionTitle icon={<Link2 className="h-3.5 w-3.5" />}>
        Relationship provenance
      </SectionTitle>
      <div className="px-6 pb-2 space-y-1.5">
        {edges.map((edge) => (
          <button
            key={edge.edge_id || edge.element_id}
            onClick={() => jumpToEdge(edge)}
            className="w-full text-left rounded-lg border bg-card px-3 py-2 hover:bg-muted/40 transition-colors"
          >
            <p className="text-[11px] font-medium truncate">
              {edge.source.label ?? '?'} —{edge.label ?? 'RELATED'}→{' '}
              {edge.target.label ?? '?'}
            </p>
            <p className="text-[10px] text-muted-foreground flex flex-wrap gap-x-2">
              {edge.created_by ? (
                <span>
                  by {edge.created_by.enricher} ({edge.created_by.basis})
                </span>
              ) : (
                <span>source: {edge.source_tag ?? 'investigator'}</span>
              )}
              {edge.collected_at && <span>{formatDateTime(edge.collected_at)}</span>}
              {edge.grade && <span>grade {edge.grade}</span>}
              {edge.classification && (
                <span>{edge.classification.verification_status}</span>
              )}
            </p>
          </button>
        ))}
      </div>
    </div>
  )
})

const LINK_TYPE_LABEL: Record<string, string> = {
  created_by_run: 'created by this run',
  updated_by_run: 'updated by this run',
  retrieval_target: 'run target'
}

/** Evidence records linked to the node/edge (source URLs, captures). */
export const EvidenceLinksList = memo(function EvidenceLinksList({
  evidence
}: {
  evidence: EvidenceRef[]
}) {
  if (evidence.length === 0) return null
  return (
    <div>
      <SectionTitle icon={<BadgeCheck className="h-3.5 w-3.5" />}>
        Linked evidence
      </SectionTitle>
      <div className="px-6 pb-2 space-y-1.5">
        {evidence.map((item) => {
          const urls =
            item.source_urls && item.source_urls.length > 0
              ? item.source_urls
              : item.source_url
                ? [item.source_url]
                : []
          return (
            <div key={item.id} className="rounded-lg border bg-card px-3 py-2">
              <p className="text-[11px] font-medium truncate">{item.title}</p>
              <p className="text-[10px] text-muted-foreground flex flex-wrap gap-x-2">
                {item.enrichment_job_id ? (
                  <span>
                    auto · {item.outcome?.enricher ?? 'enricher'} ·{' '}
                    {item.outcome?.status ?? 'recorded'}
                  </span>
                ) : (
                  item.source_type && <span>{item.source_type}</span>
                )}
                {item.link_type && (
                  <span>{LINK_TYPE_LABEL[item.link_type] ?? item.link_type}</span>
                )}
                <span>{formatDateTime(item.collected_at)}</span>
              </p>
              {urls.map((url) => (
                <a
                  key={url}
                  href={url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-[11px] text-primary hover:underline break-all block"
                >
                  {url}
                </a>
              ))}
              {item.description && (
                <p className="text-[11px] text-muted-foreground">{item.description}</p>
              )}
              {item.outcome?.error && (
                <p className="text-[11px] text-destructive">
                  Error: {item.outcome.error}
                </p>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
})

/** Coverage summary card leading the History tab. */
export const CoverageCard = memo(function CoverageCard({
  coverage
}: {
  coverage: CoverageSummary
}) {
  return (
    <div className="px-6 pt-3">
      <div className="rounded-lg border bg-card px-3 py-2.5 space-y-2">
        <div className="flex items-center gap-2">
          <CalendarClock className="h-3.5 w-3.5 text-muted-foreground" />
          <span className="text-xs font-medium">Coverage</span>
        </div>
        <div className="grid grid-cols-3 gap-2 text-center">
          <div>
            <p className="text-base font-semibold leading-none">
              {coverage.enrichers_run_count}
            </p>
            <p className="text-[10px] text-muted-foreground mt-1">enrichers run</p>
          </div>
          <div>
            <p className="text-base font-semibold leading-none">
              {coverage.sources_checked_count}
            </p>
            <p className="text-[10px] text-muted-foreground mt-1">sources checked</p>
          </div>
          <div>
            <p
              className={cn(
                'text-base font-semibold leading-none',
                coverage.sources_unchecked_count > 0 && 'text-amber-600'
              )}
            >
              {coverage.sources_unchecked_count}
            </p>
            <p className="text-[10px] text-muted-foreground mt-1">unchecked</p>
          </div>
        </div>
        {coverage.enrichers_run.length > 0 && (
          <p className="text-[11px] text-muted-foreground">
            {coverage.enrichers_run.join(', ')} · {coverage.runs} run(s)
            {coverage.incomplete_runs > 0
              ? ` · ${coverage.incomplete_runs} incomplete`
              : ''}
            {coverage.failed_runs > 0 ? ` · ${coverage.failed_runs} failed` : ''}
          </p>
        )}
        {coverage.sources_unchecked.length > 0 && (
          <p className="text-[11px] text-amber-700">
            Not yet checked: {coverage.sources_unchecked.join(', ')}
          </p>
        )}
        <p className="text-[11px] text-muted-foreground">
          {coverage.observations} observation(s)
          {coverage.last_run_at
            ? ` · last run ${formatDateTime(coverage.last_run_at)}`
            : ''}
          {coverage.last_reviewed_at
            ? ` · last reviewed ${formatDateTime(coverage.last_reviewed_at)}`
            : ' · not yet reviewed'}
        </p>
      </div>
    </div>
  )
})

const HISTORY_ICONS: Record<string, React.ReactNode> = {
  created: <Sparkles className="h-3 w-3" />,
  enrichment: <GitBranch className="h-3 w-3" />,
  ai_review: <Sparkles className="h-3 w-3" />,
  contradiction_review: <ShieldAlert className="h-3 w-3" />,
  merge: <GitBranch className="h-3 w-3" />,
  exclusion: <ShieldAlert className="h-3 w-3" />,
  role: <ShieldCheck className="h-3 w-3" />,
  classification: <BadgeCheck className="h-3 w-3" />
}

/** Chronological audit list for the History tab. */
export const HistoryList = memo(function HistoryList({
  events
}: {
  events: HistoryEvent[]
}) {
  return (
    <div>
      <SectionTitle icon={<HistoryIcon className="h-3.5 w-3.5" />}>
        History
      </SectionTitle>
      <div className="px-6 pb-4 space-y-0">
        {events.length === 0 && (
          <p className="text-[11px] text-muted-foreground">
            No recorded history for this entity yet.
          </p>
        )}
        {events.map((event, i) => (
          <div key={i} className="relative pl-5 pb-3">
            {i < events.length - 1 && (
              <span className="absolute left-[5px] top-3 bottom-0 w-px bg-border" />
            )}
            <span className="absolute left-0 top-0.5 text-muted-foreground">
              {HISTORY_ICONS[event.kind] ?? <HistoryIcon className="h-3 w-3" />}
            </span>
            <p className="text-[11px] font-medium leading-snug">{event.title}</p>
            <p className="text-[10px] text-muted-foreground flex flex-wrap gap-x-2">
              <span>{formatDateTime(event.at)}</span>
              {event.actor && <span>{event.actor}</span>}
              {event.status && <span>{event.status}</span>}
            </p>
            {event.detail && (
              <p className="text-[11px] text-muted-foreground leading-snug">
                {event.detail}
              </p>
            )}
            {event.job_id && (
              <button
                onClick={() => openWorkspacePanel('activity')}
                className="text-[10px] text-primary hover:underline"
              >
                View in Activity
              </button>
            )}
          </div>
        ))}
      </div>
    </div>
  )
})
