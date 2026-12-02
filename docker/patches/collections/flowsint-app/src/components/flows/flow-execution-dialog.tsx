import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { FlowExecutionView } from './flow-execution-view'

/**
 * Modal wrapper around the flow execution view. Used from the
 * launch dialog (right after a flow launches), the flows list,
 * the flow editor, and sketch Activity events.
 */
export function FlowExecutionDialog({
  executionId,
  flowName,
  onClose
}: {
  executionId: string | null
  flowName?: string
  onClose: () => void
}) {
  return (
    <Dialog open={Boolean(executionId)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[85vh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{flowName ? `${flowName} — execution` : 'Flow execution'}</DialogTitle>
          <DialogDescription>
            Per-step status, inputs, outputs, and graph changes. Each step also records an
            enrichment job, so its nodes appear in lineage like a manual launch.
          </DialogDescription>
        </DialogHeader>
        <ScrollArea className="flex-1 pr-3">
          {executionId && <FlowExecutionView executionId={executionId} />}
        </ScrollArea>
      </DialogContent>
    </Dialog>
  )
}
