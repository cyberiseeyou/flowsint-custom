import { memo, useCallback, useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { toast } from 'sonner'
import { ShieldCheck } from 'lucide-react'
import { useCollectionStore } from '@/stores/collection-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePermissions } from '@/hooks/use-can'
import {
  investigationRecordsService,
  type Observation,
  type PrimarySubject
} from '@/api/investigation-records-service'
import type { GraphNode } from '@/types'

const ROLES = [
  'primary_subject',
  'related_person',
  'associate',
  'witness',
  'organization_contact',
  'candidate_subject',
  'family_member',
  'secondary_subject'
] as const

/**
 * Investigation role + provenance for one Individual node.
 * The role designation writes the authoritative primary_subjects
 * record (mirrored to node properties for the enricher gate);
 * observations show the source-attributed values behind the node.
 */
export const InvestigationPanel = memo(function InvestigationPanel({
  node
}: {
  node: GraphNode
}) {
  const { canEdit } = usePermissions()
  const sketchId = useCollectionStore((s) => s.sketchId)
  const refetchGraph = useGraphControls((s) => s.refetchGraph)
  const [subject, setSubject] = useState<PrimarySubject | null>(null)
  const [observations, setObservations] = useState<Observation[]>([])
  const [role, setRole] = useState<string>('related_person')
  const [busy, setBusy] = useState(false)

  const nodeUuid = node.uuid ?? ''
  const props = (node.nodeProperties ?? {}) as Record<string, unknown>
  const currentRole =
    subject?.role ?? (typeof props.investigation_role === 'string' ? props.investigation_role : null)
  const enrichmentAllowed =
    subject?.enrichment_allowed ?? props.enrichment_allowed === true

  const load = useCallback(async () => {
    if (!sketchId || !nodeUuid) return
    try {
      const [subjects, obs] = await Promise.all([
        investigationRecordsService.listSubjects(sketchId),
        investigationRecordsService.listObservations(sketchId, nodeUuid)
      ])
      const mine = subjects.find((s) => s.node_uuid === nodeUuid) ?? null
      setSubject(mine)
      if (mine) setRole(mine.role)
      setObservations(obs)
    } catch {
      // Panel is supplementary; failures leave the last known state.
    }
  }, [sketchId, nodeUuid])

  useEffect(() => {
    load()
  }, [load])

  const designate = async () => {
    if (!sketchId || !nodeUuid) return
    setBusy(true)
    try {
      const saved = await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: nodeUuid,
        role
      })
      setSubject(saved)
      toast.success(
        saved.enrichment_allowed
          ? saved.role === 'family_member'
            ? 'Designated family member — enrichment enabled (relatives unrestricted).'
            : 'Designated primary subject — enrichment enabled.'
          : `Role set to ${saved.role} — enrichment disabled.`
      )
      refetchGraph()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Designation failed.')
    } finally {
      setBusy(false)
    }
  }

  if (!nodeUuid) return null

  return (
    <div className="px-3 py-3 border-b border-border space-y-3">
      <div className="flex items-center gap-2">
        <ShieldCheck className="h-3.5 w-3.5 text-muted-foreground" />
        <span className="text-xs font-medium">Investigation role</span>
        {currentRole && (
          <Badge variant={enrichmentAllowed ? 'default' : 'secondary'} className="text-[10px] px-1.5 py-0">
            {currentRole}
          </Badge>
        )}
        {enrichmentAllowed && (
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            enrichment allowed
          </Badge>
        )}
      </div>
      {subject?.designated_via && (
        <p className="text-[11px] text-muted-foreground">
          Designated via {subject.designated_via}
          {subject.updated_at ? ` · ${new Date(subject.updated_at).toLocaleDateString()}` : ''}
        </p>
      )}
      {canEdit && (
        <div className="flex items-center gap-2">
          <Select value={role} onValueChange={setRole}>
            <SelectTrigger className="h-8 text-xs flex-1">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ROLES.map((r) => (
                <SelectItem key={r} value={r}>
                  {r}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button size="sm" className="h-8 text-xs" disabled={busy} onClick={designate}>
            Designate
          </Button>
        </div>
      )}
      <div className="space-y-1">
        <p className="text-[11px] text-muted-foreground">
          Observations ({observations.length})
        </p>
        {observations.length === 0 && (
          <p className="text-[11px] text-muted-foreground">
            No source-attributed values recorded yet.
          </p>
        )}
        {observations.slice(0, 30).map((o) => (
          <div key={o.id} className="text-[11px] leading-relaxed flex gap-1.5 flex-wrap">
            <span className="font-medium">{o.property_name}</span>
            <span className="truncate">{o.value_text ?? ''}</span>
            <Badge variant="outline" className="text-[9px] px-1 py-0">
              {o.source}
            </Badge>
            <Badge variant="secondary" className="text-[9px] px-1 py-0">
              {o.classification}
            </Badge>
          </div>
        ))}
        {observations.length > 30 && (
          <p className="text-[11px] text-muted-foreground">
            +{observations.length - 30} more
          </p>
        )}
      </div>
    </div>
  )
})
