import { memo, useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { toast } from 'sonner'
import { useCollectionStore, CLASSIFICATION_KINDS, VERIFICATION_STATUSES, ADMIRALTY_SOURCES, ADMIRALTY_CREDIBILITY, type ClassificationKind, type VerificationStatus } from '@/stores/collection-store'
import { usePermissions } from '@/hooks/use-can'
import type { GraphEdge } from '@/types'
import { Tag } from 'lucide-react'

const kindLabel = (kind: ClassificationKind): string =>
  kind.charAt(0).toUpperCase() + kind.slice(1)

/**
 * Classify the currently selected relationship (Advanced Collections).
 * One classification row per relationship uuid; saving again updates it
 * in place. Admiralty Code confidence (A–F × 1–6), verification status
 * kept separate. Setting "Verified" requires Owner/Admin — the option
 * is disabled otherwise and the API also enforces it (403).
 */
export const ClassificationPanel = memo(function ClassificationPanel({
  edge
}: {
  edge: GraphEdge
}) {
  const { canEdit, canManage, roleKnown } = usePermissions()
  const saving = useCollectionStore((s) => s.saving)
  const stored = useCollectionStore((s) => (edge.uuid ? s.classifications[edge.uuid] : undefined))
  const loadClassification = useCollectionStore((s) => s.loadClassification)
  const classifyEdge = useCollectionStore((s) => s.classifyEdge)

  const [classification, setClassification] = useState<ClassificationKind>('personal')
  const [customType, setCustomType] = useState('')
  const [label, setLabel] = useState(edge.label ?? '')
  const [verificationStatus, setVerificationStatus] =
    useState<VerificationStatus>('unverified')
  const [confidenceSource, setConfidenceSource] = useState('')
  const [confidenceCredibility, setConfidenceCredibility] = useState('')
  const [notes, setNotes] = useState('')
  const [validFrom, setValidFrom] = useState('')
  const [validUntil, setValidUntil] = useState('')
  const [loading, setLoading] = useState(false)
  const [loadedUuid, setLoadedUuid] = useState<string | null>(null)

  useEffect(() => {
    if (!edge.uuid) return
    if (loadedUuid === edge.uuid) return
    setLoadedUuid(edge.uuid)
    setLoading(true)
    loadClassification(edge.uuid)
      .catch(() => {
        // 404 handled inside the store (null); other errors surface below.
      })
      .finally(() => setLoading(false))
    setLabel(edge.label ?? '')
  }, [edge.uuid, edge.label, loadedUuid, loadClassification])

  const applyClassificationToForm = (row: {
    classification: ClassificationKind
    custom_type?: string | null
    label: string
    verification_status: VerificationStatus
    confidence_source?: string | null
    confidence_credibility?: number | null
    notes?: string | null
    valid_from?: string | null
    valid_until?: string | null
  }) => {
    setClassification(row.classification)
    setCustomType(row.custom_type ?? '')
    setLabel(row.label)
    setVerificationStatus(row.verification_status)
    setConfidenceSource(row.confidence_source ?? '')
    setConfidenceCredibility(
      row.confidence_credibility != null ? String(row.confidence_credibility) : ''
    )
    setNotes(row.notes ?? '')
    setValidFrom(row.valid_from ?? '')
    setValidUntil(row.valid_until ?? '')
  }

  useEffect(() => {
    if (!stored) return
    applyClassificationToForm(stored)
  }, [stored])

  const handleSave = async () => {
    if (!edge.uuid) {
      toast.error('This relationship has no durable uuid yet.')
      return
    }
    try {
      const saved = await classifyEdge({
        relationshipUuid: edge.uuid,
        label: label.trim() || edge.label,
        classification,
        customType: customType.trim() || null,
        verificationStatus,
        confidenceSource: confidenceSource || null,
        confidenceCredibility: confidenceCredibility ? Number(confidenceCredibility) : null,
        notes: notes.trim() || null,
        validFrom: validFrom || null,
        validUntil: validUntil || null
      })
      // Refresh the form from the saved row (the store re-reads the row
      // after the upsert): the displayed values must match what persisted,
      // not the pre-save draft.
      applyClassificationToForm(saved)
      toast.success('Classification saved.')
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to save classification.')
    }
  }

  if (!edge.uuid) {
    return (
      <p className="text-xs text-muted-foreground px-3 py-3">
        This relationship has no durable uuid, so it cannot be classified yet.
      </p>
    )
  }

  return (
    <div className="px-3 py-3 border-b border-border space-y-3">
      <div className="flex items-center gap-2">
        <Tag className="h-3.5 w-3.5 text-muted-foreground" />
        <span className="text-xs font-medium">Classification</span>
        {stored && (
          <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
            {kindLabel(stored.classification)}
          </Badge>
        )}
        {stored && (
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            {stored.verification_status}
          </Badge>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-muted-foreground">Loading classification...</p>
      ) : (
        <div className="space-y-2.5">
          <div className="grid grid-cols-2 gap-2">
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Kind</label>
              <Select
                value={classification}
                onValueChange={(v) => setClassification(v as ClassificationKind)}
                disabled={!canEdit}
              >
                <SelectTrigger className="h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CLASSIFICATION_KINDS.map((kind) => (
                    <SelectItem key={kind} value={kind}>
                      {kindLabel(kind)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Custom type</label>
              <Input
                value={customType}
                onChange={(e) => setCustomType(e.target.value)}
                placeholder="Optional"
                className="h-8 text-xs"
                disabled={!canEdit}
              />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-[11px] text-muted-foreground">Label</label>
            <Input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder={edge.label}
              className="h-8 text-xs"
              disabled={!canEdit}
            />
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Source (A–F)</label>
              <Select
                value={confidenceSource || 'none'}
                onValueChange={(v) => setConfidenceSource(v === 'none' ? '' : v)}
                disabled={!canEdit}
              >
                <SelectTrigger className="h-8 text-xs">
                  <SelectValue placeholder="—" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">—</SelectItem>
                  {ADMIRALTY_SOURCES.map((s) => (
                    <SelectItem key={s} value={s}>
                      {s}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Credibility (1–6)</label>
              <Select
                value={confidenceCredibility || 'none'}
                onValueChange={(v) => setConfidenceCredibility(v === 'none' ? '' : v)}
                disabled={!canEdit}
              >
                <SelectTrigger className="h-8 text-xs">
                  <SelectValue placeholder="—" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">—</SelectItem>
                  {ADMIRALTY_CREDIBILITY.map((n) => (
                    <SelectItem key={n} value={String(n)}>
                      {n}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Verification</label>
              <Select
                value={verificationStatus}
                onValueChange={(v) => setVerificationStatus(v as VerificationStatus)}
                disabled={!canEdit}
              >
                <SelectTrigger className="h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {VERIFICATION_STATUSES.map((status) => (
                    <SelectItem
                      key={status}
                      value={status}
                      disabled={status === 'verified' && !canManage}
                    >
                      {status}
                      {status === 'verified' && !canManage ? ' (Owner/Admin)' : ''}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Valid from</label>
              <Input
                type="date"
                value={validFrom}
                onChange={(e) => setValidFrom(e.target.value)}
                className="h-8 text-xs"
                disabled={!canEdit}
              />
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-muted-foreground">Valid until</label>
              <Input
                type="date"
                value={validUntil}
                onChange={(e) => setValidUntil(e.target.value)}
                className="h-8 text-xs"
                disabled={!canEdit}
              />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-[11px] text-muted-foreground">Notes</label>
            <Textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Why this classification? Cite the evidence."
              className="text-xs min-h-16"
              disabled={!canEdit}
            />
          </div>

          {canEdit && (
            <Button size="sm" className="h-7" onClick={handleSave} disabled={saving}>
              {stored ? 'Update classification' : 'Save classification'}
            </Button>
          )}
          {!canEdit && roleKnown && (
            <p className="text-[11px] text-muted-foreground">
              View-only: your role cannot classify relationships.
            </p>
          )}
          {!canEdit && !roleKnown && (
            <p className="text-[11px] text-muted-foreground">
              Loading permissions…
            </p>
          )}
        </div>
      )}
    </div>
  )
})
