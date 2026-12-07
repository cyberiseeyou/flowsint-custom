'use client'

import { useState } from 'react'
import { UserX } from 'lucide-react'
import { toast } from 'sonner'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { queryKeys } from '@/api/query-keys'
import { exclusionService } from '@/api/exclusion-service'

/**
 * "Wrong person — exclude" action for a person node.
 *
 * Records a wrong-person exclusion: the verification gate blocks
 * this fingerprint permanently and the candidate's fan-out is
 * soft-deleted (restorable by revoking the exclusion). Two-step
 * inline confirm with a reason, matching the destructive-action
 * pattern elsewhere in the panel.
 */
export function ExcludeWrongPersonButton({
  sketchId,
  nodeId,
  personLabel,
  onExcluded,
  compact = false
}: {
  sketchId: string
  nodeId: string
  personLabel: string
  onExcluded?: () => void
  compact?: boolean
}) {
  const [confirming, setConfirming] = useState(false)
  const [reason, setReason] = useState('')
  const queryClient = useQueryClient()

  const mutation = useMutation({
    mutationFn: () =>
      exclusionService.create(sketchId, {
        node_id: nodeId,
        reason: reason.trim() || `Wrong person — not the subject (${personLabel})`
      }),
    onSuccess: (result) => {
      toast.success(
        `Excluded ${personLabel}: ${result.deleted_node_count} node(s) ` +
          `soft-deleted; this fingerprint is now blocked.`
      )
      queryClient.invalidateQueries({
        queryKey: queryKeys.sketches.graph(sketchId, sketchId)
      })
      queryClient.invalidateQueries({
        queryKey: queryKeys.sketches.detail(sketchId)
      })
      setConfirming(false)
      onExcluded?.()
    },
    onError: (error: unknown) =>
      toast.error(
        error instanceof Error ? error.message : 'Failed to exclude candidate'
      )
  })

  if (!confirming) {
    return (
      <Button
        size="sm"
        variant="outline"
        className={
          compact
            ? 'h-7 text-xs text-destructive hover:text-destructive'
            : 'rounded-full h-8 gap-1.5 px-4 text-sm text-destructive hover:text-destructive'
        }
        onClick={() => setConfirming(true)}
      >
        <UserX className="size-3.5" strokeWidth={1.7} />
        {compact ? `Exclude ${personLabel}` : 'Wrong person — exclude'}
      </Button>
    )
  }

  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <Input
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder={`Why is ${personLabel} the wrong person?`}
        className="h-7 w-56 text-xs"
        autoFocus
      />
      <Button
        size="sm"
        variant="destructive"
        className="h-7 text-xs"
        disabled={mutation.isPending}
        onClick={() => mutation.mutate()}
      >
        {mutation.isPending ? 'Excluding…' : 'Exclude + remove fan-out'}
      </Button>
      <Button
        size="sm"
        variant="ghost"
        className="h-7 text-xs"
        disabled={mutation.isPending}
        onClick={() => setConfirming(false)}
      >
        Cancel
      </Button>
    </span>
  )
}
