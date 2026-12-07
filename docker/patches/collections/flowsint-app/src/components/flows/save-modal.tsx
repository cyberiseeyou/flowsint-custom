import { useState, useEffect } from 'react'
import { AlertTriangle } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { SHORTCUTS } from '@/lib/keyboard-shortcuts'

/** Recommended per-step input cap for new flows. */
export const DEFAULT_MAX_STEP_INPUTS = 200

interface SaveModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onSave: (name: string, description: string, maxStepInputs: number) => void
  isLoading: boolean
  initialName?: string
  initialDescription?: string
  initialMaxStepInputs?: number | null
}

export function SaveModal({ open, onOpenChange, onSave, isLoading, initialName, initialDescription, initialMaxStepInputs }: SaveModalProps) {
  const [name, setName] = useState(initialName || 'My Enricher')
  const [description, setDescription] = useState(initialDescription || '')
  const [maxStepInputs, setMaxStepInputs] = useState(
    initialMaxStepInputs ?? DEFAULT_MAX_STEP_INPUTS
  )
  const [nameError, setNameError] = useState('')

  // Update state when modal opens with new initial values
  useEffect(() => {
    if (open) {
      setName(initialName || 'My Enricher')
      setDescription(initialDescription || '')
      setMaxStepInputs(initialMaxStepInputs ?? DEFAULT_MAX_STEP_INPUTS)
      setNameError('')
    }
  }, [open, initialName, initialDescription, initialMaxStepInputs])

  useKeyboardShortcut({
    ...SHORTCUTS.save.spec,
    callback: () => {
      handleSave()
    }
  })

  const handleSave = () => {
    if (!name.trim()) {
      setNameError('Flow name is required')
      return
    }
    onSave(name, description, maxStepInputs)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[425px]">
        <DialogHeader>
          <DialogTitle>Save Flow</DialogTitle>
          <DialogDescription>
            Give your flow a name and description before saving.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="grid gap-2">
            <Label htmlFor="name" className="flex items-center justify-between">
              Name
              {nameError && <span className="text-xs text-destructive">{nameError}</span>}
            </Label>
            <Input
              id="name"
              value={name}
              onChange={(e) => {
                setName(e.target.value)
                if (e.target.value.trim()) setNameError('')
              }}
              placeholder="Enter flow name"
              className={nameError ? 'border-destructive' : ''}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor="description">Description</Label>
            <Textarea
              id="description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Enter a description (optional)"
              className="resize-none"
              rows={3}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor="max-step-inputs">Max inputs per step</Label>
            <Input
              id="max-step-inputs"
              type="number"
              min={0}
              step={1}
              value={maxStepInputs}
              onChange={(e) => {
                const parsed = Number.parseInt(e.target.value, 10)
                setMaxStepInputs(Number.isNaN(parsed) ? 0 : Math.max(0, parsed))
              }}
            />
            <p className="text-xs text-muted-foreground">
              Each step processes at most this many inputs; anything beyond
              is recorded as skipped (its nodes stay in the graph). 0 means
              unlimited.
            </p>
            {maxStepInputs === 0 && (
              <p className="flex items-start gap-1.5 rounded bg-amber-500/10 p-2 text-xs text-amber-700 dark:text-amber-400">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                Unlimited: one prolific step (e.g. subdomain enumeration)
                can hand the next step thousands of inputs and run for a
                very long time. The recommended cap is {DEFAULT_MAX_STEP_INPUTS}.
              </p>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={handleSave} disabled={isLoading}>
            {isLoading ? 'Saving...' : 'Save flow'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
