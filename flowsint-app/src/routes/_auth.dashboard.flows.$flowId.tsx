import { useState } from 'react'
import { createFileRoute } from '@tanstack/react-router'
import { History } from 'lucide-react'
import Editor from '@/components/flows/editor'
import Loader from '@/components/loader'
import { flowService } from '@/api/flow-service'
import { Button } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle
} from '@/components/ui/sheet'
import { FlowExecutionsList } from '@/components/flows/flow-executions-list'
import { FlowExecutionView } from '@/components/flows/flow-execution-view'
import type { FlowExecution } from '@/types'

export const Route = createFileRoute('/_auth/dashboard/flows/$flowId')({
  loader: async ({ params: { flowId } }) => {
    return {
      flow: await flowService.getById(flowId)
    }
  },
  component: FlowPage,
  pendingComponent: () => (
    <div className="h-full w-full flex items-center justify-center">
      <div className="flex flex-col items-center gap-4">
        <Loader />
        <p className="text-muted-foreground">Loading flow...</p>
      </div>
    </div>
  ),
  errorComponent: ({ error }) => (
    <div className="h-full w-full flex items-center justify-center">
      <div className="text-center">
        <h2 className="text-lg font-semibold text-destructive mb-2">Error loading flow</h2>
        <p className="text-muted-foreground">{error.message}</p>
      </div>
    </div>
  )
})

function FlowPage() {
  const { flow } = Route.useLoaderData()
  const [executionsOpen, setExecutionsOpen] = useState(false)
  const [selectedExecution, setSelectedExecution] = useState<FlowExecution | null>(null)

  return (
    <div className="relative h-full w-full">
      <Editor
        key={flow.id}
        flow={flow}
        initialNodes={flow?.flow_schema?.nodes}
        initialEdges={flow?.flow_schema?.edges}
      />

      <Button
        variant="outline"
        size="sm"
        className="absolute right-4 top-4 z-10 bg-background/90 shadow-sm backdrop-blur"
        onClick={() => setExecutionsOpen(true)}
      >
        <History className="mr-2 h-4 w-4" />
        Executions
      </Button>

      <Sheet open={executionsOpen} onOpenChange={setExecutionsOpen}>
        <SheetContent className="flex w-full flex-col overflow-y-auto sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>
              {selectedExecution
                ? `${flow.name} — execution`
                : `${flow.name} — executions`}
            </SheetTitle>
            <SheetDescription>
              {selectedExecution
                ? 'Per-step status, inputs, outputs, and graph changes for this run.'
                : 'Every run of this flow, newest first. Select one to inspect its steps.'}
            </SheetDescription>
          </SheetHeader>
          <div className="px-4 pb-6">
            {selectedExecution ? (
              <div className="space-y-4">
                <Button
                  variant="ghost"
                  size="sm"
                  className="px-2"
                  onClick={() => setSelectedExecution(null)}
                >
                  ← All executions
                </Button>
                <FlowExecutionView executionId={selectedExecution.id} />
              </div>
            ) : (
              <FlowExecutionsList flowId={flow.id} onSelectExecution={setSelectedExecution} />
            )}
          </div>
        </SheetContent>
      </Sheet>
    </div>
  )
}
