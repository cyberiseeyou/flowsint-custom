import { memo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Check, EyeOff, Link2, MessageSquare, Share2, UserPlus } from 'lucide-react'
import { AgeBadge } from './triage-mode'
import { SectionTitle } from './review-shared'
import type {
  RelationshipSuggestion,
  SharedIdentifierItem
} from '@/api/investigation-records-service'

/** Suggestions sections: shared identifiers + relationship suggestions. */

const VERDICT_BADGE: Record<string, { label: string; className: string }> = {
  temporal_overlap: {
    label: 'Timelines overlap — review',
    className: 'bg-amber-500/15 text-amber-700 dark:text-amber-400 border-amber-500/40'
  },
  non_overlapping: {
    label: 'No overlap — reuse',
    className: 'bg-muted text-muted-foreground border-border'
  },
  temporal_unknown: {
    label: 'Timing unknown',
    className: 'bg-background text-muted-foreground border-border'
  }
}

export const SharedIdentifierCard = memo(
  ({
    item,
    busy,
    canEdit,
    onDismiss,
    onDiscuss,
    onPromote
  }: {
    item: SharedIdentifierItem
    busy: boolean
    canEdit: boolean
    onDismiss: (item: SharedIdentifierItem) => void
    onDiscuss: (item: SharedIdentifierItem) => void
    onPromote: (holderUuid: string, holderLabel: string) => void
  }) => {
    const badge = VERDICT_BADGE[item.verdict] ?? VERDICT_BADGE.temporal_unknown
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">
            {item.identifier.type} {item.identifier.label}
          </p>
          <Badge variant="outline" className={`text-[10px] px-1.5 py-0 shrink-0 ${badge.className}`}>
            {badge.label}
          </Badge>
          <AgeBadge firstSeenAt={item.first_seen_at ?? null} />
        </div>
        <div className="space-y-1">
          {item.holders.map((h) => (
            <div key={h.uuid} className="flex items-center gap-1.5 text-[11px] leading-relaxed">
              <span className="font-medium">{h.label}</span>
              <span className="text-muted-foreground">
                {h.role.replace('_', ' ')}
                {h.holder_kind ? ` · ${h.holder_kind} holder` : ''}
                {h.last_reported ? ` · reported ${h.last_reported}` : ''}
              </span>
              {canEdit &&
                h.temporal_relevance !== 'reference' &&
                h.role !== 'primary_subject' &&
                h.role !== 'family_member' && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-5 px-1.5 text-[10px] ml-auto"
                    disabled={busy}
                    onClick={() => onPromote(h.uuid, h.label)}
                  >
                    <UserPlus className="h-3 w-3 mr-0.5" /> Promote
                  </Button>
                )}
            </div>
          ))}
        </div>
        <p className="text-[11px] text-muted-foreground leading-relaxed">{item.evidence}</p>
        <p className="text-[11px] text-muted-foreground">
          Each person links to this {item.identifier.type.toLowerCase()} node — no direct
          person-to-person edge is proposed.
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onDiscuss(item)}
          >
            <MessageSquare className="h-3 w-3 mr-1" /> Discuss with AI
          </Button>
          {canEdit && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDismiss(item)}
            >
              <EyeOff className="h-3 w-3 mr-1" /> Ignore
            </Button>
          )}
        </div>
      </div>
    )
  }
)

const RELATIONSHIP_LABELS = [
  'ASSOCIATED_WITH',
  'RELATED_TO',
  'SPOUSE_OF',
  'SIBLING_OF',
  'PARENT_OF',
  'CHILD_OF',
  'ROOMMATE_OF'
]

export const RelationshipSuggestionCard = memo(
  ({
    suggestion,
    busy,
    canEdit,
    onAccept,
    onDismiss,
    onDiscuss
  }: {
    suggestion: RelationshipSuggestion
    busy: boolean
    canEdit: boolean
    onAccept: (suggestion: RelationshipSuggestion, label: string) => void
    onDismiss: (suggestion: RelationshipSuggestion) => void
    onDiscuss: (suggestion: RelationshipSuggestion) => void
  }) => {
    const [label, setLabel] = useState(suggestion.proposed_label)
    const [customLabel, setCustomLabel] = useState('')
    const effectiveLabel =
      label === 'CUSTOM'
        ? customLabel.trim().toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '')
        : label
    return (
      <div className="rounded-lg border bg-card p-3 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-medium leading-snug">
            {suggestion.node_a_label} ↔ {suggestion.node_b_label}
          </p>
          <AgeBadge firstSeenAt={suggestion.first_seen_at ?? null} />
        </div>
        {(suggestion.shared_identifiers?.length ?? 0) > 0 && (
          <p className="text-[11px] text-muted-foreground">
            Shared:{' '}
            {suggestion.shared_identifiers
              ?.map((i) => `${i.type.toLowerCase()} ${i.label}`)
              .join(', ')}
          </p>
        )}
        <p className="text-[11px] text-muted-foreground leading-relaxed">{suggestion.evidence}</p>
        {canEdit && (
          <div className="flex items-center gap-2">
            <label className="text-[11px] text-muted-foreground shrink-0">Relationship</label>
            <select
              className="h-7 text-xs rounded-md border bg-background px-1.5"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            >
              {RELATIONSHIP_LABELS.map((l) => (
                <option key={l} value={l}>
                  {l.replace(/_/g, ' ')}
                </option>
              ))}
              <option value="CUSTOM">Custom…</option>
            </select>
            {label === 'CUSTOM' && (
              <input
                className="h-7 text-xs rounded-md border bg-background px-1.5 flex-1 min-w-0"
                placeholder="e.g. EMPLOYED_BY"
                value={customLabel}
                onChange={(e) => setCustomLabel(e.target.value)}
              />
            )}
          </div>
        )}
        <div className="flex flex-wrap gap-2 pt-1">
          {canEdit && (
            <Button
              size="sm"
              className="h-7 text-xs"
              disabled={busy || !effectiveLabel}
              onClick={() => onAccept(suggestion, effectiveLabel)}
            >
              <Check className="h-3 w-3 mr-1" /> Accept as reported
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onDiscuss(suggestion)}
          >
            <MessageSquare className="h-3 w-3 mr-1" /> Discuss with AI
          </Button>
          {canEdit && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onDismiss(suggestion)}
            >
              <EyeOff className="h-3 w-3 mr-1" /> Ignore
            </Button>
          )}
        </div>
      </div>
    )
  }
)

export const SuggestionsSection = memo(function SuggestionsSection({
  sharedIdentifiers,
  relationshipSuggestions,
  busy,
  canEdit,
  focusedKey,
  onDismissShared,
  onDiscussShared,
  onPromoteHolder,
  onAcceptRelationship,
  onDismissRelationship,
  onDiscussRelationship
}: {
  sharedIdentifiers: SharedIdentifierItem[]
  relationshipSuggestions: RelationshipSuggestion[]
  busy: boolean
  canEdit: boolean
  focusedKey: string | null
  onDismissShared: (item: SharedIdentifierItem) => void
  onDiscussShared: (item: SharedIdentifierItem) => void
  onPromoteHolder: (holderUuid: string, holderLabel: string) => void
  onAcceptRelationship: (s: RelationshipSuggestion, label: string) => void
  onDismissRelationship: (s: RelationshipSuggestion) => void
  onDiscussRelationship: (s: RelationshipSuggestion) => void
}) {
  const ring = (key: string) =>
    focusedKey === key ? 'rounded-lg ring-2 ring-primary' : undefined
  return (
    <>
      <SectionTitle
        icon={<Share2 className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Shared identifiers"
        count={sharedIdentifiers.length}
      />
      {sharedIdentifiers.map((item) => (
        <div key={item.key} id={`review-item-shared:${item.key}`} className={ring(`shared:${item.key}`)}>
          <SharedIdentifierCard
            item={item}
            busy={busy}
            canEdit={canEdit}
            onDismiss={onDismissShared}
            onDiscuss={onDiscussShared}
            onPromote={onPromoteHolder}
          />
        </div>
      ))}
      {sharedIdentifiers.length === 0 && (
        <p className="text-[11px] text-muted-foreground">
          No phones, emails, or usernames are shared between people.
        </p>
      )}

      <SectionTitle
        icon={<Link2 className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Relationship suggestions"
        count={relationshipSuggestions.length}
      />
      {relationshipSuggestions.map((s) => (
        <div
          key={s.key}
          id={`review-item-relationship:${s.key}`}
          className={ring(`relationship:${s.key}`)}
        >
          <RelationshipSuggestionCard
            suggestion={s}
            busy={busy}
            canEdit={canEdit}
            onAccept={onAcceptRelationship}
            onDismiss={onDismissRelationship}
            onDiscuss={onDiscussRelationship}
          />
        </div>
      ))}
      {relationshipSuggestions.length === 0 && (
        <p className="text-[11px] text-muted-foreground">
          No co-residence suggestions. Shared phones and emails appear under Shared
          identifiers — they never become direct edges.
        </p>
      )}
    </>
  )
})
