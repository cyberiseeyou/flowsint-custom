import { GitBranch, Plus, Trash2 } from 'lucide-react'
import { Button } from '../ui/button'
import { Input } from '../ui/input'
import { Label } from '../ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '../ui/select'
import {
  CONDITION_DEFS,
  conditionDef,
  summarizeCondition,
  validateConditions,
  type FlowCondition,
  type FlowConditionType,
  type FlowPropertyOp
} from '@/lib/flow-conditions'

interface ConditionsEditorProps {
  conditions: FlowCondition[]
  onChange: (conditions: FlowCondition[]) => void
}

/**
 * Editor for a step's conditions. Filters narrow the step's
 * inputs; gates decide whether it runs. All conditions must
 * pass (AND). Evaluation order is fixed: filters in list
 * order, then gates, then the per-step input cap.
 */
export default function ConditionsEditor({
  conditions,
  onChange
}: ConditionsEditorProps) {
  const problems = validateConditions(conditions)

  const update = (index: number, next: FlowCondition) => {
    onChange(conditions.map((c, i) => (i === index ? next : c)))
  }

  const remove = (index: number) => {
    onChange(conditions.filter((_, i) => i !== index))
  }

  const add = (type: FlowConditionType) => {
    onChange([...conditions, { ...conditionDef(type).defaultCondition }])
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Conditions run before this step executes. Filters keep only matching
        inputs (removed inputs are recorded with their reason); gates skip
        the whole step. All conditions must pass. The per-step input cap
        applies after filtering.
      </p>

      {conditions.length === 0 && (
        <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">
          No conditions — this step runs on every input it receives.
        </p>
      )}

      {conditions.map((condition, index) => {
        const def = conditionDef(condition.type)
        return (
          <div key={index} className="space-y-3 rounded-lg border p-3">
            <div className="flex items-center gap-2">
              <GitBranch className="h-4 w-4 text-muted-foreground" />
              <Select
                value={condition.type}
                onValueChange={(value) =>
                  update(index, {
                    ...conditionDef(value as FlowConditionType)
                      .defaultCondition
                  })
                }
              >
                <SelectTrigger className="w-[240px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CONDITION_DEFS.map((d) => (
                    <SelectItem key={d.type} value={d.type}>
                      {d.label} ({d.kind})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="ml-auto"
                onClick={() => remove(index)}
                aria-label="Remove condition"
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">{def.description}</p>

            {condition.type === 'if_inputs_at_least' && (
              <div className="space-y-2">
                <Label htmlFor={`cond-count-${index}`}>Minimum inputs</Label>
                <Input
                  id={`cond-count-${index}`}
                  type="number"
                  min={1}
                  step={1}
                  value={condition.count ?? ''}
                  onChange={(e) =>
                    update(index, {
                      ...condition,
                      count: Number.parseInt(e.target.value, 10)
                    })
                  }
                />
              </div>
            )}

            {condition.type === 'min_confidence' && (
              <div className="space-y-2">
                <Label htmlFor={`cond-threshold-${index}`}>
                  Confidence threshold (0–1)
                </Label>
                <Input
                  id={`cond-threshold-${index}`}
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={condition.threshold ?? ''}
                  onChange={(e) =>
                    update(index, {
                      ...condition,
                      threshold: Number.parseFloat(e.target.value)
                    })
                  }
                />
              </div>
            )}

            {condition.type === 'if_property' && (
              <div className="grid grid-cols-3 gap-2">
                <div className="space-y-2">
                  <Label htmlFor={`cond-key-${index}`}>Property</Label>
                  <Input
                    id={`cond-key-${index}`}
                    placeholder="e.g. email or current_address.city"
                    value={condition.key ?? ''}
                    onChange={(e) =>
                      update(index, { ...condition, key: e.target.value })
                    }
                  />
                </div>
                <div className="space-y-2">
                  <Label>Match</Label>
                  <Select
                    value={condition.op ?? 'exists'}
                    onValueChange={(value) =>
                      update(index, {
                        ...condition,
                        op: value as FlowPropertyOp
                      })
                    }
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="exists">is set</SelectItem>
                      <SelectItem value="equals">equals</SelectItem>
                      <SelectItem value="contains">contains</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                {(condition.op === 'equals' ||
                  condition.op === 'contains') && (
                  <div className="space-y-2">
                    <Label htmlFor={`cond-value-${index}`}>Value</Label>
                    <Input
                      id={`cond-value-${index}`}
                      placeholder="value"
                      value={condition.value ?? ''}
                      onChange={(e) =>
                        update(index, { ...condition, value: e.target.value })
                      }
                    />
                  </div>
                )}
              </div>
            )}

            <p className="text-xs font-medium text-primary">
              {summarizeCondition(condition)}
            </p>
          </div>
        )
      })}

      <div className="flex flex-wrap items-center gap-2">
        <Select
          key={conditions.length}
          onValueChange={(v) => add(v as FlowConditionType)}
        >
          <SelectTrigger className="w-[260px]">
            <SelectValue placeholder="Add a condition…" />
          </SelectTrigger>
          <SelectContent>
            {CONDITION_DEFS.map((d) => (
              <SelectItem key={d.type} value={d.type}>
                {d.label} ({d.kind})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
          <Plus className="h-3 w-3" /> conditions combine with AND
        </span>
      </div>

      {problems.length > 0 && (
        <div className="space-y-1 rounded bg-destructive/10 p-2">
          {problems.map((problem) => (
            <p key={problem} className="text-xs text-destructive">
              {problem}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
