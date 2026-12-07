import { useState } from 'react'
import { toast } from 'sonner'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useDeclutterStore } from '@/stores/graph-declutter-store'
import { captureCurrentView } from '../utils/apply-view'

/**
 * Save-view dialog. Opened from the declutter menu or the command
 * palette via the declutter store's `saveViewRequested` flag, so both
 * surfaces share one dialog instance (mounted with the graph panel).
 */
export const SaveViewDialog = ({ sketchId }: { sketchId: string }) => {
  const open = useDeclutterStore((s) => s.saveViewRequested)
  const setOpen = useDeclutterStore((s) => s.setSaveViewRequested)
  const [name, setName] = useState('')

  const handleSave = () => {
    const trimmed = name.trim()
    if (!trimmed) return
    const view = captureCurrentView(sketchId, trimmed)
    useDeclutterStore.getState().saveView(sketchId, view)
    toast.success(`View saved: ${trimmed}`)
    setName('')
    setOpen(false)
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) setName('')
      }}
    >
      <DialogContent className="sm:max-w-[380px]">
        <DialogHeader>
          <DialogTitle>Save graph view</DialogTitle>
          <DialogDescription>
            Captures filters, layout, clusters, focus, edge visibility, and camera for this
            sketch.
          </DialogDescription>
        </DialogHeader>
        <Input
          autoFocus
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') handleSave()
          }}
          placeholder="View name (e.g. Family core, Court records)"
        />
        <DialogFooter>
          <Button variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button onClick={handleSave} disabled={!name.trim()}>
            Save view
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
