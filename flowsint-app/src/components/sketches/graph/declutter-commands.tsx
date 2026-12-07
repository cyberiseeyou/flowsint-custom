import { Bookmark, Focus, Layers, Map as MapIcon, Network, Save, Users, X } from 'lucide-react'
import { CommandGroup, CommandItem, CommandSeparator } from '@/components/ui/command'
import { useGraphStore } from '@/stores/graph-store'
import { useDeclutterStore, useSketchDeclutter, type FocusDepth } from '@/stores/graph-declutter-store'
import {
  applyEverythingView,
  applyGraphView,
  applyPrimaryFamilyView
} from './utils/apply-view'

/**
 * Command-palette (Ctrl+K) declutter actions: clusters, focus mode,
 * minimap, and saved graph views. Mirrors the toolbar declutter menu.
 */
export const DeclutterCommands = ({
  sketchId,
  onDone
}: {
  sketchId: string
  onDone: () => void
}) => {
  const declutter = useSketchDeclutter(sketchId)
  const run = (fn: () => void) => () => {
    fn()
    onDone()
  }
  const store = useDeclutterStore.getState()

  const focusSelected = () => {
    const graphState = useGraphStore.getState()
    const targetId = graphState.currentNodeId ?? graphState.selectedNodes[0]?.id ?? null
    if (targetId) {
      store.setFocus(sketchId, { nodeId: targetId, depth: declutter.focus?.depth ?? 2 })
    }
  }

  const clusterByType = () => {
    const types = [...new Set(useGraphStore.getState().filteredNodes.map((n) => n.nodeType))]
    store.setCollapsedTypes(sketchId, types)
  }

  return (
    <>
      <CommandGroup heading="Graph view">
        <CommandItem
          value="focus selected node ego network"
          keywords={['focus', 'ego', 'neighbors', 'declutter']}
          onSelect={run(focusSelected)}
        >
          <div className="flex items-center gap-2">
            <Focus className="h-4 w-4" />
            <span>Focus selected node</span>
          </div>
        </CommandItem>
        {([1, 2, 3] as FocusDepth[]).map((d) => (
          <CommandItem
            key={d}
            value={`focus depth ${d} hops`}
            keywords={['focus', 'depth', 'hops']}
            onSelect={run(() => store.setFocusDepth(sketchId, d))}
          >
            <div className="flex items-center gap-2">
              <Focus className="h-4 w-4" />
              <span>Focus depth: {d} hop{d > 1 ? 's' : ''}</span>
            </div>
          </CommandItem>
        ))}
        <CommandItem
          value="exit focus mode"
          keywords={['focus', 'exit', 'clear', 'escape']}
          onSelect={run(() => store.setFocus(sketchId, null))}
        >
          <div className="flex items-center gap-2">
            <X className="h-4 w-4" />
            <span>Exit focus</span>
          </div>
        </CommandItem>
        <CommandItem
          value="cluster by type collapse"
          keywords={['cluster', 'collapse', 'type', 'declutter', 'group']}
          onSelect={run(clusterByType)}
        >
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4" />
            <span>Cluster by type</span>
          </div>
        </CommandItem>
        <CommandItem
          value="expand all clusters"
          keywords={['cluster', 'expand', 'uncollapse', 'declutter']}
          onSelect={run(() => store.expandAllClusters(sketchId))}
        >
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4" />
            <span>Expand all clusters</span>
          </div>
        </CommandItem>
        <CommandItem
          value="toggle minimap"
          keywords={['minimap', 'overview', 'map', 'toggle']}
          onSelect={run(() =>
            store.setMinimapVisible(sketchId, !(declutter.minimapVisible ?? true))
          )}
        >
          <div className="flex items-center gap-2">
            <MapIcon className="h-4 w-4" />
            <span>Toggle minimap</span>
          </div>
        </CommandItem>
        <CommandItem
          value="toggle selection edges only"
          keywords={['edges', 'selection', 'filter', 'declutter']}
          onSelect={run(() =>
            store.setSelectionEdgesOnly(sketchId, !declutter.selectionEdgesOnly)
          )}
        >
          <div className="flex items-center gap-2">
            <Network className="h-4 w-4" />
            <span>Toggle selection edges only</span>
          </div>
        </CommandItem>
        <CommandItem
          value="view primary and family"
          keywords={['view', 'primary', 'family', 'focus', 'subject']}
          onSelect={run(() => applyPrimaryFamilyView(sketchId))}
        >
          <div className="flex items-center gap-2">
            <Users className="h-4 w-4" />
            <span>View: Primary + family</span>
          </div>
        </CommandItem>
        <CommandItem
          value="view everything reset declutter"
          keywords={['view', 'everything', 'reset', 'clear']}
          onSelect={run(() => applyEverythingView(sketchId))}
        >
          <div className="flex items-center gap-2">
            <Network className="h-4 w-4" />
            <span>View: Everything</span>
          </div>
        </CommandItem>
        {declutter.views.map((view) => (
          <CommandItem
            key={view.id}
            value={`view ${view.name.toLowerCase()}`}
            keywords={['view', 'saved', view.name.toLowerCase()]}
            onSelect={run(() => applyGraphView(sketchId, view))}
          >
            <div className="flex items-center gap-2">
              <Bookmark className="h-4 w-4" />
              <span>View: {view.name}</span>
            </div>
          </CommandItem>
        ))}
        <CommandItem
          value="save current view"
          keywords={['view', 'save', 'bookmark', 'snapshot']}
          onSelect={run(() => store.setSaveViewRequested(true))}
        >
          <div className="flex items-center gap-2">
            <Save className="h-4 w-4" />
            <span>Save current view…</span>
          </div>
        </CommandItem>
      </CommandGroup>
      <CommandSeparator />
    </>
  )
}
