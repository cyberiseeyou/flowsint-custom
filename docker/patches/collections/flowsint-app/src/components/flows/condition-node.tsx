import { memo } from 'react'
import { Handle, Position } from '@xyflow/react'
import { GitBranch } from 'lucide-react'
import { Badge } from '../ui/badge'
import { BaseNode } from '../xyflow/base-node'
import { NodeStatusIndicator } from '../xyflow/node-status-indicator'
import { cn } from '@/lib/utils'
import { type EnricherNodeProps } from '@/types/enricher'
import { summarizeConditions } from '@/lib/flow-conditions'

function areEqual(prevProps: EnricherNodeProps, nextProps: EnricherNodeProps) {
  return (
    prevProps.data.label === nextProps.data.label &&
    prevProps.data.computationState === nextProps.data.computationState &&
    JSON.stringify(prevProps.data.conditions ?? []) ===
      JSON.stringify(nextProps.data.conditions ?? []) &&
    prevProps.isConnectable === nextProps.isConnectable
  )
}

const getStatusVariant = (state?: string) => {
  switch (state) {
    case 'pending':
      return 'pending'
    case 'processing':
      return 'loading'
    case 'completed':
      return 'success'
    case 'error':
      return 'error'
    default:
      return undefined
  }
}

/**
 * If node: routes inputs to a pass track (conditions met) or
 * a fail track (filtered out, or a gate failed). Connect the
 * green handle for steps that should run on passing inputs
 * and the rose handle for the rest.
 */
const ConditionNode = memo(({ data, isConnectable }: EnricherNodeProps) => {
  const summaries = summarizeConditions(data.conditions)
  const opacity = data.computationState === 'pending' ? 0.5 : 1

  return (
    <NodeStatusIndicator
      variant={getStatusVariant(data.computationState)}
      showStatus={true}
    >
      <BaseNode
        className={cn('shadow-md relative p-0 bg-background rounded-md !w-[300px]')}
        style={{
          borderLeftWidth: 5,
          borderRightWidth: 5,
          borderLeftColor: '#a855f7',
          borderRightColor: '#a855f7',
          cursor: 'grab',
          opacity
        }}
      >
        <Handle
          type="target"
          position={Position.Left}
          id="Any"
          isConnectable={isConnectable}
        />
        <div className="p-3 bg-card rounded-t-md">
          <div className="flex flex-col items-start gap-1">
            <div className="flex items-center gap-2">
              <GitBranch className="h-5 w-5 text-purple-500" />
              <div className="font-semibold text-sm">
                {data.label || 'If'}
              </div>
              <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                condition
              </Badge>
            </div>
            {summaries.length > 0 ? (
              <ul className="mt-1 space-y-0.5">
                {summaries.slice(0, 2).map((summary) => (
                  <li key={summary} className="text-xs text-muted-foreground">
                    {summary}
                  </li>
                ))}
                {summaries.length > 2 && (
                  <li className="text-xs text-muted-foreground">
                    +{summaries.length - 2} more condition(s)
                  </li>
                )}
              </ul>
            ) : (
              <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                No conditions yet — everything passes. Right-click →
                Configure to add conditions.
              </p>
            )}
          </div>
        </div>
        <div className="flex items-center justify-between px-3 py-1">
          <Badge variant="outline">in</Badge>
          <div className="flex flex-col items-end gap-0.5">
            <span className="text-[11px] font-medium text-emerald-600 dark:text-emerald-400">
              pass →
            </span>
            <span className="text-[11px] font-medium text-rose-600 dark:text-rose-400">
              fail →
            </span>
          </div>
        </div>
        <Handle
          type="source"
          position={Position.Right}
          id="pass"
          isConnectable={isConnectable}
          style={{ top: '62%', background: '#10b981' }}
        />
        <Handle
          type="source"
          position={Position.Right}
          id="fail"
          isConnectable={isConnectable}
          style={{ top: '82%', background: '#f43f5e' }}
        />
      </BaseNode>
    </NodeStatusIndicator>
  )
}, areEqual)

ConditionNode.displayName = 'ConditionNode'

export default ConditionNode
