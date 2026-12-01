import { memo, useEffect, useMemo, useState } from 'react'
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
import { useCollectionStore, type EvidenceTargetType } from '@/stores/collection-store'
import { usePermissions } from '@/hooks/use-can'
import { FileText, Link2, Plus, Unlink } from 'lucide-react'

const SOURCE_TYPES = ['document', 'webpage', 'note', 'image', 'other'] as const

const formatDate = (iso: string): string => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString()
}

/**
 * Evidence linked to one graph object (node, relationship, or collection).
 * Records are created here and linked to the target; unlinking never
 * deletes the record or the target. There is no record-delete UI — that
 * matches the retention rule (evidence is never removed).
 */
export const EvidencePanel = memo(function EvidencePanel({
  targetType,
  targetUuid,
  targetLabel
}: {
  targetType: EvidenceTargetType
  targetUuid: string
  targetLabel: string
}) {
  const { canCreate, canEdit } = usePermissions()
  const saving = useCollectionStore((s) => s.saving)
  const evidenceByTarget = useCollectionStore((s) => s.evidenceByTarget)
  const evidenceRecords = useCollectionStore((s) => s.evidenceRecords)
  const loadEvidenceForTarget = useCollectionStore((s) => s.loadEvidenceForTarget)
  const createEvidence = useCollectionStore((s) => s.createEvidence)
  const linkEvidence = useCollectionStore((s) => s.linkEvidence)
  const unlinkEvidence = useCollectionStore((s) => s.unlinkEvidence)

  const [showForm, setShowForm] = useState(false)
  const [title, setTitle] = useState('')
  const [sourceType, setSourceType] = useState<string>('document')
  const [sourceUrl, setSourceUrl] = useState('')
  const [description, setDescription] = useState('')
  const [linkExistingId, setLinkExistingId] = useState('')
  const [loading, setLoading] = useState(false)

  const key = `${targetType}:${targetUuid}`
  const records = evidenceByTarget[key] ?? []

  useEffect(() => {
    if (!targetUuid) return
    setLoading(true)
    loadEvidenceForTarget(targetType, targetUuid).finally(() => setLoading(false))
  }, [targetType, targetUuid, loadEvidenceForTarget])

  const linkableRecords = useMemo(() => {
    const linked = new Set(records.map((r) => r.id))
    return evidenceRecords.filter((r) => !linked.has(r.id))
  }, [evidenceRecords, records])

  const handleCreateAndLink = async () => {
    const cleanTitle = title.trim()
    if (!cleanTitle) return
    try {
      const created = await createEvidence({
        title: cleanTitle,
        sourceType,
        sourceUrl: sourceUrl.trim() || null,
        description: description.trim() || null
      })
      await linkEvidence(created.id, targetType, targetUuid)
      setTitle('')
      setSourceUrl('')
      setDescription('')
      setShowForm(false)
      toast.success(`Evidence "${cleanTitle}" linked to ${targetLabel}.`)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to add evidence.')
    }
  }

  const handleLinkExisting = async () => {
    if (!linkExistingId) return
    try {
      await linkEvidence(linkExistingId, targetType, targetUuid)
      setLinkExistingId('')
      toast.success('Evidence linked.')
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to link evidence.')
    }
  }

  const handleUnlink = async (evidenceId: string, evidenceTitle: string) => {
    try {
      await unlinkEvidence(evidenceId, targetType, targetUuid)
      toast.success(`Unlinked "${evidenceTitle}". The record itself is kept.`)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to unlink evidence.')
    }
  }

  if (!targetUuid) {
    return (
      <p className="text-xs text-muted-foreground px-3 py-3">
        This item has no durable uuid, so evidence cannot be linked yet.
      </p>
    )
  }

  return (
    <div className="px-3 py-3 border-b border-border space-y-2.5">
      <div className="flex items-center gap-2">
        <FileText className="h-3.5 w-3.5 text-muted-foreground" />
        <span className="text-xs font-medium">Evidence ({records.length})</span>
        <span className="grow" />
        {canCreate && !showForm && (
          <Button size="sm" variant="ghost" className="h-6 text-xs" onClick={() => setShowForm(true)}>
            <Plus className="h-3 w-3 mr-1" /> Add
          </Button>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-muted-foreground">Loading evidence...</p>
      ) : records.length === 0 && !showForm ? (
        <p className="text-xs text-muted-foreground">
          No evidence linked to this {targetType} yet.
        </p>
      ) : (
        <div className="space-y-1.5">
          {records.map((record) => (
            <div
              key={record.id}
              className="group flex items-start gap-2 rounded-md border bg-muted/30 px-2.5 py-2"
            >
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium truncate">{record.title}</p>
                <div className="flex items-center gap-1.5 mt-0.5 flex-wrap">
                  {record.source_type && (
                    <Badge variant="outline" className="text-[9px] px-1 py-0">
                      {record.source_type}
                    </Badge>
                  )}
                  <span className="text-[10px] text-muted-foreground">
                    {formatDate(record.collected_at)}
                  </span>
                </div>
                {record.source_url && (
                  <a
                    href={record.source_url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-[11px] text-primary hover:underline truncate block"
                  >
                    <Link2 className="h-3 w-3 inline mr-0.5" />
                    {record.source_url}
                  </a>
                )}
                {record.description && (
                  <p className="text-[11px] text-muted-foreground mt-0.5 line-clamp-2">
                    {record.description}
                  </p>
                )}
              </div>
              {canEdit && (
                <button
                  className="h-5 w-5 shrink-0 flex items-center justify-center rounded hover:bg-muted text-muted-foreground opacity-0 group-hover:opacity-100"
                  title="Unlink (the record itself is kept)"
                  onClick={() => handleUnlink(record.id, record.title)}
                >
                  <Unlink className="h-3 w-3" />
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {showForm && (
        <div className="rounded-lg border bg-muted/30 p-2.5 space-y-2">
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Evidence title..."
            className="h-8 text-xs"
            autoFocus
          />
          <div className="grid grid-cols-2 gap-2">
            <Select value={sourceType} onValueChange={setSourceType}>
              <SelectTrigger className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SOURCE_TYPES.map((t) => (
                  <SelectItem key={t} value={t}>
                    {t}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              value={sourceUrl}
              onChange={(e) => setSourceUrl(e.target.value)}
              placeholder="Source URL (optional)"
              className="h-8 text-xs"
            />
          </div>
          <Textarea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Description (optional)"
            className="text-xs min-h-14"
          />
          <div className="flex gap-2">
            <Button
              size="sm"
              className="h-7 flex-1"
              onClick={handleCreateAndLink}
              disabled={!title.trim() || saving}
            >
              Create & link
            </Button>
            <Button size="sm" variant="outline" className="h-7" onClick={() => setShowForm(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {canCreate && linkableRecords.length > 0 && (
        <div className="flex gap-2">
          <Select value={linkExistingId || 'none'} onValueChange={(v) => setLinkExistingId(v === 'none' ? '' : v)}>
            <SelectTrigger className="h-7 text-xs flex-1">
              <SelectValue placeholder="Link an existing record..." />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">Link an existing record...</SelectItem>
              {linkableRecords.map((r) => (
                <SelectItem key={r.id} value={r.id}>
                  {r.title}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            size="sm"
            variant="outline"
            className="h-7"
            onClick={handleLinkExisting}
            disabled={!linkExistingId || saving}
          >
            Link
          </Button>
        </div>
      )}
    </div>
  )
})
