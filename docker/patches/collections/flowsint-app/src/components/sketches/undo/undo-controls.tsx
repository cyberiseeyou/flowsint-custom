import { useCallback, useEffect } from 'react'
import { useParams } from '@tanstack/react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Redo2, Undo2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger
} from '@/components/ui/tooltip'
import { useGraphControls } from '@/stores/graph-controls-store'
import { isMac } from '@/lib/utils'
import { SHORTCUTS, matchesShortcut } from '@/lib/keyboard-shortcuts'
import { undoService, type UndoStack } from '@/api/undo-service'

/**
 * Undo/redo for graph edits (Ctrl+Z / Ctrl+Shift+Z).
 *
 * The stack lives server-side (per sketch); this hook reads it,
 * runs undo/redo, refreshes the graph, and surfaces the undone
 * action's label. Keyboard handling ignores editable targets so
 * text fields keep their native undo.
 */

const isEditableTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  const tag = target.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
}

export function useUndoActions(sketchId: string | undefined) {
  const queryClient = useQueryClient()
  const refetchGraph = useGraphControls((s) => s.refetchGraph)
  const { investigationId } = useParams({ strict: false }) as {
    investigationId?: string
  }

  const stackQuery = useQuery({
    queryKey: ['undo-stack', sketchId],
    queryFn: () => undoService.getStack(sketchId as string),
    enabled: !!sketchId,
    refetchInterval: 5000,
    refetchOnWindowFocus: true
  })

  const refreshAfterUndo = useCallback(() => {
    if (!sketchId) return
    queryClient.invalidateQueries({ queryKey: ['undo-stack', sketchId] })
    queryClient.invalidateQueries({ queryKey: ['provenance', sketchId] })
    queryClient.invalidateQueries({ queryKey: ['provenance-edge', sketchId] })
    if (investigationId) {
      queryClient.invalidateQueries({
        queryKey: ['investigations', investigationId, 'graph', sketchId, 'data']
      })
    }
    refetchGraph()
  }, [sketchId, investigationId, queryClient, refetchGraph])

  const undoMutation = useMutation({
    mutationFn: () => undoService.undo(sketchId as string),
    onSuccess: (result) => {
      refreshAfterUndo()
      toast.success(`Undone: ${result.action.label}`, {
        action: {
          label: 'Redo',
          onClick: () => redoMutation.mutate()
        }
      })
    },
    onError: (error: Error) => toast.error(error.message || 'Nothing to undo')
  })

  const redoMutation = useMutation({
    mutationFn: () => undoService.redo(sketchId as string),
    onSuccess: (result) => {
      refreshAfterUndo()
      toast.success(`Redone: ${result.action.label}`, {
        action: {
          label: 'Undo',
          onClick: () => undoMutation.mutate()
        }
      })
    },
    onError: (error: Error) => toast.error(error.message || 'Nothing to redo')
  })

  const doUndo = useCallback(() => {
    if (sketchId && !undoMutation.isPending) undoMutation.mutate()
  }, [sketchId, undoMutation])

  const doRedo = useCallback(() => {
    if (sketchId && !redoMutation.isPending) redoMutation.mutate()
  }, [sketchId, redoMutation])

  return {
    stack: stackQuery.data as UndoStack | undefined,
    doUndo,
    doRedo,
    pending: undoMutation.isPending || redoMutation.isPending
  }
}

/** Ctrl/Cmd+Z undo, Ctrl/Cmd+Shift+Z or Ctrl+Y redo (sketch scope). */
export function useUndoKeyboard(sketchId: string | undefined) {
  const { doUndo, doRedo } = useUndoActions(sketchId)

  useEffect(() => {
    if (!sketchId) return
    const handler = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) return
      if (matchesShortcut(event, SHORTCUTS.undo.spec, isMac)) {
        event.preventDefault()
        doUndo()
      } else if (
        matchesShortcut(event, SHORTCUTS.redo.spec, isMac) ||
        matchesShortcut(event, SHORTCUTS.redoAlternate.spec, isMac)
      ) {
        event.preventDefault()
        doRedo()
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [sketchId, doUndo, doRedo])
}

/** Toolbar undo/redo buttons labeled with the pending action. */
export function UndoControls() {
  const { id: sketchId } = useParams({ strict: false }) as { id?: string }
  const { stack, doUndo, doRedo, pending } = useUndoActions(sketchId)
  useUndoKeyboard(sketchId)

  if (!sketchId) return null

  return (
    <TooltipProvider delayDuration={300}>
      <div className="flex items-center gap-0.5">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              disabled={!stack?.undo || pending}
              onClick={doUndo}
              aria-label="Undo"
            >
              <Undo2 className="size-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            {stack?.undo
              ? `Undo: ${stack.undo.label} (Ctrl+Z)`
              : 'Nothing to undo'}
          </TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              disabled={!stack?.redo || pending}
              onClick={doRedo}
              aria-label="Redo"
            >
              <Redo2 className="size-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            {stack?.redo
              ? `Redo: ${stack.redo.label} (Ctrl+Shift+Z)`
              : 'Nothing to redo'}
          </TooltipContent>
        </Tooltip>
      </div>
    </TooltipProvider>
  )
}
