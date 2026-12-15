import { memo, useState } from 'react'
import { create } from 'zustand'
import { toast } from 'sonner'
import { Star, UserPlus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { investigationRecordsService } from '@/api/investigation-records-service'
import { useCollectionStore } from '@/stores/collection-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePermissions } from '@/hooks/use-can'
import type { GraphNode } from '@/types'

/**
 * One-click role promotion (review P2.7): "Promote to Primary POI" /
 * "Mark Family Member" from the node context menu and the hover card.
 *
 * Both entry points request a promotion through this store; the
 * single <RolePromotionDialog/> mounted in GraphMain confirms it.
 * Confirmation is explicit because designation enables enrichment
 * for that person. The write goes through designateSubject — the
 * same subject service behind set_investigation_role (PG record +
 * Neo4j mirror + audit event), so every promotion is audit-logged
 * server-side with the acting user.
 */

export type PromotableRole = 'primary_subject' | 'family_member'

export interface RolePromotionTarget {
  nodeUuid: string
  nodeLabel: string
  currentRole: string | null
  role: PromotableRole
}

interface RolePromotionState {
  target: RolePromotionTarget | null
  request: (target: RolePromotionTarget) => void
  close: () => void
}

export const useRolePromotionStore = create<RolePromotionState>((set) => ({
  target: null,
  request: (target) => set({ target }),
  close: () => set({ target: null })
}))

const ROLE_COPY: Record<
  PromotableRole,
  { action: string; title: string; consequence: string; done: string }
> = {
  primary_subject: {
    action: 'Promote to Primary POI',
    title: 'Promote to primary subject (POI)?',
    consequence:
      'This designates the person as a primary subject: enrichment is enabled and next steps will prioritize fully enriching them first.',
    done: 'Designated as primary subject — enrichment enabled.'
  },
  family_member: {
    action: 'Mark Family Member',
    title: 'Mark as family member?',
    consequence:
      'This designates the person as a family member: relatives are unrestricted and enrichment is enabled for them.',
    done: 'Designated as family member — enrichment enabled.'
  }
}

/** True when the node can be promoted (Individual with a durable uuid). */
export const canPromoteNode = (
  node: Pick<GraphNode, 'nodeType' | 'uuid'> | null | undefined
): boolean => !!node?.uuid && node.nodeType?.toLowerCase() === 'individual'

export const requestRolePromotion = (node: GraphNode, role: PromotableRole): void => {
  if (!canPromoteNode(node)) return
  const currentRole = node.nodeProperties?.investigation_role
  useRolePromotionStore.getState().request({
    nodeUuid: node.uuid!,
    nodeLabel: node.nodeLabel || node.id,
    currentRole: typeof currentRole === 'string' ? currentRole : null,
    role
  })
}

/**
 * The two promotion buttons. Rendered in the node context menu and
 * the hover card; hidden for non-Individuals, viewers, and the role
 * the node already holds.
 */
export const RolePromotionButtons = memo(function RolePromotionButtons({
  node,
  compact = false,
  onRequested
}: {
  node: GraphNode
  compact?: boolean
  onRequested?: () => void
}) {
  const { canEdit } = usePermissions()
  if (!canEdit || !canPromoteNode(node)) return null
  const currentRole = node.nodeProperties?.investigation_role
  const roles = (Object.keys(ROLE_COPY) as PromotableRole[]).filter(
    (role) => role !== currentRole
  )
  if (roles.length === 0) return null
  return (
    <div className="flex flex-wrap gap-1">
      {roles.map((role) => (
        <Button
          key={role}
          variant={role === 'primary_subject' ? 'default' : 'outline'}
          size="sm"
          className={compact ? 'h-6 text-[11px] px-1.5' : 'h-7 text-xs'}
          onClick={(e) => {
            e.stopPropagation()
            requestRolePromotion(node, role)
            onRequested?.()
          }}
        >
          {role === 'primary_subject' ? (
            <Star className="h-3 w-3 mr-1" />
          ) : (
            <UserPlus className="h-3 w-3 mr-1" />
          )}
          {ROLE_COPY[role].action}
        </Button>
      ))}
    </div>
  )
})

/** Audit-logged confirmation modal; mount once (GraphMain). */
export const RolePromotionDialog = memo(function RolePromotionDialog() {
  const target = useRolePromotionStore((s) => s.target)
  const close = useRolePromotionStore((s) => s.close)
  const sketchId = useCollectionStore((s) => s.sketchId)
  const refetchGraph = useGraphControls((s) => s.refetchGraph)
  const [busy, setBusy] = useState(false)

  const confirm = async () => {
    if (!target || !sketchId) return
    setBusy(true)
    try {
      const saved = await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: target.nodeUuid,
        role: target.role,
        notes: `Promoted via graph ${target.role === 'primary_subject' ? 'POI' : 'family'} action`
      })
      toast.success(
        saved.enrichment_allowed
          ? ROLE_COPY[target.role].done
          : `Role set to ${saved.role} — enrichment disabled.`
      )
      close()
      refetchGraph()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Designation failed.')
    } finally {
      setBusy(false)
    }
  }

  const copy = target ? ROLE_COPY[target.role] : null
  return (
    <Dialog open={!!target} onOpenChange={(open) => !open && close()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{copy?.title}</DialogTitle>
          <DialogDescription>
            {target && (
              <>
                <span className="font-medium text-foreground">{target.nodeLabel}</span>
                {target.currentRole
                  ? ` is currently ${target.currentRole.replace(/_/g, ' ')}. `
                  : ' has no investigation role yet. '}
                {copy?.consequence} The change is audit-logged with your account.
              </>
            )}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" size="sm" onClick={close} disabled={busy}>
            Cancel
          </Button>
          <Button size="sm" onClick={confirm} disabled={busy || !sketchId}>
            {busy ? 'Designating…' : copy?.action}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
})
