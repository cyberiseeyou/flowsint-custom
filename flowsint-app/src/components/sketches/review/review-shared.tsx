import type React from 'react'
import { Badge } from '@/components/ui/badge'
import type { Contradiction, IdentifierEvidence } from '@/api/investigation-records-service'

/** Shared bits for the review sections (split from review-panel). */

export const identifierText = (entry: IdentifierEvidence): string => {
  if (entry.shared && entry.shared.length > 0) {
    return `${entry.field}: ${entry.shared.map(String).join(', ')}`
  }
  return `${entry.field}: ${String(entry.a ?? '?')} vs ${String(entry.b ?? '?')}`
}

export const SectionTitle = ({
  icon,
  title,
  count,
  id,
  action
}: {
  icon: React.ReactNode
  title: string
  count: number
  id?: string
  action?: React.ReactNode
}) => (
  <div id={id} className="flex items-center gap-1.5 pt-3 pb-1 scroll-mt-2">
    {icon}
    <span className="text-xs font-medium">{title}</span>
    <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
      {count}
    </Badge>
    {action && <span className="ml-auto">{action}</span>}
  </div>
)

export const contradictionKey = (c: Contradiction): string | null =>
  c.key ??
  (c.kind === 'conflicting_values'
    ? c.node_uuid && c.property
      ? `conflicting_values:${c.node_uuid}:${c.property}`
      : null
    : c.node_a_uuid && c.node_b_uuid
      ? `identity_conflict:${c.node_a_uuid}:${c.node_b_uuid}`
      : null)
