import { createFileRoute } from '@tanstack/react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  ChevronDown,
  Clock,
  FileX,
  GitBranch,
  History,
  PlusIcon,
  Sprout
} from 'lucide-react'
import { useNavigate } from '@tanstack/react-router'
import { toast } from 'sonner'
import { SkeletonList } from '@/components/shared/skeleton-list'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { formatDistanceToNow } from 'date-fns'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import NewFlow from '@/components/flows/new-flow'
import { flowService } from '@/api/flow-service'
import { queryKeys } from '@/api/query-keys'
import ErrorState from '@/components/shared/error-state'
import { PageLayout } from '@/components/layout/page-layout'
import { ExecutionStatusBadge } from '@/components/flows/flow-execution-view'
import { FlowExecutionsList } from '@/components/flows/flow-executions-list'
import { FlowExecutionDialog } from '@/components/flows/flow-execution-dialog'
import { formatDurationMs } from '@/components/enrichers/enricher-badges'
import type { FlowExecution, FlowListItem } from '@/types'

export const Route = createFileRoute('/_auth/dashboard/flows/')({
  component: FlowPage
})

function FlowCard({
  flow,
  onOpenExecution
}: {
  flow: FlowListItem
  onOpenExecution: (execution: FlowExecution) => void
}) {
  const navigate = useNavigate()
  const [showRuns, setShowRuns] = useState(false)
  const last = flow.last_execution

  return (
    <Card className="group transition-all hover:border-primary/50 hover:shadow-md">
      <CardHeader
        className="cursor-pointer pb-2"
        onClick={() => navigate({ to: `/dashboard/flows/${flow.id}` })}
      >
        <div className="flex items-start justify-between gap-2">
          <CardTitle className="text-lg font-medium transition-colors group-hover:text-primary">
            {flow.name || '(Unnamed flow)'}
          </CardTitle>
          <GitBranch className="h-4 w-4 shrink-0 text-muted-foreground" />
        </div>
        <CardDescription className="line-clamp-2 mt-1">
          {flow.description || 'No description provided'}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {flow.input_type && <Badge variant="secondary">Input: {flow.input_type}</Badge>}
          {flow.step_count !== null && flow.step_count !== undefined && (
            <Badge variant="outline">
              {flow.step_count} step{flow.step_count === 1 ? '' : 's'}
            </Badge>
          )}
          {flow.effective_max_step_inputs !== null &&
            flow.effective_max_step_inputs !== undefined &&
            (flow.effective_max_step_inputs > 0 ? (
              <Badge variant="outline">
                Cap {flow.effective_max_step_inputs}/step
              </Badge>
            ) : (
              <Badge
                variant="outline"
                className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              >
                No input cap
              </Badge>
            ))}
          {flow.seeded && (
            <Badge
              variant="outline"
              className="border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
            >
              <Sprout className="mr-1 h-3 w-3" />
              Starter flow
            </Badge>
          )}
        </div>

        {last ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <ExecutionStatusBadge status={last.status} />
            <span>
              Last run{' '}
              {last.created_at
                ? formatDistanceToNow(new Date(last.created_at), { addSuffix: true })
                : ''}
              {last.duration_ms !== null ? ` · ${formatDurationMs(last.duration_ms)}` : ''}
              {last.summary ? ` · +${last.summary.created_nodes} nodes` : ''}
            </span>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">Never run yet</p>
        )}

        <div className="flex items-center justify-between">
          <div className="flex items-center text-xs text-muted-foreground">
            <Clock className="mr-1 h-3.5 w-3.5" />
            Updated{' '}
            {formatDistanceToNow(new Date(flow.last_updated_at || flow.created_at), {
              addSuffix: true
            })}
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-xs"
            onClick={(e) => {
              e.stopPropagation()
              setShowRuns((v) => !v)
            }}
          >
            <History className="mr-1 h-3.5 w-3.5" />
            Runs
            <ChevronDown
              className={`ml-1 h-3.5 w-3.5 transition-transform ${showRuns ? 'rotate-180' : ''}`}
            />
          </Button>
        </div>

        {showRuns && (
          <FlowExecutionsList flowId={flow.id} onSelectExecution={onOpenExecution} />
        )}
      </CardContent>
    </Card>
  )
}

function FlowPage() {
  const queryClient = useQueryClient()
  const [openExecution, setOpenExecution] = useState<FlowExecution | null>(null)
  const {
    data: flows,
    isLoading,
    error,
    refetch
  } = useQuery<FlowListItem[]>({
    queryKey: queryKeys.flows.list,
    queryFn: () => flowService.get()
  })

  const seedMutation = useMutation({
    mutationFn: () => flowService.seed(),
    onSuccess: (results: { name: string; action: string }[]) => {
      const created = results.filter((r) => r.action === 'created').length
      toast.success(
        created > 0
          ? `Added ${created} starter flow${created === 1 ? '' : 's'}`
          : 'Starter flows are already present'
      )
      queryClient.invalidateQueries({ queryKey: queryKeys.flows.list })
    },
    onError: () => toast.error('Could not seed starter flows')
  })

  const inputTypes = [
    ...new Set((flows ?? []).map((f) => f.input_type).filter((t): t is string => Boolean(t)))
  ].sort()
  const tabs = ['All', ...inputTypes, 'Uncategorized']
  const hasSeeded = (flows ?? []).some((f) => f.seeded)

  return (
    <PageLayout
      title="Flows"
      description="Flows are saved recipes for mechanical chains — fixed enricher sequences you run on sketch nodes when the next steps are obvious. Judgment-heavy investigation stays with you and the assistant; flows handle the repeatable sweeps."
      isLoading={isLoading}
      loadingComponent={
        <div className="p-2">
          <SkeletonList rowCount={6} mode="card" />
        </div>
      }
      error={error}
      errorComponent={
        <ErrorState
          title="Couldn't load flows"
          description="Something went wrong while fetching data. Please try again."
          error={error}
          onRetry={() => refetch()}
        />
      }
      actions={
        <div className="flex items-center gap-2">
          {!hasSeeded && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => seedMutation.mutate()}
              disabled={seedMutation.isPending}
            >
              <Sprout className="mr-2 h-4 w-4" />
              Add starter flows
            </Button>
          )}
          <NewFlow>
            <Button size="sm" data-tour-id="create-flow">
              <PlusIcon className="mr-2 h-4 w-4" />
              New flow
            </Button>
          </NewFlow>
        </div>
      }
    >
      <div style={{ containerType: 'inline-size' }}>
        {!flows?.length ? (
          <div className="flex flex-col items-center justify-center py-12 text-center">
            <div className="mb-4 rounded-full bg-muted/50 p-4">
              <FileX className="h-8 w-8 text-muted-foreground" />
            </div>
            <h3 className="mb-2 text-xl font-semibold">No flows yet</h3>
            <p className="mb-6 max-w-md text-muted-foreground">
              Flows are saved recipes for mechanical chains: pick an input type, chain
              enrichers whose outputs feed the next step, then run the recipe on sketch
              nodes whenever that sweep is called for. Start with the seeded Domain
              Recon, Email Recon, and Username Sweep recipes, or build your own.
            </p>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                onClick={() => seedMutation.mutate()}
                disabled={seedMutation.isPending}
              >
                <Sprout className="mr-2 h-4 w-4" />
                Add starter flows
              </Button>
              <NewFlow>
                <Button>
                  <PlusIcon className="mr-2 h-4 w-4" />
                  Create your first flow
                </Button>
              </NewFlow>
            </div>
          </div>
        ) : (
          <Tabs defaultValue="All" className="space-y-6">
            <TabsList className="hide-scrollbar h-auto w-full justify-start overflow-x-auto bg-muted/50 p-1">
              {tabs.map((tab) => (
                <TabsTrigger key={tab} value={tab} className="data-[state=active]:bg-background">
                  {tab}
                </TabsTrigger>
              ))}
            </TabsList>

            {tabs.map((tab) => (
              <TabsContent key={tab} value={tab} className="mt-0">
                <div
                  className="grid grid-cols-1 gap-6 cq-sm:grid-cols-2 cq-md:grid-cols-3 cq-lg:grid-cols-4"
                  data-tour-id="flow-list"
                >
                  {flows
                    .filter((flow) =>
                      tab === 'All'
                        ? true
                        : tab === 'Uncategorized'
                          ? !flow.input_type
                          : flow.input_type === tab
                    )
                    .map((flow) => (
                      <FlowCard key={flow.id} flow={flow} onOpenExecution={setOpenExecution} />
                    ))}
                </div>
              </TabsContent>
            ))}
          </Tabs>
        )}
      </div>

      <FlowExecutionDialog
        executionId={openExecution?.id ?? null}
        flowName={openExecution?.flow_name}
        onClose={() => setOpenExecution(null)}
      />
    </PageLayout>
  )
}
