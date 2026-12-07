import { useCallback, useState, memo } from 'react'
import { Button } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
  SheetFooter,
  SheetTrigger
} from '@/components/ui/sheet'
import { Card, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { Input } from '@/components/ui/input'
import { useLaunchEnricher } from '@/hooks/use-launch-enricher'
import { useLaunchFlow } from '@/hooks/use-launch-flow'
import { formatDistanceToNow } from 'date-fns'
import { useQuery } from '@tanstack/react-query'
import { enricherService } from '@/api/enricher-service'
import {
  investigationRecordsService,
  type ExecutedEnricher
} from '@/api/investigation-records-service'
import { flowService } from '@/api/flow-service'
import { Link, useParams } from '@tanstack/react-router'
import { capitalizeFirstLetter } from '@/lib/utils'
import { Skeleton } from '@/components/ui/skeleton'
import { Search, FileCode2, Zap, PlusIcon, GitBranch, FileX, Sparkles, KeyRound, TriangleAlert } from 'lucide-react'
import { Enricher, EnricherRequiredKey, Flow } from '@/types'
import { Badge } from '@/components/ui/badge'

function RequiredKeyStatus({ keys }: { keys?: EnricherRequiredKey[] }) {
  if (!keys || keys.length === 0) return null
  return (
    <div className="flex flex-col gap-1.5 pl-7">
      {keys.map((key) =>
        key.configured ? (
          <div key={key.name} className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <KeyRound className="h-3 w-3" />
            <span>
              {key.provider} key configured ({key.source === 'vault' ? 'Vault' : 'Environment'})
            </span>
          </div>
        ) : key.required ? (
          <div key={key.name} className="flex items-center gap-2 text-xs">
            <Badge variant="outline" className="border-amber-500/50 text-amber-600 dark:text-amber-400">
              <TriangleAlert className="h-3 w-3 mr-1" />
              Needs {key.provider} key
            </Badge>
            <Link
              to="/dashboard/settings/vault"
              className="text-primary underline-offset-2 hover:underline"
              onClick={(e) => e.stopPropagation()}
            >
              Configure
            </Link>
          </div>
        ) : (
          <div key={key.name} className="flex items-center gap-2 text-xs text-muted-foreground">
            <KeyRound className="h-3 w-3" />
            <span>Optional {key.provider} key not configured — runs keyless where supported.</span>
            <Link
              to="/dashboard/settings/vault"
              className="text-primary underline-offset-2 hover:underline"
              onClick={(e) => e.stopPropagation()}
            >
              Configure
            </Link>
          </div>
        )
      )}
    </div>
  )
}
import { FlowExecutionDialog } from '@/components/flows/flow-execution-dialog'

const LaunchEnricherOrFlowPanel = memo(
  ({ values, type, children, disabled }: { values: string[]; type: string; children?: React.ReactNode, disabled?: boolean }) => {
    const { launchEnricher } = useLaunchEnricher()
    const { launchFlow } = useLaunchFlow()
    const { id: sketch_id } = useParams({ strict: false })
    const [isOpen, setIsOpen] = useState(false)
    const [selectedEnricher, setSelectedEnricher] = useState<Enricher | Flow | null>(null)
    const [activeTab, setActiveTab] = useState('enrichers')
    const [enrichersSearchQuery, setEnrichersSearchQuery] = useState('')
    const [flowsSearchQuery, setFlowsSearchQuery] = useState('')
    const [launchedExecution, setLaunchedExecution] = useState<{
      executionId: string
      flowName: string
    } | null>(null)

    const { data: enrichers, isLoading: isLoadingEnrichers } = useQuery({
      queryKey: ['enrichers', type],
      queryFn: () => enricherService.get(capitalizeFirstLetter(type))
    })

    // No-rerun rule: pairs with any execution record are
    // settled forever. Executed enrichers for the selected
    // node(s) render disabled with their last status/date.
    const { data: executedData } = useQuery({
      queryKey: ['executed-enrichers', sketch_id],
      queryFn: () =>
        investigationRecordsService.listExecutedEnrichers(sketch_id as string),
      enabled: !!sketch_id && isOpen
    })
    const executedByEnricher = new Map<string, ExecutedEnricher>()
    for (const row of executedData?.executed ?? []) {
      if (row.target_element_id && values.includes(row.target_element_id)) {
        executedByEnricher.set(row.enricher, row)
      }
    }

    const { data: flows, isLoading: isLoadingFlows } = useQuery({
      queryKey: ['flows', type],
      queryFn: () => flowService.get(capitalizeFirstLetter(type))
    })

    const filteredEnrichers =
      enrichers?.filter((enricher: Enricher) => {
        if (!enrichersSearchQuery.trim()) return true
        const query = enrichersSearchQuery.toLowerCase().trim()
        const matchesName = enricher.name?.toLowerCase().includes(query)
        const matchesDescription = enricher.description?.toLowerCase().includes(query)
        return matchesName || matchesDescription
      }) || []

    const filteredFlows =
      flows?.filter((enricher: Flow) => {
        if (!flowsSearchQuery.trim()) return true
        const query = flowsSearchQuery.toLowerCase().trim()
        const matchesName = enricher.name?.toLowerCase().includes(query)
        const matchesDescription = enricher.description?.toLowerCase().includes(query)
        return matchesName || matchesDescription
      }) || []

    const handleCloseModal = useCallback(() => {
      setIsOpen(false)
    }, [])

    const handleSelectEnricher = useCallback((enricher: Enricher | Flow) => {
      setSelectedEnricher(enricher)
    }, [])

    const handleLaunchPanel = useCallback(async () => {
      if (selectedEnricher) {
        // Check if it's an Enricher or Flow based on the active tab
        if (activeTab === 'enrichers') {
          // For enrichers, use name
          launchEnricher(values, (selectedEnricher as Enricher).name, sketch_id)
          handleCloseModal()
        } else {
          // For flows, use id; open the live execution view so
          // the investigator watches steps run.
          const flow = selectedEnricher as Flow
          const result = await launchFlow(values, flow.id, sketch_id)
          handleCloseModal()
          if (result?.execution_id) {
            setLaunchedExecution({
              executionId: result.execution_id,
              flowName: flow.name
            })
          }
        }
      }
    }, [selectedEnricher, activeTab, launchEnricher, launchFlow, values, sketch_id, handleCloseModal])

    if (disabled) return (
      <>{children}</>
    )
    return (
      <div>
        <Sheet open={isOpen} onOpenChange={setIsOpen}>
          <SheetTrigger disabled={disabled} asChild>
            <div>{children}</div>
          </SheetTrigger>
          <SheetContent className="sm:max-w-xl">
            <SheetHeader>
              <SheetTitle>Select an enricher</SheetTitle>
              <SheetDescription>Choose an enricher to launch from the list below.</SheetDescription>
            </SheetHeader>

            {/* Tabs */}
            <div className="px-4 py-2 border-b border-border">
              <Tabs value={activeTab} onValueChange={setActiveTab} className="w-full">
                <TabsList className="w-full">
                  <TabsTrigger
                    value="enrichers"
                    className="flex-1"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <Zap className="h-3 w-3 mr-1" />
                    Enrichers
                  </TabsTrigger>
                  <TabsTrigger
                    value="flows"
                    className="flex-1"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <FileCode2 className="h-3 w-3 mr-1" />
                    Flows
                  </TabsTrigger>
                </TabsList>
              </Tabs>
            </div>

            {/* Tab Content */}
            <Tabs value={activeTab} className="flex-1 flex flex-col min-h-0">
              {/* Enrichers Tab */}
              <TabsContent value="enrichers" className="flex-1 flex flex-col min-h-0 mt-0">
                {/* Enrichers Search */}
                <div className="px-4 py-2 border-b border-border">
                  <div className="relative">
                    <Search className="absolute left-2 top-1/2 transform -translate-y-1/2 h-3 w-3 text-muted-foreground" />
                    <Input
                      type="search"
                      placeholder="Search enrichers..."
                      value={enrichersSearchQuery}
                      onChange={(e) => setEnrichersSearchQuery(e.target.value)}
                      className="h-8 pl-7 text-sm"
                    />
                  </div>
                </div>

                {/* Enrichers List */}
                <div className="p-4 grow overflow-auto">
                  <RadioGroup
                    value={
                      selectedEnricher && 'name' in selectedEnricher
                        ? selectedEnricher.name
                        : undefined
                    }
                    className="space-y-3"
                  >
                    {isLoadingEnrichers ? (
                      // Skeleton loading state
                      Array.from({ length: 3 }).map((_, index) => (
                        <Card key={index} className="border py-1">
                          <CardHeader className="p-4">
                            <div className="flex flex-col space-y-4">
                              <div className="flex items-center gap-3">
                                <Skeleton className="h-4 w-4 rounded-full" />
                                <Skeleton className="h-5 w-32" />
                              </div>
                              <div className="pl-7 space-y-2">
                                <Skeleton className="h-4 w-full" />
                                <Skeleton className="h-4 w-3/4" />
                              </div>
                              <div className="flex flex-col space-y-1 pl-7">
                                <Skeleton className="h-3 w-24" />
                                <Skeleton className="h-3 w-20" />
                              </div>
                            </div>
                          </CardHeader>
                        </Card>
                      ))
                    ) : filteredEnrichers.length > 0 ? (
                      filteredEnrichers.map((enricher: Enricher) => {
                        const executedRow = executedByEnricher.get(enricher.name)
                        // Track J3: a re-eligible pair (new surname
                        // variant) is launchable again — the rerun
                        // searches the new surname.
                        const reeligible = !!executedRow?.reeligible_reason
                        const settledRow = reeligible ? undefined : executedRow
                        const executedDate = executedRow?.last_run_at
                          ? new Date(executedRow.last_run_at).toLocaleDateString()
                          : null
                        return (
                        <Card
                          key={enricher.name}
                          className={`border py-1 transition-all ${settledRow
                            ? 'opacity-60 cursor-not-allowed'
                            : 'cursor-pointer'
                            } ${selectedEnricher &&
                            'name' in selectedEnricher &&
                            selectedEnricher.name === enricher.name
                            ? 'border-primary bg-primary/5'
                            : settledRow
                              ? ''
                              : 'hover:border-primary/50'
                            }`}
                          title={
                            reeligible
                              ? `Available again — ${executedRow?.reeligible_reason}. The prior run searched the earlier surname set only.`
                              : settledRow
                                ? settledRow.retryable
                                  ? 'Already executed and failed — retry from Review/Activity. Executed pairs never re-run.'
                                  : 'Already executed — executed pairs never re-run (no-rerun rule).'
                                : undefined
                          }
                          onClick={() => {
                            if (!settledRow) handleSelectEnricher(enricher)
                          }}
                        >
                          <CardHeader className="p-4">
                            <div className="flex flex-col space-y-4">
                              <div className="flex items-center gap-3">
                                <RadioGroupItem
                                  value={enricher.name}
                                  id={enricher.name}
                                  disabled={!!settledRow}
                                />
                                <CardTitle className="text-base">{enricher.name}</CardTitle>
                                {reeligible ? (
                                  <Badge
                                    variant="outline"
                                    className="border-primary/50 text-primary"
                                  >
                                    {`Available — ${executedRow?.reeligible_reason}`}
                                  </Badge>
                                ) : executedRow && (
                                  <Badge
                                    variant="outline"
                                    className={
                                      executedRow.retryable
                                        ? 'border-destructive/50 text-destructive'
                                        : 'border-muted-foreground/40 text-muted-foreground'
                                    }
                                  >
                                    {executedRow.retryable
                                      ? `Failed${executedDate ? ` ${executedDate}` : ''} — retry from Review`
                                      : `Executed${executedDate ? ` ${executedDate}` : ''} · ${executedRow.last_status ?? 'recorded'}`}
                                  </Badge>
                                )}
                                {enricher.inherited_via && (
                                  <span
                                    className="inline-flex items-center rounded-full border border-primary/30 bg-primary/5 px-2 py-0.5 text-[11px] font-medium text-primary"
                                    title={`Inherited through the ${enricher.inherited_via} base type`}
                                  >
                                    via {enricher.inherited_via}
                                  </span>
                                )}
                              </div>

                              {enricher.description && (
                                <CardDescription className="text-sm pl-7">
                                  {enricher.description || 'No description available'}
                                </CardDescription>
                              )}

                              <RequiredKeyStatus keys={enricher.required_keys} />
                            </div>
                          </CardHeader>
                        </Card>
                        )
                      })
                    ) : (
                      <div className="p-8 text-center space-y-6">
                        <div className="flex justify-center">
                          <div className="p-4 rounded-full bg-muted/50">
                            {enrichersSearchQuery ? (
                              <FileX className="h-8 w-8 text-muted-foreground" />
                            ) : (
                              <FileCode2 className="h-8 w-8 text-muted-foreground" />
                            )}
                          </div>
                        </div>
                        <div className="space-y-2">
                          <h3 className="text-lg font-semibold">
                            {enrichersSearchQuery
                              ? 'No enrichers found'
                              : 'No enrichers available'}
                          </h3>
                          <p className="text-sm text-muted-foreground max-w-sm mx-auto">
                            {enrichersSearchQuery
                              ? 'Try adjusting your search terms or browse all available enrichers.'
                              : 'Enrichers are automated data processing tools that can enrich your investigation data.'}
                          </p>
                        </div>
                        {!enrichersSearchQuery && (
                          <div className="flex items-center justify-center gap-2 text-xs text-muted-foreground">
                            <Sparkles className="h-3 w-3" />
                            <span>Enrichers will appear here when available</span>
                          </div>
                        )}
                      </div>
                    )}
                  </RadioGroup>
                </div>
              </TabsContent>

              {/* Flows Tab */}
              <TabsContent value="flows" className="flex-1 flex flex-col min-h-0 mt-0">
                {/* Flows Search */}
                <div className="px-4 py-2 border-b border-border">
                  <div className="relative">
                    <Search className="absolute left-2 top-1/2 transform -translate-y-1/2 h-3 w-3 text-muted-foreground" />
                    <Input
                      type="search"
                      placeholder="Search flows..."
                      value={flowsSearchQuery}
                      onChange={(e) => setFlowsSearchQuery(e.target.value)}
                      className="h-8 pl-7 text-sm"
                    />
                  </div>
                </div>

                {/* Flows List */}
                <div className="p-4 grow overflow-auto">
                  <RadioGroup
                    value={
                      selectedEnricher && 'id' in selectedEnricher
                        ? selectedEnricher.id
                        : undefined
                    }
                    className="space-y-3"
                  >
                    {isLoadingFlows ? (
                      // Skeleton loading state
                      Array.from({ length: 3 }).map((_, index) => (
                        <Card key={index} className="border py-1">
                          <CardHeader className="p-4">
                            <div className="flex flex-col space-y-4">
                              <div className="flex items-center gap-3">
                                <Skeleton className="h-4 w-4 rounded-full" />
                                <Skeleton className="h-5 w-32" />
                              </div>
                              <div className="pl-7 space-y-2">
                                <Skeleton className="h-4 w-full" />
                                <Skeleton className="h-4 w-3/4" />
                              </div>
                              <div className="flex flex-col space-y-1 pl-7">
                                <Skeleton className="h-3 w-24" />
                                <Skeleton className="h-3 w-20" />
                              </div>
                            </div>
                          </CardHeader>
                        </Card>
                      ))
                    ) : filteredFlows.length > 0 ? (
                      filteredFlows.map((flow: Flow) => (
                        <Card
                          key={flow.id}
                          className={`cursor-pointer border py-1 transition-all ${selectedEnricher &&
                            'id' in selectedEnricher &&
                            selectedEnricher.id === flow.id
                            ? 'border-primary bg-primary/5'
                            : 'hover:border-primary/50'
                            }`}
                          onClick={() => handleSelectEnricher(flow)}
                        >
                          <CardHeader className="p-4">
                            <div className="flex flex-col space-y-4">
                              <div className="flex items-center gap-3">
                                <RadioGroupItem value={flow.id} id={flow.id} />
                                <CardTitle className="text-base">{flow.name}</CardTitle>
                              </div>

                              {flow.description && (
                                <CardDescription className="text-sm pl-7">
                                  {flow.description || 'No description available'}
                                </CardDescription>
                              )}

                              <div className="pl-7">
                                {(flow.effective_max_step_inputs ?? 200) > 0 ? (
                                  <span className="text-xs text-muted-foreground">
                                    Steps process up to{' '}
                                    {flow.effective_max_step_inputs ?? 200} inputs
                                    each
                                  </span>
                                ) : (
                                  <span className="text-xs font-medium text-amber-600 dark:text-amber-400">
                                    No per-step input cap — steps can fan out
                                    without limit
                                  </span>
                                )}
                              </div>

                              <div className="flex flex-col space-y-1 text-xs text-muted-foreground pl-7">
                                <div>
                                  Created{' '}
                                  {formatDistanceToNow(flow.created_at, { addSuffix: true })}
                                </div>
                                <div>
                                  Updated{' '}
                                  {formatDistanceToNow(flow.last_updated_at, { addSuffix: true })}
                                </div>
                              </div>
                            </div>
                          </CardHeader>
                        </Card>
                      ))
                    ) : (
                      <div className="p-8 text-center space-y-6">
                        <div className="flex justify-center">
                          <div className="p-4 rounded-full bg-muted/50">
                            {flowsSearchQuery ? (
                              <FileX className="h-8 w-8 text-muted-foreground" />
                            ) : (
                              <GitBranch className="h-8 w-8 text-muted-foreground" />
                            )}
                          </div>
                        </div>
                        <div className="space-y-2">
                          <h3 className="text-lg font-semibold">
                            {flowsSearchQuery ? 'No flows found' : 'No flows available'}
                          </h3>
                          <p className="text-sm text-muted-foreground max-w-sm mx-auto">
                            {flowsSearchQuery
                              ? 'Try adjusting your search terms or browse all available flows.'
                              : 'Flows are custom automation sequences that combine multiple transforms and data sources.'}
                          </p>
                        </div>
                        {!flowsSearchQuery && (
                          <div className="space-y-4">
                            <div className="flex items-center justify-center gap-2 text-xs text-muted-foreground">
                              <Zap className="h-3 w-3" />
                              <span>Create your first flow to get started</span>
                            </div>
                            <Link to="/dashboard/flows">
                              <Button className="gap-2">
                                <PlusIcon className="h-4 w-4" />
                                Create your first flow
                              </Button>
                            </Link>
                          </div>
                        )}
                      </div>
                    )}
                  </RadioGroup>
                </div>
              </TabsContent>
            </Tabs>

            <SheetFooter>
              <Button variant="outline" onClick={handleCloseModal} className="mr-2">
                Cancel
              </Button>
              <Button
                onClick={handleLaunchPanel}
                disabled={
                  !selectedEnricher ||
                  (activeTab === 'enrichers' &&
                    'name' in selectedEnricher &&
                    executedByEnricher.has(selectedEnricher.name) &&
                    !executedByEnricher.get(selectedEnricher.name)
                      ?.reeligible_reason)
                }
                className="bg-gradient-to-r from-primary to-primary/80 hover:from-primary/90 hover:to-primary"
              >
                Launch enricher
              </Button>
            </SheetFooter>
          </SheetContent>
        </Sheet>
        <FlowExecutionDialog
          executionId={launchedExecution?.executionId ?? null}
          flowName={launchedExecution?.flowName}
          onClose={() => setLaunchedExecution(null)}
        />
      </div>
    )
  }
)

export default LaunchEnricherOrFlowPanel
