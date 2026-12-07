import { useFlowStore } from '@/stores/flow-store'
import { DialogHeader, DialogFooter, Dialog, DialogContent, DialogTitle } from '../ui/dialog'
import { Button } from '../ui/button'
import { useCallback, useState, useEffect } from 'react'
import { EnricherParamSchemaItem } from '@/types'
import { Label } from '../ui/label'
import { Input } from '../ui/input'
import KeySelector from '../keys/key-select'
import { type Key } from '@/types/key'
import { useQuery } from '@tanstack/react-query'
import { keyService } from '@/api/key-service'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '../ui/tabs'
import { MemoizedMarkdown } from '../chat/memoized-markdown'
import { cn } from '@/lib/utils'
import ConditionsEditor from './conditions-editor'
import {
  validateConditions,
  type FlowCondition
} from '@/lib/flow-conditions'
import { toast } from 'sonner'

const ParamsDialog = () => {
  const openParamsDialog = useFlowStore((s) => s.openParamsDialog)
  const setOpenParamsDialog = useFlowStore((s) => s.setOpenParamsDialog)
  const selectedNode = useFlowStore((s) => s.selectedNode)
  const updateNode = useFlowStore((s) => s.updateNode)
  const [params, setParams] = useState<Record<string, string>>({})
  const [settings, setSettings] = useState<Record<string, string>>({
    duration: '30',
    retry: '3',
    timeout: '60',
    priority: 'medium'
  })
  const [label, setLabel] = useState('')
  const [conditions, setConditions] = useState<FlowCondition[]>([])

  // Initialize params and settings when selectedNode changes
  useEffect(() => {
    if (selectedNode?.data.params) {
      setParams(selectedNode.data.params)
    }
    if (selectedNode?.data.settings) {
      setSettings({ ...settings, ...selectedNode.data.settings })
    }
    setLabel(selectedNode?.data.label ?? '')
    setConditions(selectedNode?.data.conditions ?? [])
  }, [selectedNode])

  // Fetch keys to convert between IDs and Key objects
  const { data: keys = [] } = useQuery<Key[]>({
    queryKey: ['keys'],
    queryFn: () => keyService.get()
  })

  const handleSave = useCallback(async () => {
    if (!selectedNode) return
    const problems = validateConditions(conditions)
    if (problems.length > 0) {
      toast.error(problems.join(' '))
      return
    }
    const updatedNode = {
      ...selectedNode,
      data: {
        ...selectedNode.data,
        params,
        settings,
        // Renaming a step changes only its label; the stable
        // step_id (and its execution history) is untouched.
        label: label.trim() || undefined,
        conditions: conditions.length > 0 ? conditions : undefined
      }
    }
    updateNode(updatedNode)
    setOpenParamsDialog(false)
  }, [selectedNode, updateNode, params, settings, label, conditions, setOpenParamsDialog])

  if (!selectedNode) return

  const isConditionNode = selectedNode.data.type === 'condition'
  const displayName =
    selectedNode.data.label ||
    selectedNode.data.class_name ||
    (isConditionNode ? 'If' : selectedNode.data.name)

  return (
    <Dialog open={openParamsDialog} onOpenChange={setOpenParamsDialog}>
      <DialogContent className="!w-[90vw] !max-w-[900px] h-[90vh] overflow-y-auto flex flex-col">
        <DialogHeader>
          <DialogTitle>
            Configure <span className="text-primary">{displayName}</span>
          </DialogTitle>
          <div className={cn('justify-start', 'flex w-full')}>
            <div className={cn('w-full', 'p-3 rounded-xl max-w-full', 'flex flex-col gap-2')}>
              <div className="max-w-none">{selectedNode?.data.description?.toString()}</div>
            </div>
          </div>
        </DialogHeader>
        <Tabs defaultValue="parameters" className="w-full">
          <TabsList className="grid w-full grid-cols-3">
            <TabsTrigger value="parameters">Parameters</TabsTrigger>
            <TabsTrigger value="conditions">
              Conditions
              {conditions.length > 0 ? ` (${conditions.length})` : ''}
            </TabsTrigger>
            <TabsTrigger value="documentation">Documentation</TabsTrigger>
          </TabsList>
          <TabsContent value="parameters" className="space-y-4 mt-4">
            <div className="space-y-2">
              <Label htmlFor="step-label" className="text-sm font-medium">
                Step name
              </Label>
              <p className="text-sm opacity-60">
                Optional display name. Renaming never breaks this step's
                execution history — steps are tracked by a stable ID.
              </p>
              <Input
                id="step-label"
                placeholder={
                  isConditionNode
                    ? 'If'
                    : (selectedNode.data.class_name ?? 'Step name')
                }
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </div>
            {isConditionNode && (
              <p className="text-sm text-muted-foreground">
                This If step routes inputs: passing inputs leave through
                the green <span className="font-medium">pass</span> handle,
                everything else through the rose{' '}
                <span className="font-medium">fail</span> handle. Set its
                routing rules in the Conditions tab.
              </p>
            )}
            <div className="grid gap-4">
              {selectedNode?.data?.params_schema?.map((param: EnricherParamSchemaItem) => (
                <div className="space-y-2" key={param.name}>
                  <div className="flex items-start flex-col">
                    <Label htmlFor={param.name} className="text-sm font-medium">
                      {param.name}
                      {param.required && <span className="text-destructive ml-1">*</span>}
                    </Label>
                    <p className="text-sm opacity-60">{param.description}</p>
                  </div>
                  {param.type === 'vaultSecret' ? (
                    <KeySelector
                      onChange={(key) => setParams({ ...params, [param.name]: key.id })}
                      value={keys.find((key) => key.id === params[param.name])}
                    />
                  ) : (
                    <Input
                      id={param.name}
                      type={param.type}
                      placeholder={param.default ?? param.name}
                      value={params[param.name] || ''}
                      onChange={(e) => setParams({ ...params, [param.name]: e.target.value })}
                    />
                  )}
                </div>
              ))}
            </div>
          </TabsContent>
          <TabsContent value="conditions" className="space-y-4 mt-4">
            <ConditionsEditor
              conditions={conditions}
              onChange={setConditions}
            />
          </TabsContent>
          <TabsContent value="documentation" className="space-y-4 mt-4">
            <div className="grid gap-4">
              <div className={cn('w-full', 'p-3 rounded-xl max-w-full', 'flex flex-col gap-2')}>
                <MemoizedMarkdown
                  id={selectedNode.id}
                  content={selectedNode?.data.documentation?.toString() ?? ''}
                />
              </div>
            </div>
          </TabsContent>
        </Tabs>

        <DialogFooter className="mt-auto">
          <Button variant="outline" onClick={() => setOpenParamsDialog(false)}>
            Cancel
          </Button>
          <Button onClick={handleSave}>Save configuration</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default ParamsDialog
