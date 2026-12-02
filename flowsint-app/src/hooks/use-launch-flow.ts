import { toast } from 'sonner'
import { useConfirm } from '@/components/use-confirm-dialog'
import { flowService } from '@/api/flow-service'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { queryKeys } from '@/api/query-keys'
import { useLayoutStore } from '@/stores/layout-store'

export function useLaunchFlow(askUser: boolean = false) {
  const { confirm } = useConfirm()
  const queryClient = useQueryClient()
  const openClonsole = useLayoutStore((s) => s.openConsole)

  // Launch flow mutation
  const launchFlowMutation = useMutation({
    mutationFn: ({ flowId, body }: { flowId: string; body: BodyInit }) =>
      flowService.launch(flowId, body),
    onSuccess: (_, variables) => {
      openClonsole()
      queryClient.invalidateQueries({
        queryKey: queryKeys.flows.detail(variables.flowId)
      })
      queryClient.invalidateQueries({
        queryKey: queryKeys.scans.list
      })
    },
    onError: (error) => {
      console.error('Error launching flow:', error)
    }
  })

  const launchFlow = async (
    node_ids: string[],
    flow_id: string,
    sketch_id: string | null | undefined
  ): Promise<{ execution_id?: string } | null> => {
    if (!sketch_id) {
      toast.error('Could not find the graph.')
      return null
    }
    if (askUser) {
      const confirmed = await confirm({
        title: `${flow_id} scan`,
        message: `You're about to launch ${flow_id} flow on ${node_ids.length} items.`
      })
      if (!confirmed) return null
    }
    const body = JSON.stringify({ node_ids, sketch_id })
    const count = node_ids.length

    const promise = launchFlowMutation.mutateAsync({ flowId: flow_id, body })
    toast.promise(promise, {
      loading: 'Loading...',
      success: () => `Flow has been launched on ${count} node${count > 1 ? 's' : ''}.`,
      // Surface the API detail (e.g. the enrichment-gate reason
      // for a restricted target) instead of a generic failure.
      error: (error: Error) => error?.message || `An error occurred launching flow.`
    })
    try {
      const result = await promise
      // The launch response carries the pre-created execution id
      // so callers can open the live execution view.
      return { execution_id: result?.execution_id }
    } catch {
      return null
    }
  }

  return {
    launchFlow
  }
}
