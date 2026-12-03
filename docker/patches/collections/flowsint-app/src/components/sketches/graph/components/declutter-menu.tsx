import { memo, useMemo } from 'react'
import { useParams } from '@tanstack/react-router'
import {
  Bookmark,
  Focus,
  Layers,
  Map as MapIcon,
  Network,
  Save,
  Trash2,
  Users,
  X
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useGraphStore } from '@/stores/graph-store'
import { useGraphSettingsStore } from '@/stores/graph-settings-store'
import {
  useDeclutterStore,
  useSketchDeclutter,
  type FocusDepth
} from '@/stores/graph-declutter-store'
import {
  applyEverythingView,
  applyGraphView,
  applyPrimaryFamilyView,
  BUILTIN_VIEW_EVERYTHING,
  BUILTIN_VIEW_PRIMARY_FAMILY
} from '../utils/apply-view'

/**
 * Declutter menu (Wave 2): type clusters, focus mode, edge-type
 * toggles, minimap, and saved graph views. Lives in the graph
 * toolbar's left rail; the command palette mirrors these actions.
 */
export const DeclutterMenu = memo(function DeclutterMenu() {
  const { id: sketchId } = useParams({ strict: false })
  const declutter = useSketchDeclutter(sketchId)
  const filteredNodes = useGraphStore((s) => s.filteredNodes)
  const filteredEdges = useGraphStore((s) => s.filteredEdges)
  const currentNodeId = useGraphStore((s) => s.currentNodeId)
  const selectedNodes = useGraphStore((s) => s.selectedNodes)
  const showMinimapSetting = useGraphSettingsStore((s) =>
    s.getSettingValue('general', 'showMinimap')
  )

  const typeCounts = useMemo(() => {
    const counts = new Map<string, number>()
    filteredNodes.forEach((n) => counts.set(n.nodeType, (counts.get(n.nodeType) ?? 0) + 1))
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  }, [filteredNodes])

  const edgeTypes = useMemo(() => {
    const counts = new Map<string, number>()
    filteredEdges.forEach((e) => {
      const label = e.label ?? ''
      counts.set(label, (counts.get(label) ?? 0) + 1)
    })
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  }, [filteredEdges])

  if (!sketchId) return null

  const store = useDeclutterStore.getState()
  const allTypesCollapsed =
    typeCounts.length > 0 &&
    typeCounts.every(([type, count]) => count < 2 || declutter.collapsedTypes.includes(type))
  const anyClusterActive =
    declutter.collapsedTypes.length > 0 || declutter.collapsedSubtrees.length > 0
  const focusTargetId = currentNodeId ?? selectedNodes[0]?.id ?? null
  const minimapOn = declutter.minimapVisible ?? showMinimapSetting

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <div>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Graph declutter"
                className={cn(
                  'h-7 w-7 rounded relative items-center shadow-none',
                  (anyClusterActive || declutter.focus) &&
                    'bg-primary/30 border-primary/40 text-primary hover:bg-primary/40 hover:text-primary'
                )}
              >
                <Network className="h-4 w-4 opacity-70" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Declutter: clusters, focus, views</TooltipContent>
          </Tooltip>
        </div>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="right" className="min-w-[230px]">
        <DropdownMenuLabel>Clusters</DropdownMenuLabel>
        <DropdownMenuCheckboxItem
          checked={allTypesCollapsed}
          onCheckedChange={(checked) =>
            checked
              ? store.setCollapsedTypes(
                  sketchId,
                  typeCounts.map(([type]) => type)
                )
              : store.setCollapsedTypes(sketchId, [])
          }
        >
          <Layers className="h-4 w-4 mr-2" /> Cluster by type
        </DropdownMenuCheckboxItem>
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>Types</DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="max-h-[320px] overflow-auto">
            {typeCounts.map(([type, count]) => (
              <DropdownMenuCheckboxItem
                key={type}
                checked={declutter.collapsedTypes.includes(type)}
                disabled={count < 2}
                onCheckedChange={() => store.toggleTypeCluster(sketchId, type)}
              >
                <span className="flex-1">{type}</span>
                <span className="text-xs text-muted-foreground ml-3">{count}</span>
              </DropdownMenuCheckboxItem>
            ))}
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuItem
          disabled={!anyClusterActive}
          onClick={() => store.expandAllClusters(sketchId)}
        >
          <X className="h-4 w-4 mr-2" /> Expand all clusters
        </DropdownMenuItem>

        <DropdownMenuSeparator />
        <DropdownMenuLabel>Focus</DropdownMenuLabel>
        <DropdownMenuItem
          disabled={!focusTargetId}
          onClick={() =>
            focusTargetId &&
            store.setFocus(sketchId, {
              nodeId: focusTargetId,
              depth: declutter.focus?.depth ?? 2
            })
          }
        >
          <Focus className="h-4 w-4 mr-2" /> Focus selected node
          <span className="ml-auto text-xs text-muted-foreground">F</span>
        </DropdownMenuItem>
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>Focus depth</DropdownMenuSubTrigger>
          <DropdownMenuSubContent>
            {([1, 2, 3] as FocusDepth[]).map((d) => (
              <DropdownMenuCheckboxItem
                key={d}
                checked={declutter.focus?.depth === d}
                disabled={!declutter.focus}
                onCheckedChange={() => store.setFocusDepth(sketchId, d)}
              >
                {d} hop{d > 1 ? 's' : ''}
              </DropdownMenuCheckboxItem>
            ))}
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuItem
          disabled={!declutter.focus}
          onClick={() => store.setFocus(sketchId, null)}
        >
          <X className="h-4 w-4 mr-2" /> Exit focus
          <span className="ml-auto text-xs text-muted-foreground">Esc</span>
        </DropdownMenuItem>

        <DropdownMenuSeparator />
        <DropdownMenuLabel>Edges</DropdownMenuLabel>
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>Edge types</DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="max-h-[320px] overflow-auto">
            {edgeTypes.map(([label, count]) => (
              <DropdownMenuCheckboxItem
                key={label || '(unlabeled)'}
                checked={!declutter.hiddenEdgeTypes.includes(label)}
                onCheckedChange={() => store.toggleEdgeType(sketchId, label)}
              >
                <span className="flex-1">{label || '(unlabeled)'}</span>
                <span className="text-xs text-muted-foreground ml-3">{count}</span>
              </DropdownMenuCheckboxItem>
            ))}
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuCheckboxItem
          checked={declutter.selectionEdgesOnly}
          onCheckedChange={(checked) => store.setSelectionEdgesOnly(sketchId, !!checked)}
        >
          Selection edges only
        </DropdownMenuCheckboxItem>
        <DropdownMenuCheckboxItem
          checked={!!minimapOn}
          onCheckedChange={(checked) => store.setMinimapVisible(sketchId, !!checked)}
        >
          <MapIcon className="h-4 w-4 mr-2" /> Minimap
        </DropdownMenuCheckboxItem>

        <DropdownMenuSeparator />
        <DropdownMenuLabel>Views</DropdownMenuLabel>
        <DropdownMenuItem onClick={() => applyPrimaryFamilyView(sketchId)}>
          <Users className="h-4 w-4 mr-2" /> Primary + family
          {declutter.activeViewId === BUILTIN_VIEW_PRIMARY_FAMILY && (
            <span className="ml-auto text-xs text-muted-foreground">active</span>
          )}
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => applyEverythingView(sketchId)}>
          <Network className="h-4 w-4 mr-2" /> Everything
          {declutter.activeViewId === BUILTIN_VIEW_EVERYTHING && (
            <span className="ml-auto text-xs text-muted-foreground">active</span>
          )}
        </DropdownMenuItem>
        {declutter.views.map((view) => (
          <DropdownMenuItem key={view.id} onClick={() => applyGraphView(sketchId, view)}>
            <Bookmark className="h-4 w-4 mr-2" />
            <span className="flex-1 truncate">{view.name}</span>
            {declutter.activeViewId === view.id && (
              <span className="text-xs text-muted-foreground mr-1">active</span>
            )}
            <button
              className="text-muted-foreground hover:text-destructive"
              title={`Delete view ${view.name}`}
              onClick={(e) => {
                e.stopPropagation()
                store.deleteView(sketchId, view.id)
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </DropdownMenuItem>
        ))}
        <DropdownMenuItem onClick={() => store.setSaveViewRequested(true)}>
          <Save className="h-4 w-4 mr-2" /> Save current view…
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
})
