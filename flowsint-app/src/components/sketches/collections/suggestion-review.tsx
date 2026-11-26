import { memo, useMemo } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Check, X, Sparkles, ChevronDown } from 'lucide-react'
import { useGraphStore } from '@/stores/graph-store'
import type { CollectionSuggestion } from '@/api/collection-service'
import { cn } from '@/lib/utils'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { useState } from 'react'

const RULE_LABELS: Record<string, string> = {
  entity_type: 'Same entity type',
  shared_address: 'Shared address',
  family_name: 'Shared surname'
}

const ruleLabel = (ruleName: string): string => RULE_LABELS[ruleName] ?? ruleName

interface SuggestionReviewProps {
  suggestions: CollectionSuggestion[]
  onAccept: (suggestionId: string) => void
  onReject: (suggestionId: string) => void
  saving: boolean
}

const SuggestionCard = memo(
  ({
    suggestion,
    onAccept,
    onReject,
    saving
  }: {
    suggestion: CollectionSuggestion
    onAccept: (id: string) => void
    onReject: (id: string) => void
    saving: boolean
  }) => {
    const nodes = useGraphStore((s) => s.nodes)
    const edges = useGraphStore((s) => s.edges)

    const memberLabels = useMemo(() => {
      const nodeByUuid = new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid!, n]))
      const edgeByUuid = new Map(edges.filter((e) => e.uuid).map((e) => [e.uuid!, e]))
      return suggestion.member_uuids.map((m) => {
        if (m.member_type === 'node') {
          const node = nodeByUuid.get(m.member_id)
          return node ? node.nodeLabel : m.member_id.slice(0, 8)
        }
        const edge = edgeByUuid.get(m.member_id)
        return edge ? `↔ ${edge.label}` : m.member_id.slice(0, 8)
      })
    }, [nodes, edges, suggestion.member_uuids])

    const shown = memberLabels.slice(0, 4)
    const extra = memberLabels.length - shown.length

    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <p className="text-sm font-medium truncate">{suggestion.suggested_name}</p>
            <div className="flex items-center gap-1.5 mt-1 flex-wrap">
              <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                {ruleLabel(suggestion.rule_name)}
              </Badge>
              {suggestion.confidence_source && suggestion.confidence_credibility != null && (
                <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                  {suggestion.confidence_source}/{suggestion.confidence_credibility}
                </Badge>
              )}
            </div>
          </div>
        </div>
        <p className="text-xs text-muted-foreground leading-relaxed">
          {shown.join(', ')}
          {extra > 0 && ` +${extra} more`}
        </p>
        <div className="text-[11px] text-muted-foreground">
          {suggestion.member_uuids.length} member
          {suggestion.member_uuids.length === 1 ? '' : 's'} proposed
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            className="h-7 flex-1"
            disabled={saving}
            onClick={() => onAccept(suggestion.id)}
          >
            <Check className="h-3.5 w-3.5 mr-1" /> Accept
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-7 flex-1"
            disabled={saving}
            onClick={() => onReject(suggestion.id)}
          >
            <X className="h-3.5 w-3.5 mr-1" /> Reject
          </Button>
        </div>
      </div>
    )
  }
)
SuggestionCard.displayName = 'SuggestionCard'

export const SuggestionReview = memo(function SuggestionReview({
  suggestions,
  onAccept,
  onReject,
  saving
}: SuggestionReviewProps) {
  const [historyOpen, setHistoryOpen] = useState(false)
  const pending = suggestions.filter((s) => s.status === 'pending')
  const reviewed = suggestions.filter((s) => s.status !== 'pending')

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 px-1">
        <Sparkles className="h-3.5 w-3.5 text-muted-foreground" />
        <span className="text-xs font-medium text-muted-foreground">
          Suggestions {pending.length > 0 && `(${pending.length})`}
        </span>
      </div>
      {pending.length === 0 ? (
        <p className="text-xs text-muted-foreground px-1">
          No pending suggestions. Generate a new batch to find groupings.
        </p>
      ) : (
        pending.map((s) => (
          <SuggestionCard
            key={s.id}
            suggestion={s}
            onAccept={onAccept}
            onReject={onReject}
            saving={saving}
          />
        ))
      )}
      {reviewed.length > 0 && (
        <Collapsible open={historyOpen} onOpenChange={setHistoryOpen}>
          <CollapsibleTrigger asChild>
            <button className="flex items-center gap-1 w-full px-1 py-1 text-left text-xs text-muted-foreground hover:text-foreground transition-colors">
              <ChevronDown
                className={cn('h-3 w-3 transition-transform', historyOpen && 'rotate-180')}
              />
              Reviewed ({reviewed.length})
            </button>
          </CollapsibleTrigger>
          <CollapsibleContent className="space-y-1.5 pt-1">
            {reviewed.map((s) => (
              <div
                key={s.id}
                className="flex items-center justify-between gap-2 rounded-md border bg-muted/30 px-2.5 py-1.5"
              >
                <span className="text-xs truncate">{s.suggested_name}</span>
                <Badge
                  variant={s.status === 'accepted' ? 'default' : 'secondary'}
                  className="text-[10px] px-1.5 py-0 shrink-0"
                >
                  {s.status}
                </Badge>
              </div>
            ))}
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  )
})
