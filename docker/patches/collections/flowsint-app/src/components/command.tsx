import * as React from 'react'
import { WorkspaceCommands } from '@/components/sketches/workspace/workspace-commands'
import { DeclutterCommands } from '@/components/sketches/graph/declutter-commands'
import {
  CalendarRange,
  Camera,
  CircleDot,
  Clock,
  Download,
  FileText,
  Fingerprint,
  FolderPlus,
  GitMerge,
  GitBranch,
  Home,
  Keyboard,
  LayoutGrid,
  ListChecks,
  Lock,
  MapPin,
  Maximize2,
  Monitor,
  Palette,
  Play,
  Puzzle,
  RotateCcw,
  Scale,
  Search,
  Settings,
  Shapes,
  Sparkles,
  Redo2,
  Undo2,
  User,
  Users,
  Waypoints
} from 'lucide-react'

import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator
} from '@/components/ui/command'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { isMac } from '@/lib/utils'
import { SHORTCUTS, shortcutLabel } from '@/lib/keyboard-shortcuts'
import { Button } from './ui/button'
import { useNavigate, useRouterState } from '@tanstack/react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { investigationService } from '@/api/investigation-service'
import { analysisService } from '@/api/analysis-service'
import { sketchService } from '@/api/sketch-service'
import { lineageService } from '@/api/lineage-service'
import { enricherService } from '@/api/enricher-service'
import { collectionService } from '@/api/collection-service'
import { investigationRecordsService } from '@/api/investigation-records-service'
import { sketchCommandsService } from '@/api/sketch-commands-service'
import { obsidianExportService } from '@/api/obsidian-export-service'
import { searchService } from '@/api/search-service'
import { openGlobalSearch } from '@/components/global-search'
import { useUndoActions } from '@/components/sketches/undo/undo-controls'
import { type Investigation } from '@/types/investigation'
import { type Analysis } from '@/types'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useLayoutStore } from '@/stores/layout-store'
import { ENRICHERS_ROUTE, SETTINGS_ROUTES } from '@/lib/settings-routes'
import { openPanel as openWorkspacePanel } from '@/components/sketches/workspace/workspace-actions'
import { useNodesDisplaySettings, type ItemType } from '@/stores/node-display-settings'
import {
  computeLayout,
  type LayoutEdge,
  type LayoutKind,
  type LayoutNode
} from '@/components/sketches/graph/utils/layouts'
import { Skeleton } from './ui/skeleton'

// Skeleton component for command palette loading
function CommandSkeleton() {
  return (
    <div className="space-y-2 p-2">
      {[...Array(6)].map((_, i) => (
        <div key={i} className="flex items-center gap-2 p-2 rounded-md">
          <Skeleton className="h-4 w-4" />
          <Skeleton className="h-4 flex-1" />
        </div>
      ))}
    </div>
  )
}

interface SketchContext {
  investigationId: string
  sketchId: string
}

const TYPE_PALETTE: Record<string, string> = {
  individual: '#4C8EDA',
  phone: '#4CB5AE',
  email: '#8E7CC3',
  location: '#E57373',
  document: '#8F9CA3',
  image: '#E8590C',
  organization: '#BCA18A',
  username: '#8B83C1',
  socialaccount: '#A76DAA',
  domain: '#66A892',
  ip: '#5AA1C8',
  website: '#D279A6',
  file: '#8F9CA3',
  alias: '#A36FA3',
  affiliation: '#66A892'
}

const COLLECTION_DEFS: { label: string; name: string; types: string[] }[] = [
  { label: 'Create Family collection', name: 'Family', types: ['individual'] },
  { label: 'Create Phones collection', name: 'Phones', types: ['phone'] },
  { label: 'Create Emails collection', name: 'Emails', types: ['email'] },
  { label: 'Create Locations collection', name: 'Locations', types: ['location'] },
  { label: 'Create Documents collection', name: 'Documents', types: ['document', 'file'] },
  { label: 'Create Images collection', name: 'Images', types: ['image'] }
]

const endId = (end: unknown): string =>
  typeof end === 'string' ? end : ((end as { id?: string })?.id ?? '')

const inChunks = async <T,>(items: T[], size: number, fn: (item: T) => Promise<unknown>) => {
  for (let i = 0; i < items.length; i += size) {
    await Promise.all(items.slice(i, i + size).map(fn))
  }
}

export function Command() {
  const [open, setOpen] = React.useState(false)
  const [searchQuery, setSearchQuery] = React.useState('')
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const refetchGraph = useGraphControls((s) => s.refetchGraph)
  const setActiveTab = useLayoutStore((s) => s.setActiveTab)
  const setColor = useNodesDisplaySettings((s) => s.setColor)

  const pathname = useRouterState({ select: (s) => s.location.pathname })
  const sketchCtx: SketchContext | null = React.useMemo(() => {
    const match = pathname.match(/\/investigations\/([^/]+)\/graph\/([^/]+)/)
    return match ? { investigationId: match[1], sketchId: match[2] } : null
  }, [pathname])

  // Fetch investigations when dialog opens
  const { data: investigations = [], isLoading: isLoadingInvestigations } = useQuery({
    queryKey: ['command-investigations'],
    queryFn: investigationService.get,
    enabled: open // Only fetch when dialog is open
  })

  // Fetch all analyses when dialog opens
  const { data: allAnalyses = [], isLoading: isLoadingAnalyses } = useQuery({
    queryKey: ['command-analyses'],
    queryFn: analysisService.get,
    enabled: open // Only fetch when dialog is open
  })

  // Quick Open: global entity search across investigations
  const debouncedSearch = React.useMemo(() => searchQuery.trim(), [searchQuery])
  const { data: globalSearch } = useQuery({
    queryKey: ['global-search', debouncedSearch],
    queryFn: () => searchService.search(debouncedSearch),
    enabled: open && debouncedSearch.length >= 2,
    staleTime: 10_000
  })

  // Undo/redo for the sketch in context
  const { stack: undoStack, doUndo, doRedo } = useUndoActions(sketchCtx?.sketchId)

  useKeyboardShortcut({
    ...SHORTCUTS.commandPalette.spec,
    callback: () => {
      setOpen((prev) => !prev)
    }
  })

  // --- Sketch actions -----------------------------------------------------

  const invalidateGraph = React.useCallback(() => {
    if (!sketchCtx) return
    queryClient.invalidateQueries({
      queryKey: ['investigations', sketchCtx.investigationId, 'graph', sketchCtx.sketchId, 'data']
    })
    refetchGraph?.()
  }, [queryClient, refetchGraph, sketchCtx])

  const fetchGraph = React.useCallback(async (): Promise<{
    nodes: LayoutNode[]
    edges: LayoutEdge[]
  }> => {
    if (!sketchCtx) throw new Error('No sketch in context.')
    const data = await sketchService.getGraphDataById(sketchCtx.sketchId)
    const nodes: LayoutNode[] = data?.nds ?? data?.nodes ?? []
    const edges: LayoutEdge[] = data?.rls ?? data?.links ?? data?.edges ?? []
    if (!Array.isArray(nodes)) throw new Error('Graph data unavailable.')
    return { nodes, edges }
  }, [sketchCtx])

  const runAction = (fn: () => Promise<unknown>) => () => {
    setOpen(false)
    fn().catch((error) =>
      toast.error(error instanceof Error ? error.message : 'Action failed.')
    )
  }

  const setLineageParents = useGraphControls((s) => s.setLineageParents)

  const reorganize = (kind: LayoutKind, label: string) =>
    runAction(async () => {
      if (!sketchCtx) return
      const { nodes, edges } = await fetchGraph()
      if (nodes.length === 0) return toast.error('Graph is empty.')
      const lineage =
        kind === 'flow'
          ? await lineageService
              .getLineage(sketchCtx.sketchId)
              .catch(() => null)
          : null
      const positions = computeLayout(kind, nodes, edges, lineage)
      await sketchService.updateNodePositions(sketchCtx.sketchId, positions)
      if (lineage) {
        const parents: Record<string, string | null> = {}
        for (const [uuid, entry] of Object.entries(lineage.nodes)) {
          parents[uuid] = entry.parent_uuid
        }
        setLineageParents(parents)
      } else if (kind !== 'flow') {
        setLineageParents({})
      }
      invalidateGraph()
      toast.success(`Graph reorganized (${label}).`)
    })

  const colorByType = runAction(async () => {
    if (!sketchCtx) return
    const { nodes } = await fetchGraph()
    if (nodes.length === 0) return toast.error('Graph is empty.')
    const types = [...new Set(nodes.map((n) => n.nodeType.toLowerCase()))]
    types.forEach((t) => {
      if (TYPE_PALETTE[t]) setColor(t as ItemType, TYPE_PALETTE[t])
    })
    await inChunks(nodes, 8, (node) => {
      const color = TYPE_PALETTE[node.nodeType.toLowerCase()]
      if (!color) return Promise.resolve()
      return sketchService.updateNode(
        sketchCtx.sketchId,
        JSON.stringify({ nodeId: node.id, updates: { nodeColor: color } })
      )
    })
    invalidateGraph()
    toast.success('Nodes colored by type.')
  })

  const sizeByConnections = runAction(async () => {
    if (!sketchCtx) return
    const { nodes, edges } = await fetchGraph()
    if (nodes.length === 0) return toast.error('Graph is empty.')
    const degree = new Map<string, number>()
    edges.forEach((edge) => {
      const a = endId(edge.source)
      const b = endId(edge.target)
      degree.set(a, (degree.get(a) ?? 0) + 1)
      degree.set(b, (degree.get(b) ?? 0) + 1)
    })
    const maxDegree = Math.max(1, ...degree.values())
    await inChunks(nodes, 8, (node) => {
      const size = 14 + Math.round((30 * (degree.get(node.id) ?? 0)) / maxDegree)
      return sketchService.updateNode(
        sketchCtx.sketchId,
        JSON.stringify({ nodeId: node.id, updates: { nodeSize: size } })
      )
    })
    invalidateGraph()
    toast.success('Nodes sized by connections.')
  })

  const resetSizes = runAction(async () => {
    if (!sketchCtx) return
    const { nodes } = await fetchGraph()
    // nodeSize 0 falls back to the default size in the graph transformer.
    await inChunks(nodes, 8, (node) =>
      sketchService.updateNode(
        sketchCtx.sketchId,
        JSON.stringify({ nodeId: node.id, updates: { nodeSize: 0 } })
      )
    )
    invalidateGraph()
    toast.success('Node sizes reset.')
  })

  const createCollection = (name: string, types: string[]) =>
    runAction(async () => {
      if (!sketchCtx) return
      const { nodes } = await fetchGraph()
      const members = nodes.filter((n) => types.includes(n.nodeType.toLowerCase()))
      if (members.length === 0) return toast.error(`No ${name.toLowerCase()} nodes in this graph.`)
      const collection = await collectionService.createCollection(sketchCtx.sketchId, { name })
      await inChunks(members, 8, (node) =>
        collectionService.addMember(sketchCtx.sketchId, collection.id, {
          member_type: 'node',
          member_id: (node as { uuid?: string }).uuid ?? node.id
        })
      )
      queryClient.invalidateQueries({ queryKey: ['collections', sketchCtx.sketchId] })
      toast.success(`${name} collection created with ${members.length} nodes.`)
    })

  const createAnalysis = runAction(async () => {
    if (!sketchCtx) return
    const toastId = toast.loading('Creating analysis…')
    try {
      const analysis = await analysisService.generate(
        sketchCtx.investigationId,
        sketchCtx.sketchId
      )
      toast.success('Analysis created.', { id: toastId })
      navigate({
        to: '/dashboard/investigations/$investigationId/$type/$id',
        params: {
          investigationId: sketchCtx.investigationId,
          type: 'analysis',
          id: analysis.id
        }
      })
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to create analysis.', {
        id: toastId
      })
    }
  })

  const buildDossier = runAction(async () => {
    if (!sketchCtx) return
    const toastId = toast.loading('Building LLM dossier from sketch facts…')
    try {
      const dossier = await analysisService.buildDossier(
        sketchCtx.investigationId,
        sketchCtx.sketchId
      )
      queryClient.invalidateQueries({
        queryKey: [sketchCtx.investigationId, 'analyses']
      })
      toast.success('Dossier built. Hypotheses are citation-validated; no edges created.', {
        id: toastId
      })
      navigate({
        to: '/dashboard/investigations/$investigationId/$type/$id',
        params: {
          investigationId: sketchCtx.investigationId,
          type: 'analysis',
          id: dossier.id
        }
      })
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to build dossier.', {
        id: toastId
      })
    }
  })

  const exportToObsidian = runAction(async () => {
    if (!sketchCtx) return
    const toastId = toast.loading('Exporting sketch to Obsidian notes…')
    try {
      const launched = await obsidianExportService.launch(sketchCtx.sketchId, 'zip')
      const status = await obsidianExportService.waitFor(
        sketchCtx.sketchId,
        launched.task_id
      )
      if (status.status !== 'success' || !status.summary) {
        throw new Error(status.error || 'Obsidian export did not finish.')
      }
      await obsidianExportService.downloadZip(sketchCtx.sketchId, launched.task_id)
      toast.success(
        `Obsidian export downloaded: ${status.summary.notes_written} notes` +
          (status.summary.collisions
            ? ` (${status.summary.collisions} filename collisions disambiguated).`
            : '.'),
        { id: toastId }
      )
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Failed to export to Obsidian.',
        { id: toastId }
      )
    }
  })

  const runTopNextSteps = runAction(async () => {
    if (!sketchCtx) return
    const queue = await investigationRecordsService.getReviewQueue(sketchCtx.sketchId)
    // Phasing doctrine: bulk runs stay inside the lowest
    // incomplete enrichment phase (primary first, then the
    // most-linked next target, then linked entities).
    const launchableAll = (queue.next_steps ?? [])
      .map((step) => ({
        enricher:
          step.action?.type === 'launch_enricher' ? step.action.enricher : step.enricher,
        nodeId: step.action?.type === 'launch_enricher' ? step.action.node_id : step.node_id,
        priority: step.priority ?? 99,
        phase: step.phase ?? 1
      }))
      .filter(
        (
          s
        ): s is { enricher: string; nodeId: string; priority: number; phase: number } =>
          Boolean(s.enricher && s.nodeId)
      )
    const currentPhase = launchableAll.length
      ? Math.min(...launchableAll.map((s) => s.phase))
      : 1
    const launchable = launchableAll
      .filter((s) => s.phase === currentPhase)
      .sort((a, b) => a.priority - b.priority)
      .slice(0, 5)
    if (launchable.length === 0) return toast.info('No launchable next steps right now.')
    let launched = 0
    let alreadyExecuted = 0
    for (const step of launchable) {
      try {
        await enricherService.launch(
          step.enricher,
          JSON.stringify({ node_ids: [step.nodeId], sketch_id: sketchCtx.sketchId })
        )
        launched++
      } catch (error) {
        // No-rerun guard refusals are expected skips, not failures.
        if (
          error instanceof Error &&
          error.message.toLowerCase().includes('already executed')
        ) {
          alreadyExecuted++
        }
        // Keep going; summary reports the counts.
      }
    }
    toast.success(
      launched === launchable.length
        ? `Launched ${launched} Phase ${currentPhase} enricher${launched === 1 ? '' : 's'}.`
        : `Launched ${launched} of ${launchable.length} Phase ${currentPhase} enrichers` +
            (alreadyExecuted > 0
              ? ` (${alreadyExecuted} already executed — settled, not re-run).`
              : '.')
    )
  })

  const reviewAllContradictions = runAction(async () => {
    if (!sketchCtx) return
    const toastId = toast.loading('AI is reviewing contradictions…')
    try {
      const result = await investigationRecordsService.reviewAllContradictions(
        sketchCtx.sketchId
      )
      openWorkspacePanel('review')
      setActiveTab('review')
      toast.success(
        `AI reviewed ${result.reviewed.length} of ${result.total} contradictions` +
          (result.skipped > 0 ? ` (${result.skipped} skipped).` : '.'),
        { id: toastId }
      )
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'AI review failed.', {
        id: toastId
      })
    }
  })

  const launchOnSubject = (enricher: string, label: string) =>
    runAction(async () => {
      if (!sketchCtx) return
      const { nodes } = await fetchGraph()
      const subject =
        nodes.find((n) => n.nodeProperties?.investigation_role === 'primary_subject') ??
        nodes.find((n) => n.nodeType.toLowerCase() === 'individual')
      if (!subject) return toast.error('No primary subject found in this graph.')
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: [subject.id], sketch_id: sketchCtx.sketchId })
      )
      toast.success(`${label} launched for ${subject.nodeLabel ?? 'the subject'}.`)
    })

  const openReview = () => {
    setOpen(false)
    openWorkspacePanel('review')
    setActiveTab('review')
  }

  const openActivity = () => {
    openWorkspacePanel('activity')
    setActiveTab('activity')
  }

  const resolveAllMerges = runAction(async () => {
    if (!sketchCtx) return
    const toastId = toast.loading('Checking every person for duplicates…')
    try {
      const result = await sketchCommandsService.resolveAllMerges(sketchCtx.sketchId)
      openActivity()
      toast.success(
        `Checked ${result.individuals_checked} of ${result.individuals_total} people: ` +
          `${result.candidates_created} new merge candidate(s), ` +
          `${result.candidates_existing} already open` +
          (result.errors.length > 0 ? `, ${result.errors.length} error(s)` : '') +
          (result.stopped ? ' (stopped early)' : '') +
          '. Approve candidates in the Review tab.',
        { id: toastId }
      )
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Duplicate check failed.', {
        id: toastId
      })
    }
  })

  const geocodeAll = runAction(async () => {
    if (!sketchCtx) return
    try {
      const result = await sketchCommandsService.geocodeAll(sketchCtx.sketchId)
      openActivity()
      toast.success(
        result.launched > 0
          ? `Geocoding ${result.launched} address(es) — watch progress in Activity.`
          : 'Every address already has coordinates.'
      )
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Geocode failed.')
    }
  })

  const imageryAll = runAction(async () => {
    if (!sketchCtx) return
    try {
      const result = await sketchCommandsService.imageryAll(sketchCtx.sketchId)
      openActivity()
      toast.success(
        result.launched > 0
          ? `Capturing map imagery for ${result.launched} address(es) — watch progress in Activity.`
          : 'Every address already has satellite, map, and Street View imagery.'
      )
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Imagery capture failed.')
    }
  })

  const exportSketchData = (format: 'json' | 'csv') =>
    runAction(async () => {
      if (!sketchCtx) return
      const toastId = toast.loading('Preparing export…')
      try {
        const { filename } = await sketchCommandsService.exportStructured(
          sketchCtx.sketchId,
          format
        )
        toast.success(`Export downloaded: ${filename}`, { id: toastId })
      } catch (error) {
        toast.error(error instanceof Error ? error.message : 'Export failed.', {
          id: toastId
        })
      }
    })

  // Filter investigations and analyses based on search query
  const filteredData = React.useMemo(() => {
    if (!searchQuery.trim()) {
      return { investigations, analyses: allAnalyses }
    }

    const query = searchQuery.toLowerCase().trim()

    const filteredInvestigations = investigations.filter((investigation: Investigation) => {
      const matchesName = investigation.name.toLowerCase().includes(query)
      const matchesDescription = investigation.description?.toLowerCase().includes(query)
      const matchesSketches = investigation.sketches?.some((sketch) =>
        sketch.title.toLowerCase().includes(query)
      )
      // Check if any analyses in this investigation match the query
      const investigationAnalyses = allAnalyses.filter(
        (analysis: Analysis) => analysis.investigation_id === investigation.id
      )
      const matchesAnalyses = investigationAnalyses.some(
        (analysis: Analysis) =>
          analysis.title.toLowerCase().includes(query) ||
          analysis.description?.toLowerCase().includes(query)
      )
      return matchesName || matchesDescription || matchesSketches || matchesAnalyses
    })

    // Filter analyses to only include those from filtered investigations
    const filteredAnalyses = allAnalyses.filter((analysis: Analysis) => {
      const matchesTitle = analysis.title.toLowerCase().includes(query)
      const matchesDescription = analysis.description?.toLowerCase().includes(query)
      const belongsToFilteredInvestigation = filteredInvestigations.some(
        (inv: Investigation) => inv.id === analysis.investigation_id
      )
      return (matchesTitle || matchesDescription) && belongsToFilteredInvestigation
    })

    return { investigations: filteredInvestigations, analyses: filteredAnalyses }
  }, [investigations, allAnalyses, searchQuery])

  // Group analyses by investigation for display
  const analysesByInvestigation = React.useMemo(() => {
    const grouped: Record<string, Analysis[]> = {}
    filteredData.analyses.forEach((analysis: Analysis) => {
      if (analysis.investigation_id) {
        if (!grouped[analysis.investigation_id]) {
          grouped[analysis.investigation_id] = []
        }
        grouped[analysis.investigation_id].push(analysis)
      }
    })
    return grouped
  }, [filteredData.analyses])

  const isLoading = isLoadingInvestigations || isLoadingAnalyses

  return (
    <>
      <Button
        variant="ghost"
        onClick={() => setOpen(true)}
        className="text-xs h-8 w-full max-w-3xs border flex rounded-full items-center justify-between hover:border-muted-foreground text-muted-foreground"
      >
        <span className="flex items-center gap-2">
          <Search /> Search Flowsint{' '}
        </span>
        <kbd className="pointer-events-none inline-flex h-5 select-none items-center gap-1 rounded bg-muted px-1.5 font-mono text-[10px] font-medium text-muted-foreground opacity-100">
          {shortcutLabel('commandPalette', isMac)}
        </kbd>
      </Button>
      <CommandDialog open={open} onOpenChange={setOpen}>
        <CommandInput
          placeholder="Type a command or search..."
          value={searchQuery}
          onValueChange={setSearchQuery}
        />
        <CommandList>
          {/* Quick Open: global entity search across investigations */}
          {searchQuery.trim().length >= 2 && (
            <CommandGroup heading="Entities (all investigations)">
              {(globalSearch?.groups ?? []).flatMap((group) =>
                group.results.map((node) => (
                  <CommandItem
                    key={`${group.sketch_id}-${node.node_uuid ?? node.element_id}`}
                    value={`entity ${node.label ?? ''} ${node.type} ${group.sketch_title}`}
                    keywords={[
                      node.label ?? '',
                      node.type ?? '',
                      group.investigation_title ?? ''
                    ]}
                    onSelect={() => {
                      setOpen(false)
                      navigate({
                        to: '/dashboard/investigations/$investigationId/$type/$id',
                        params: {
                          investigationId: group.investigation_id,
                          type: 'graph',
                          id: group.sketch_id
                        },
                        search: { focus: node.node_uuid ?? node.element_id ?? '' }
                      })
                    }}
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <Search className="h-4 w-4 shrink-0" />
                      <span className="truncate">{node.label ?? node.element_id}</span>
                      <span className="text-xs text-muted-foreground truncate">
                        {group.investigation_title} · {group.sketch_title}
                        {node.snippet ? ` · ${node.snippet}` : ''}
                      </span>
                    </div>
                  </CommandItem>
                ))
              )}
              <CommandItem
                value="search all investigations quick open"
                keywords={['search', 'find', 'entity', 'global']}
                onSelect={() => {
                  setOpen(false)
                  openGlobalSearch()
                }}
              >
                <div className="flex items-center gap-2">
                  <Search className="h-4 w-4" />
                  <span>Search all investigations… ({shortcutLabel('globalSearch', isMac)})</span>
                </div>
              </CommandItem>
            </CommandGroup>
          )}
          {sketchCtx && (
            <>
              <CommandGroup heading="Sketch actions">
                {undoStack?.undo && (
                  <CommandItem
                    value={`undo ${undoStack.undo.label}`}
                    keywords={['undo', 'restore', 'revert']}
                    onSelect={runAction(async () => doUndo())}
                  >
                    <div className="flex items-center gap-2">
                      <Undo2 className="h-4 w-4" />
                      <span>Undo: {undoStack.undo.label}</span>
                    </div>
                  </CommandItem>
                )}
                {undoStack?.redo && (
                  <CommandItem
                    value={`redo ${undoStack.redo.label}`}
                    keywords={['redo', 'reapply']}
                    onSelect={runAction(async () => doRedo())}
                  >
                    <div className="flex items-center gap-2">
                      <Redo2 className="h-4 w-4" />
                      <span>Redo: {undoStack.redo.label}</span>
                    </div>
                  </CommandItem>
                )}
                <CommandItem
                  value="reorganize clusters by type layout"
                  keywords={['layout', 'organize', 'arrange', 'graph']}
                  onSelect={reorganize('clusters', 'clusters by type')}
                >
                  <div className="flex items-center gap-2">
                    <LayoutGrid className="h-4 w-4" />
                    <span>Reorganize: Clusters by type</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="reorganize family tree layout"
                  keywords={['layout', 'organize', 'family', 'tree', 'relatives']}
                  onSelect={reorganize('family_tree', 'family tree')}
                >
                  <div className="flex items-center gap-2">
                    <Users className="h-4 w-4" />
                    <span>Reorganize: Family tree</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="reorganize radial around subject layout"
                  keywords={['layout', 'organize', 'radial', 'rings', 'subject']}
                  onSelect={reorganize('radial', 'radial around subject')}
                >
                  <div className="flex items-center gap-2">
                    <CircleDot className="h-4 w-4" />
                    <span>Reorganize: Radial around subject</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="reorganize timeline layout"
                  keywords={['layout', 'organize', 'timeline', 'dates', 'years']}
                  onSelect={reorganize('timeline', 'timeline')}
                >
                  <div className="flex items-center gap-2">
                    <CalendarRange className="h-4 w-4" />
                    <span>Reorganize: Timeline</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="reorganize grid layout"
                  keywords={['layout', 'organize', 'grid']}
                  onSelect={reorganize('grid', 'grid')}
                >
                  <div className="flex items-center gap-2">
                    <LayoutGrid className="h-4 w-4" />
                    <span>Reorganize: Grid</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="reorganize flow top-down lineage layout"
                  keywords={['layout', 'organize', 'flow', 'lineage', 'top-down', 'hierarchy', 'tree']}
                  onSelect={reorganize('flow', 'flow (top-down)')}
                >
                  <div className="flex items-center gap-2">
                    <GitBranch className="h-4 w-4" />
                    <span>Reorganize: Flow (top-down)</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="style color nodes by type"
                  keywords={['style', 'color', 'colour', 'palette']}
                  onSelect={colorByType}
                >
                  <div className="flex items-center gap-2">
                    <Palette className="h-4 w-4" />
                    <span>Style: Color nodes by type</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="style size nodes by connections"
                  keywords={['style', 'size', 'degree', 'connections']}
                  onSelect={sizeByConnections}
                >
                  <div className="flex items-center gap-2">
                    <Maximize2 className="h-4 w-4" />
                    <span>Style: Size nodes by connections</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="style reset node sizes"
                  keywords={['style', 'size', 'reset', 'default']}
                  onSelect={resetSizes}
                >
                  <div className="flex items-center gap-2">
                    <RotateCcw className="h-4 w-4" />
                    <span>Style: Reset node sizes</span>
                  </div>
                </CommandItem>
                {COLLECTION_DEFS.map((def) => (
                  <CommandItem
                    key={def.name}
                    value={`collection ${def.label.toLowerCase()}`}
                    keywords={['collection', 'group', def.name.toLowerCase()]}
                    onSelect={createCollection(def.name, def.types)}
                  >
                    <div className="flex items-center gap-2">
                      <FolderPlus className="h-4 w-4" />
                      <span>Collection: {def.label}</span>
                    </div>
                  </CommandItem>
                ))}
                <CommandItem
                  value="create analysis ai"
                  keywords={['analysis', 'ai', 'report', 'generate']}
                  onSelect={createAnalysis}
                >
                  <div className="flex items-center gap-2">
                    <Sparkles className="h-4 w-4" />
                    <span>Create Analysis (AI)</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="export to obsidian vault notes"
                  keywords={['export', 'obsidian', 'vault', 'markdown', 'notes', 'download']}
                  onSelect={exportToObsidian}
                >
                  <div className="flex items-center gap-2">
                    <FileText className="h-4 w-4" />
                    <span>Export to Obsidian</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="run top next steps enrichers"
                  keywords={['next steps', 'enrich', 'launch', 'review']}
                  onSelect={runTopNextSteps}
                >
                  <div className="flex items-center gap-2">
                    <Play className="h-4 w-4" />
                    <span>Run top next steps</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="review all contradictions ai"
                  keywords={['contradictions', 'ai', 'review', 'conflicts', 'resolve']}
                  onSelect={reviewAllContradictions}
                >
                  <div className="flex items-center gap-2">
                    <Scale className="h-4 w-4" />
                    <span>Review all contradictions (AI)</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="build dossier subject llm"
                  keywords={['dossier', 'report', 'subject', 'profile', 'llm', 'ai']}
                  onSelect={buildDossier}
                >
                  <div className="flex items-center gap-2">
                    <FileText className="h-4 w-4" />
                    <span>Build dossier (LLM)</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="build timeline subject"
                  keywords={['timeline', 'chronology', 'subject']}
                  onSelect={launchOnSubject('individual_to_timeline', 'Timeline builder')}
                >
                  <div className="flex items-center gap-2">
                    <Clock className="h-4 w-4" />
                    <span>Build timeline</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="open review tab"
                  keywords={['review', 'merges', 'contradictions', 'next steps']}
                  onSelect={openReview}
                >
                  <div className="flex items-center gap-2">
                    <ListChecks className="h-4 w-4" />
                    <span>Open review tab</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="resolve all duplicate people merges"
                  keywords={['merge', 'duplicates', 'resolve', 'dedupe', 'candidates']}
                  onSelect={resolveAllMerges}
                >
                  <div className="flex items-center gap-2">
                    <GitMerge className="h-4 w-4" />
                    <span>Resolve all duplicate people</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="geocode all addresses coordinates"
                  keywords={['geocode', 'latitude', 'longitude', 'coordinates', 'map', 'addresses']}
                  onSelect={geocodeAll}
                >
                  <div className="flex items-center gap-2">
                    <MapPin className="h-4 w-4" />
                    <span>Geocode all addresses</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="capture map imagery all addresses satellite street view"
                  keywords={['imagery', 'satellite', 'street view', 'map', 'photos', 'addresses']}
                  onSelect={imageryAll}
                >
                  <div className="flex items-center gap-2">
                    <Camera className="h-4 w-4" />
                    <span>Capture map imagery for all addresses</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="export sketch data json"
                  keywords={['export', 'download', 'json', 'data']}
                  onSelect={exportSketchData('json')}
                >
                  <div className="flex items-center gap-2">
                    <Download className="h-4 w-4" />
                    <span>Export sketch data (JSON)</span>
                  </div>
                </CommandItem>
                <CommandItem
                  value="export sketch data csv"
                  keywords={['export', 'download', 'csv', 'spreadsheet', 'data']}
                  onSelect={exportSketchData('csv')}
                >
                  <div className="flex items-center gap-2">
                    <Download className="h-4 w-4" />
                    <span>Export sketch data (CSV)</span>
                  </div>
                </CommandItem>
              </CommandGroup>
              <WorkspaceCommands onDone={() => setOpen(false)} />
              <DeclutterCommands sketchId={sketchCtx.sketchId} onDone={() => setOpen(false)} />
              <CommandSeparator />
            </>
          )}
          {/* Navigation: every destination the removed left menu
              bar reached, always available (Track I5). */}
          <CommandGroup heading="Navigation">
            <CommandItem
              value="dashboard all investigations home"
              keywords={['dashboard', 'investigations', 'home', 'all']}
              onSelect={() => {
                navigate({ to: '/dashboard' })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Home className="h-4 w-4" />
                <span>Dashboard — All investigations</span>
              </div>
            </CommandItem>
            <CommandItem
              value="flows recipes executions"
              keywords={['flows', 'recipes', 'executions', 'runs']}
              onSelect={() => {
                navigate({ to: '/dashboard/flows' })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <GitBranch className="h-4 w-4" />
                <span>Flows</span>
              </div>
            </CommandItem>
            <CommandItem
              value="enrichers browse registry catalog"
              keywords={['enrichers', 'registry', 'catalog', 'tools', 'posture', 'keys']}
              onSelect={() => {
                navigate({ to: ENRICHERS_ROUTE })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Puzzle className="h-4 w-4" />
                <span>Enrichers: Browse registry</span>
              </div>
            </CommandItem>
            <CommandItem
              value="search entities quick open"
              keywords={['search', 'find', 'entity', 'global', 'quick open']}
              onSelect={() => {
                setOpen(false)
                openGlobalSearch()
              }}
            >
              <div className="flex items-center gap-2">
                <Search className="h-4 w-4" />
                <span>Search entities… ({shortcutLabel('globalSearch', isMac)})</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings vault api keys"
              keywords={['settings', 'vault', 'keys', 'api']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.vault })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Lock className="h-4 w-4" />
                <span>Settings: Vault</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings profile account"
              keywords={['settings', 'profile', 'account', 'user']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.profile })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <User className="h-4 w-4" />
                <span>Settings: Profile</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings display theme appearance"
              keywords={['settings', 'display', 'theme', 'appearance', 'graph']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.display })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Monitor className="h-4 w-4" />
                <span>Settings: Display</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings custom types"
              keywords={['settings', 'custom types', 'node types']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.customTypes })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Shapes className="h-4 w-4" />
                <span>Settings: Custom Types</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings enricher templates"
              keywords={['settings', 'templates', 'enricher', 'yaml']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.templates })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Settings className="h-4 w-4" />
                <span>Settings: Enricher Templates</span>
              </div>
            </CommandItem>
            <CommandItem
              value="settings keyboard shortcuts"
              keywords={['settings', 'keyboard', 'shortcuts', 'keys']}
              onSelect={() => {
                navigate({ to: SETTINGS_ROUTES.shortcuts })
                setOpen(false)
              }}
            >
              <div className="flex items-center gap-2">
                <Keyboard className="h-4 w-4" />
                <span>Settings: Keyboard Shortcuts</span>
              </div>
            </CommandItem>
          </CommandGroup>
          <CommandSeparator />
          {isLoading ? (
            <CommandSkeleton />
          ) : (
            <>
              {filteredData.investigations.length === 0 && filteredData.analyses.length === 0 ? (
                <CommandEmpty>No results found.</CommandEmpty>
              ) : (
                <>
                  {filteredData.investigations.length > 0 && (
                    <CommandGroup heading="Investigations">
                      {filteredData.investigations.map((investigation: Investigation) => (
                        <React.Fragment key={investigation.id}>
                          <CommandItem
                            onSelect={() => {
                              navigate({
                                to: '/dashboard/investigations/$investigationId',
                                params: { investigationId: investigation.id }
                              })
                              setOpen(false)
                            }}
                          >
                            <div className="flex items-center gap-2">
                              <Fingerprint className="h-4 w-4" />
                              <span className="flex-1">{investigation.name}</span>
                            </div>
                          </CommandItem>

                          {/* Show sketches for this investigation */}
                          {investigation.sketches?.map((sketch) => (
                            <CommandItem
                              key={sketch.id}
                              onSelect={() => {
                                navigate({
                                  to: '/dashboard/investigations/$investigationId/$type/$id',
                                  params: {
                                    investigationId: investigation.id,
                                    type: 'graph',
                                    id: sketch.id
                                  }
                                })
                                setOpen(false)
                              }}
                            >
                              <div className="flex items-center gap-2 pl-6">
                                <Waypoints className="h-4 w-4" />
                                <span className="flex-1">{sketch.title}</span>
                              </div>
                            </CommandItem>
                          ))}

                          {/* Show analyses for this investigation */}
                          {analysesByInvestigation[investigation.id]?.map((analysis) => (
                            <CommandItem
                              key={analysis.id}
                              onSelect={() => {
                                navigate({
                                  to: '/dashboard/investigations/$investigationId/$type/$id',
                                  params: {
                                    investigationId: investigation.id,
                                    type: 'analysis',
                                    id: analysis.id
                                  }
                                })
                                setOpen(false)
                              }}
                            >
                              <div className="flex items-center gap-2 pl-6">
                                <FileText className="h-4 w-4" />
                                <span className="flex-1">{analysis.title}</span>
                              </div>
                            </CommandItem>
                          ))}
                        </React.Fragment>
                      ))}
                    </CommandGroup>
                  )}

                </>
              )}
            </>
          )}
        </CommandList>
      </CommandDialog>
    </>
  )
}
