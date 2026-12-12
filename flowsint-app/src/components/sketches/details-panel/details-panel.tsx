'use client'

import type React from 'react'
import {
  Popover,
  PopoverContent,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger
} from '@/components/ui/popover'
import { memo, useState, useEffect, useCallback, useRef } from 'react'
import { cn } from '@/lib/utils'
import { FieldType, FormField, findActionItemByKey } from '@/lib/action-items'
import { CopyButton } from '@/components/copy'
import {
  Rocket,
  Link2,
  MousePointer,
  ArrowDownLeft,
  ChevronDown,
  ChevronRight as ChevronRightIcon,
  Lock,
  NotebookPen,
  Quote
} from 'lucide-react'
import LaunchFlow from '../launch-enricher'
import { ExcludeWrongPersonButton } from '../exclude-wrong-person'
import NodeActions from '../graph/node/actions/node-actions'
import { useParams } from '@tanstack/react-router'
import { usePermissions } from '@/hooks/use-can'
import { useGraphStore } from '@/stores/graph-store'
import { useIcon } from '@/hooks/use-icon'
import { useActionItems } from '@/hooks/use-action-items'
import { Switch } from '@/components/ui/switch'
import type { GraphNode, NodeProperties, NodeMetadata, NodeShape } from '@/types'
import { sketchService } from '@/api/sketch-service'
import { investigationRecordsService } from '@/api/investigation-records-service'
import { toast } from 'sonner'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { queryKeys } from '@/api/query-keys'
import IconPicker from '@/components/shared/icon-picker'
import Relationships from './relationships'
import NeighborsGraph from './neighbors'
import { EvidencePanel } from './evidence-panel'
import { InvestigationPanel } from './investigation-panel'
import { provenanceService } from '@/api/provenance-service'
import {
  CoverageCard,
  CreatedByCard,
  EdgeProvenanceList,
  EvidenceLinksList,
  HistoryList,
  IdentityVerificationBlock,
  PartialsBlock,
  PropertyProvenanceList,
  ProvenanceSummaryStrip,
  SeedConflictsBlock
} from './provenance-sections'
import { Circle, Square, Triangle, Hexagon } from 'lucide-react'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Slider } from '@/components/ui/slider'
import { Button } from '@/components/ui/button'
import { TagsInput } from '@/components/ui/tags-input'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { MinimalTiptapEditor } from '@/components/analyses/editor/minimal-tiptap'
import { DocumentViewer } from './document-viewer'
import { Link } from '@tanstack/react-router'
import { NotebookText } from 'lucide-react'
import type { Content } from '@tiptap/react'
import {
  useCoordinationStore,
  type InspectorTab
} from '@/stores/coordination-store'
import { openPanel } from '@/components/sketches/workspace/workspace-actions'

// ── Types ──────────────────────────────────────────────────────────────────────

type FormData = {
  nodeLabel: string
  nodeColor: string | null
  nodeIcon: string | null
  nodeImage: string | null
  nodeFlag: string | null
  nodeShape: string | null
  nodeSize: number | null
  nodeProperties: NodeProperties
  nodeMetadata: NodeMetadata
  notes: string
}

// ── Constants ─────────────────────────────────────────────────────────────────

const COLORS = [
  { name: 'default', value: null },
  { name: 'red', value: '#ef4444' },
  { name: 'orange', value: '#f97316' },
  { name: 'yellow', value: '#eab308' },
  { name: 'green', value: '#22c55e' },
  { name: 'blue', value: '#3b82f6' },
  { name: 'purple', value: '#a855f7' },
  { name: 'pink', value: '#ec4899' }
]

const NODE_SHAPES = {
  circle: Circle,
  square: Square,
  hexagon: Hexagon,
  triangle: Triangle
} satisfies Record<NodeShape, React.ComponentType<{ size?: number; className?: string }>>

// ── Helpers ───────────────────────────────────────────────────────────────────

const formatValue = (value: unknown): string => {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

const formatDate = (value: unknown): string => {
  if (!value) return '—'
  try {
    return new Date(value as string).toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    })
  } catch {
    return String(value)
  }
}

// ── Sub-components ────────────────────────────────────────────────────────────

function TitleInput({
  value,
  onChange
}: {
  value: string
  onChange: (val: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(value)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setDraft(value)
  }, [value])

  useEffect(() => {
    if (editing) inputRef.current?.focus()
  }, [editing])

  const commit = useCallback(() => {
    setEditing(false)
    if (draft !== value) onChange(draft)
  }, [draft, value, onChange])

  if (!editing) {
    return (
      <button
        onClick={() => setEditing(true)}
        className="min-w-0 flex-1 text-left"
      >
        <span className="block truncate text-2xl font-bold">
          {value || <span className="text-muted-foreground/40">Untitled</span>}
        </span>
      </button>
    )
  }

  return (
    <input
      ref={inputRef}
      type="text"
      className="w-full bg-transparent text-2xl font-bold outline-none placeholder:text-muted-foreground/40"
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') commit()
        if (e.key === 'Escape') {
          setDraft(value)
          setEditing(false)
        }
      }}
      placeholder="Untitled"
    />
  )
}

/**
 * Executed enrichers for this node (no-rerun rule): every pair
 * with an execution record is settled forever. Failed pairs
 * expose the investigator-only Retry action.
 */
function ExecutedEnrichersSection({ node }: { node: GraphNode }) {
  const { id: sketchId } = useParams({ strict: false })
  const { canEdit } = usePermissions()
  const queryClient = useQueryClient()
  const nodeUuid = node.uuid ?? ''
  const { data } = useQuery({
    queryKey: ['executed-enrichers', sketchId, nodeUuid],
    queryFn: () =>
      investigationRecordsService.listNodeExecutedEnrichers(
        sketchId as string,
        nodeUuid
      ),
    enabled: !!sketchId && !!nodeUuid
  })
  const retryMutation = useMutation({
    mutationFn: (jobId: string) =>
      investigationRecordsService.retryJob(sketchId as string, jobId),
    onSuccess: () => {
      toast.success('Retry launched.')
      queryClient.invalidateQueries({ queryKey: ['executed-enrichers', sketchId] })
      queryClient.invalidateQueries({ queryKey: ['jobs', sketchId] })
      queryClient.invalidateQueries({ queryKey: ['review-queue', sketchId] })
    },
    onError: (error: Error) =>
      toast.error(error?.message || 'Retry failed.')
  })
  const rows = data?.executed ?? []
  if (!nodeUuid || rows.length === 0) return null
  return (
    <CollapsibleSection label={`Executed enrichers (${rows.length})`} defaultOpen>
      <div className="px-6 pb-3 flex flex-col gap-1.5">
        <p className="text-xs text-muted-foreground">
          Executed pairs never re-run on identical inputs. A failed job can
          be retried here by the investigator only; a new surname variant
          makes name-searching tools available again.
        </p>
        {rows.map((row) => (
          <div
            key={`${row.enricher}-${row.target_uuid}`}
            className="flex items-center gap-2 text-sm"
          >
            <span className="font-medium truncate">{row.enricher}</span>
            <span
              className={
                row.reeligible_reason
                  ? 'text-xs text-primary'
                  : row.retryable
                    ? 'text-xs text-destructive'
                    : 'text-xs text-muted-foreground'
              }
            >
              {row.last_status ?? 'recorded'}
              {row.last_run_at
                ? ` · ${new Date(row.last_run_at).toLocaleDateString()}`
                : ''}
              {row.run_count > 1 ? ` · ${row.run_count} runs` : ''}
              {row.reeligible_reason
                ? ` · available again — ${row.reeligible_reason}`
                : ''}
            </span>
            {row.retryable && canEdit && row.job_id && (
              <Button
                size="sm"
                variant="outline"
                className="ml-auto h-6 px-2 text-xs"
                disabled={retryMutation.isPending}
                onClick={() => retryMutation.mutate(row.job_id as string)}
              >
                Retry
              </Button>
            )}
          </div>
        ))}
      </div>
    </CollapsibleSection>
  )
}

function CollapsibleSection({
  label,
  defaultOpen = true,
  noBorderTop = false,
  children
}: {
  label: string
  defaultOpen?: boolean
  noBorderTop?: boolean
  children: React.ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)

  return (
    <div className={cn(!noBorderTop && 'border-t')}>
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 px-6 py-2.5 text-sm font-medium text-muted-foreground hover:bg-muted/50 transition-colors"
      >
        {open ? (
          <ChevronDown className="size-3.5" />
        ) : (
          <ChevronRightIcon className="size-3.5" />
        )}
        {label}
      </button>
      {open && children}
    </div>
  )
}

function PropertyRow({
  label,
  copyValue,
  seeded = false,
  onCite,
  children
}: {
  label: string
  copyValue?: string
  seeded?: boolean
  /** Insert this property as a cited fact into the dossier. */
  onCite?: () => void
  children: React.ReactNode
}) {
  return (
    <div className="grid grid-cols-[40%_1fr] items-center gap-2 px-6 py-1.5 group hover:bg-muted/50 transition-colors">
      <span className="text-sm text-muted-foreground truncate flex items-center gap-1">
        {label.replace(/_/g, ' ')}
        {seeded && (
          <span title="Investigator-seeded value — enrichers cannot overwrite it">
            <Lock className="size-3 shrink-0" />
          </span>
        )}
      </span>
      <div className="min-w-0 text-sm flex items-center gap-1.5">
        <div className="min-w-0 flex-1">{children}</div>
        {onCite && (
          <button
            onClick={onCite}
            title="Add cited fact to dossier"
            className="shrink-0 opacity-0 group-hover:opacity-70 hover:opacity-100 transition-opacity"
          >
            <Quote className="size-3.5" />
          </button>
        )}
        {copyValue && (
          <CopyButton
            content={copyValue}
            className="size-3 shrink-0 opacity-0 group-hover:opacity-60 transition-opacity"
          />
        )}
      </div>
    </div>
  )
}

function PropertyInput({
  value,
  placeholder,
  onBlur
}: {
  value: string
  placeholder?: string
  onBlur: (val: string) => void
}) {
  const [draft, setDraft] = useState(value)

  useEffect(() => {
    setDraft(value)
  }, [value])

  return (
    <input
      type="text"
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => onBlur(draft)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') onBlur(draft)
      }}
      className="w-full bg-transparent outline-none placeholder:text-muted-foreground/30 focus:bg-muted/20 px-1 rounded transition-colors"
      placeholder={placeholder ?? 'Empty'}
    />
  )
}

const StatusCodeBadge = memo(({ statusCode }: { statusCode: number }) => {
  const category = Math.floor(statusCode / 100)
  const colors: Record<number, string> = {
    1: 'text-blue-600',
    2: 'text-green-600',
    3: 'text-purple-600',
    4: 'text-orange-600',
    5: 'text-red-600'
  }
  return <span className={cn('font-medium', colors[category])}>{statusCode}</span>
})
StatusCodeBadge.displayName = 'StatusCodeBadge'

const asHttpUrl = (value: unknown): string | null =>
  typeof value === 'string' && /^https?:\/\//i.test(value.trim()) ? value.trim() : null

const asDisplayText = (value: unknown): string | null => {
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value === 'string' && value.trim()) return value.trim()
  return null
}

/**
 * Photo preview at the top of the details content. Shows for Image
 * nodes (nodeProperties.url), any node with a nodeImage, and
 * Individuals carrying a photo_url. Broken/expired URLs hide the
 * preview instead of breaking the panel.
 */
function ImagePreview({ node }: { node: GraphNode }) {
  const props = node.nodeProperties ?? {}
  const isImageType = (node.nodeType ?? '').toLowerCase() === 'image'
  const url = isImageType
    ? (asHttpUrl(props.url) ?? asHttpUrl(node.nodeImage) ?? asHttpUrl(props.photo_url))
    : (asHttpUrl(node.nodeImage) ?? asHttpUrl(props.photo_url))
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    setFailed(false)
  }, [url])

  if (!url || failed) return null

  const width = asDisplayText(props.width)
  const height = asDisplayText(props.height)
  const source = asDisplayText(props.source)
  const phash = asDisplayText(props.phash)
  const duplicates = asDisplayText(props.duplicate_count)
  const metaParts: string[] = []
  if (width && height) metaParts.push(`${width}×${height}`)
  if (source) metaParts.push(source)
  if (phash) metaParts.push(`phash ${phash.length > 12 ? `${phash.slice(0, 12)}…` : phash}`)
  if (duplicates && duplicates !== '0') metaParts.push(`${duplicates} duplicates`)

  return (
    <div className="px-6 pt-4 pb-1">
      <a href={url} target="_blank" rel="noopener noreferrer" title="Open full image">
        <img
          src={url}
          alt={node.nodeLabel || 'Node image'}
          loading="lazy"
          onError={() => setFailed(true)}
          className="max-h-[220px] w-full rounded-lg border bg-muted/30 object-contain"
        />
      </a>
      {isImageType && metaParts.length > 0 && (
        <p className="pt-1.5 text-[11px] text-muted-foreground">{metaParts.join(' · ')}</p>
      )}
    </div>
  )
}

// ── Main Component ────────────────────────────────────────────────────────────

const DetailsPanel = memo(() => {
  const { id: sketchId, investigationId } = useParams({ strict: false })
  const { canEdit } = usePermissions()
  const nodesLength = useGraphStore((s) => s.nodesLength)
  const node = useGraphStore((s) => s.getCurrentNode())
  const updateNode = useGraphStore((s) => s.updateNode)
  const [openIconPicker, setOpenIconPicker] = useState(false)

  const { actionItems } = useActionItems()
  const currentNodeType = findActionItemByKey(node!.nodeType, actionItems)

  const getNodePropertyType = (propertyName: string): FieldType | undefined => {
    const field = currentNodeType?.fields.find((f: FormField) => f.name === propertyName);

    return field?.type;
  }

  const [formData, setFormData] = useState<FormData>({
    nodeLabel: '',
    nodeColor: null,
    nodeIcon: null,
    nodeImage: null,
    nodeFlag: null,
    nodeShape: null,
    nodeSize: 0,
    nodeProperties: {},
    nodeMetadata: {},
    notes: ''
  })
  const [nodeSize, setNodeSize] = useState<number>(0)

  // Refs to always read latest values without stale closures
  const formDataRef = useRef(formData)
  const nodeSizeRef = useRef(nodeSize)

  const IconComponent = useIcon(node?.nodeType as string, {
    nodeColor: node?.nodeColor,
    nodeIcon: node?.nodeIcon,
    nodeImage: node?.nodeImage
  })

  // Sync form when selected node changes
  useEffect(() => {
    if (node) {
      const {
        nodeLabel,
        nodeImage,
        nodeIcon,
        nodeFlag,
        nodeColor,
        nodeShape,
        nodeMetadata,
        nodeProperties,
        nodeSize: ns
      } = node
      const fd: FormData = {
        nodeLabel: nodeLabel || '',
        nodeProperties: nodeProperties || {},
        nodeMetadata: nodeMetadata || {},
        nodeColor,
        nodeIcon,
        nodeImage,
        nodeFlag,
        nodeShape,
        nodeSize: ns,
        notes: (nodeMetadata?.notes as string) || ''
      }
      formDataRef.current = fd
      setFormData(fd)
      nodeSizeRef.current = ns ?? 0
      setNodeSize(ns ?? 0)
    }
  }, [node])

  const queryClient = useQueryClient()

  // Provenance (Evidence/History tabs + seeded markers). Keyed by
  // durable uuid when present; the API also accepts element ids.
  const provenanceNodeId = node?.uuid ?? node?.id
  const { data: provenance, isLoading: provenanceLoading } = useQuery({
    queryKey: ['provenance', sketchId, provenanceNodeId],
    queryFn: () =>
      provenanceService.getNodeProvenance(
        sketchId as string,
        provenanceNodeId as string
      ),
    enabled: !!sketchId && !!provenanceNodeId,
    staleTime: 15_000
  })
  const seededFields = new Set(provenance?.node.seeded_fields ?? [])

  // Inspector tab is coordinated: timeline/dossier actions can
  // land the investigator on Evidence or History (Wave 3 F3).
  const inspectorTab = useCoordinationStore((s) => s.inspectorTab)
  const setInspectorTab = useCoordinationStore((s) => s.setInspectorTab)
  const requestDossierInsert = useCoordinationStore((s) => s.requestDossierInsert)

  const citeToDossier = useCallback(
    (property: string | null, rawValue: unknown) => {
      if (!node) return
      const propProv = property
        ? provenance?.properties.find((p) => p.property === property)
        : undefined
      const observation = propProv?.observations?.[0]
      const value =
        rawValue === null || rawValue === undefined
          ? null
          : Array.isArray(rawValue)
            ? rawValue.map(String).join(', ')
            : typeof rawValue === 'object'
              ? JSON.stringify(rawValue)
              : String(rawValue)
      requestDossierInsert({
        nodeId: node.id,
        nodeUuid: node.uuid ?? null,
        nodeLabel: formData.nodeLabel || node.nodeLabel,
        nodeType: node.nodeType,
        nodeIcon: (node.nodeIcon as string | null) ?? null,
        nodeImage: node.nodeImage ?? null,
        property,
        value,
        source:
          observation?.source ??
          propProv?.sources?.[0] ??
          provenance?.node.sources?.[0] ??
          null,
        sourceReportedAt: observation?.source_reported_at ?? null,
        collectedAt:
          observation?.collected_at ??
          provenance?.node.collected_at ??
          (typeof node.nodeProperties?.collected_at === 'string'
            ? node.nodeProperties.collected_at
            : null)
      })
      openPanel('notes')
    },
    [node, provenance, formData.nodeLabel, requestDossierInsert]
  )

  const updateNodeMutation = useMutation({
    mutationFn: async ({
      sketchId,
      body
    }: {
      sketchId: string
      body: { nodeId: string; updates: Partial<GraphNode> }
    }) => sketchService.updateNode(sketchId, JSON.stringify(body)),
    onSuccess: (result, variables) => {
      if (result.status === 'node updated' && node) {
        updateNode(node.id, variables.body.updates)
        if (sketchId) {
          queryClient.invalidateQueries({ queryKey: queryKeys.sketches.detail(sketchId) })
          queryClient.invalidateQueries({ queryKey: queryKeys.sketches.graph(sketchId, sketchId) })
          queryClient.invalidateQueries({ queryKey: ['provenance', sketchId] })
          queryClient.invalidateQueries({ queryKey: ['undo-stack', sketchId] })
        }
      } else {
        toast.error('Failed to update')
      }
    },
    onError: () => toast.error('Failed to save')
  })

  const saveState = useCallback(
    (fd: FormData, ns: number) => {
      if (!node || !sketchId) return
      const { notes, ...rest } = fd
      updateNodeMutation.mutate({
        sketchId,
        body: {
          nodeId: node.id,
          updates: {
            ...rest,
            nodeSize: ns,
            nodeType: node.nodeType,
            nodeMetadata: { ...rest.nodeMetadata, notes }
          } as Partial<GraphNode>
        }
      })
    },
    [node, sketchId, updateNodeMutation]
  )

  // Debounced save (for notes and slider)
  const pendingSaveRef = useRef<{ fd: FormData; ns: number } | null>(null)
  const saveTimerRef = useRef<NodeJS.Timeout | null>(null)

  const scheduleSave = useCallback(
    (fd: FormData, ns: number) => {
      pendingSaveRef.current = { fd, ns }
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current)
      saveTimerRef.current = setTimeout(() => {
        if (pendingSaveRef.current) {
          saveState(pendingSaveRef.current.fd, pendingSaveRef.current.ns)
          pendingSaveRef.current = null
        }
      }, 800)
    },
    [saveState]
  )

  // Handlers — all use refs to avoid stale closures

  const handleLabelCommit = useCallback(
    (label: string) => {
      const newFd = { ...formDataRef.current, nodeLabel: label }
      formDataRef.current = newFd
      setFormData(newFd)
      saveState(newFd, nodeSizeRef.current)
    },
    [saveState]
  )

  const handleChange = useCallback(
    <K extends keyof FormData>(key: K, value: FormData[K]) => {
      const newFd = { ...formDataRef.current, [key]: value }
      formDataRef.current = newFd
      setFormData(newFd)
      saveState(newFd, nodeSizeRef.current)
    },
    [saveState]
  )

  const handlePropertyBlur = useCallback(
    (key: string, value: string | string[] | boolean) => {
      const newFd = {
        ...formDataRef.current,
        nodeProperties: { ...formDataRef.current.nodeProperties, [key]: value }
      }
      formDataRef.current = newFd
      setFormData(newFd)
      saveState(newFd, nodeSizeRef.current)
    },
    [saveState]
  )

  const handleSizeChange = useCallback(
    (val: number) => {
      nodeSizeRef.current = val
      setNodeSize(val)
      scheduleSave(formDataRef.current, val)
    },
    [scheduleSave]
  )

  const handleNotesChange = useCallback(
    (val: Content) => {
      const notes = val as string
      const newFd = { ...formDataRef.current, notes }
      formDataRef.current = newFd
      setFormData(newFd)
      scheduleSave(newFd, nodeSizeRef.current)
    },
    [scheduleSave]
  )

  const handleIconSelect = useCallback(
    (_iconType: string, iconName: string | null) => {
      const newFd = { ...formDataRef.current, nodeIcon: iconName }
      formDataRef.current = newFd
      setFormData(newFd)
      saveState(newFd, nodeSizeRef.current)
    },
    [saveState]
  )

  const copyField = (value: any): string | undefined => {
    if (typeof value === 'string') 
      return value
    else if (Array.isArray(value) && value.length > 0)
      return value.join(',')
    else 
      return undefined
  }

  // ── Empty state ─────────────────────────────────────────────────────────────

  if (!node) {
    return (
      <div className="flex flex-col items-center justify-center h-full p-8">
        <MousePointer className="h-5 w-5 text-muted-foreground/40 mb-3" />
        <p className="text-[13px] text-muted-foreground/60">Select a node</p>
      </div>
    )
  }

  const isDocument = (node.nodeType ?? '').toLowerCase() === 'document'
  const propertiesFields = Object.entries(formData.nodeProperties).filter(
    ([key]) =>
      !isDocument ||
      !['content', 'content_format', 'description'].includes(key)
  )
  const metadataFields = Object.entries(formData.nodeMetadata).filter(([key]) => key !== 'notes')

  // ── Render ──────────────────────────────────────────────────────────────────

  return (
    <div className="flex flex-col h-full overflow-hidden bg-background">
      {/* Hero */}
      <div className="px-6 pt-5 pb-4 space-y-3 shrink-0">
        <div className="flex items-start gap-3">
          {canEdit ? (
            <button
              onClick={() => setOpenIconPicker(true)}
              className="shrink-0 mt-1.5 hover:opacity-70 transition-opacity"
            >
              <IconComponent size={24} />
            </button>
          ) : (
            <div className="shrink-0 mt-1.5"><IconComponent size={24} /></div>
          )}
          {canEdit ? (
            <TitleInput value={formData.nodeLabel} onChange={handleLabelCommit} />
          ) : (
            <span className="min-w-0 flex-1 text-2xl font-bold truncate">{formData.nodeLabel}</span>
          )}
          <div className="shrink-0 mt-0.5">
            <NodeActions node={node} />
          </div>
        </div>
        <span className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium bg-muted text-muted-foreground">
          {node.nodeType}
        </span>
        {node.nodeType?.toLowerCase() === 'individual' &&
          (formData.nodeProperties.legal_name ||
            formData.nodeProperties.preferred_name ||
            (Array.isArray(formData.nodeProperties.aliases) &&
              formData.nodeProperties.aliases.length > 0)) && (
            <div className="rounded-lg border bg-card px-3 py-2 space-y-1 text-[12px] leading-relaxed">
              {formData.nodeProperties.legal_name && (
                <p>
                  <span className="text-muted-foreground">Legal name: </span>
                  <span className="font-medium">{String(formData.nodeProperties.legal_name)}</span>
                  {formData.nodeProperties.legal_name_source && (
                    <span className="text-muted-foreground">
                      {' '}
                      (
                      {String(formData.nodeProperties.legal_name_source) === 'mycase'
                        ? 'court record'
                        : 'marriage license'}
                      )
                    </span>
                  )}
                </p>
              )}
              {formData.nodeProperties.preferred_name && (
                <p>
                  <span className="text-muted-foreground">Preferred name: </span>
                  <span className="font-medium">
                    {String(formData.nodeProperties.preferred_name)}
                  </span>
                </p>
              )}
              {Array.isArray(formData.nodeProperties.aliases) &&
                formData.nodeProperties.aliases.length > 0 && (
                  <p>
                    <span className="text-muted-foreground">Also known as: </span>
                    {formData.nodeProperties.aliases.map(String).join(', ')}
                  </p>
                )}
            </div>
          )}
      </div>

      {/* Enrich CTA */}
      {canEdit && (
        <div className="px-6 pb-4 shrink-0 flex flex-wrap items-center gap-2">
          <LaunchFlow values={[node.id]} type={node.nodeType}>
            <Button className="rounded-full h-8 gap-1.5 px-4 text-sm" size="sm">
              <Rocket className="size-3.5" strokeWidth={1.7} />
              Enrich
            </Button>
          </LaunchFlow>
          <Button
            className="rounded-full h-8 gap-1.5 px-4 text-sm"
            size="sm"
            variant="outline"
            title="Insert a cited fact for this entity into the current analysis"
            onClick={() => citeToDossier(null, null)}
          >
            <NotebookPen className="size-3.5" strokeWidth={1.7} />
            Add to dossier
          </Button>
          {node.nodeType?.toLowerCase() === 'individual' &&
            String(formData.nodeProperties.investigation_role ?? '') !==
              'primary_subject' &&
            sketchId && (
              <ExcludeWrongPersonButton
                sketchId={sketchId as string}
                nodeId={node.id}
                personLabel={formData.nodeLabel}
              />
            )}
        </div>
      )}

      {/* Tabs: Details | Evidence | History (provenance inspector) */}
      <Tabs
        value={inspectorTab}
        onValueChange={(v) => setInspectorTab(v as InspectorTab)}
        className="flex-1 min-h-0 flex flex-col overflow-hidden gap-0"
      >
        <div className="px-3 pb-0 shrink-0 border-b">
          <TabsList className="w-full h-9 bg-transparent rounded-none p-0 gap-0">
            <TabsTrigger
              value="details"
              className="flex-1 rounded-none border-0 border-b-2 border-transparent data-[state=active]:border-foreground data-[state=active]:bg-transparent data-[state=active]:shadow-none text-xs h-full"
            >
              Details
            </TabsTrigger>
            <TabsTrigger
              value="evidence"
              className="flex-1 rounded-none border-0 border-b-2 border-transparent data-[state=active]:border-foreground data-[state=active]:bg-transparent data-[state=active]:shadow-none text-xs h-full"
            >
              Evidence
            </TabsTrigger>
            <TabsTrigger
              value="history"
              className="flex-1 rounded-none border-0 border-b-2 border-transparent data-[state=active]:border-foreground data-[state=active]:bg-transparent data-[state=active]:shadow-none text-xs h-full"
            >
              History
            </TabsTrigger>
          </TabsList>
        </div>

        {/* Details tab */}
        <TabsContent value="details" className="flex-1 min-h-0 overflow-y-auto mt-0 pb-6">
          {provenance && <ProvenanceSummaryStrip prov={provenance} />}
          <ImagePreview node={node} />
          {isDocument && <DocumentViewer node={node} />}
          {(node.nodeType ?? '').toLowerCase() === 'individual' &&
            typeof formData.nodeProperties.dossier_analysis_id === 'string' &&
            formData.nodeProperties.dossier_analysis_id && (
              <div className="px-6 pt-4">
                <Link
                  to="/dashboard/investigations/$investigationId/$type/$id"
                  params={{
                    investigationId: investigationId as string,
                    type: 'analysis',
                    id: formData.nodeProperties.dossier_analysis_id
                  }}
                  className="flex items-center gap-2 rounded-lg border bg-card px-3 py-2 text-[13px] hover:bg-muted/50 transition-colors"
                >
                  <NotebookText className="size-4 shrink-0 text-muted-foreground" />
                  <span className="flex-1">
                    <span className="font-medium">Dossier</span>
                    <span className="text-muted-foreground">
                      {' '}
                      — saved in the analysis area
                      {formData.nodeProperties.dossier_generated_at
                        ? ` · ${String(formData.nodeProperties.dossier_generated_at).slice(0, 10)}`
                        : ''}
                    </span>
                  </span>
                </Link>
              </div>
            )}
          {(node.nodeType ?? '').toLowerCase() === 'individual' && (
            <InvestigationPanel node={node} />
          )}
          <ExecutedEnrichersSection node={node} />
          <CollapsibleSection label="Properties" defaultOpen noBorderTop>
            {propertiesFields.length > 0 ? (
              propertiesFields.map(([key, value]) => (
                <PropertyRow
                  key={key}
                  label={key}
                  copyValue={copyField(value)}
                  seeded={seededFields.has(key)}
                  onCite={canEdit ? () => citeToDossier(key, value) : undefined}
                >
                  {typeof value === 'boolean' ? (
                    canEdit ? (
                      <Switch
                        checked={value}
                        onCheckedChange={(checked) => handlePropertyBlur(key, checked)}
                        className="scale-75"
                      />
                    ) : (
                      <span className="text-muted-foreground">{value ? 'Yes' : 'No'}</span>
                    )
                  ) : typeof value === 'number' ? (
                    <StatusCodeBadge statusCode={value} />
                  ) : typeof value === 'string' && value.startsWith('https://') ? (
                    <a
                      href={value}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-muted-foreground hover:text-foreground flex items-center gap-1 transition-colors"
                    >
                      <Link2 className="size-3 shrink-0" />
                      <span className="truncate">{new URL(value).hostname}</span>
                    </a>
                  ) : value && typeof value === 'object' && value.constructor === Object ? (
                    <PopoverProperty label={key} property={value as object} />
                  ) : getNodePropertyType(key) === 'list' ? (
                    canEdit ? (
                      <TagsInput
                        value={value || []}
                        onChange={(tags) => handlePropertyBlur(key, tags)}
                        orientation='vertical'
                        placeholder={value?.length === 0 ? "Empty" : `Enter ${key.toLowerCase()}`}
                      />
                    ) : (
                      <span className="text-muted-foreground truncate">{Array.isArray(value) ? value.join(', ') : formatValue(value)}</span>
                    )
                  ) : canEdit ? (
                    <PropertyInput
                      value={String(value || '')}
                      onBlur={(val) => handlePropertyBlur(key, val)}
                    />
                  ) : (
                    <span className="text-muted-foreground truncate">{formatValue(value)}</span>
                  )}
                </PropertyRow>
              ))
            ) : (
              <p className="px-6 py-2 text-sm text-muted-foreground/40">No properties</p>
            )}
          </CollapsibleSection>

          <CollapsibleSection label="Notes" defaultOpen>
            <div className="min-h-[120px]">
              <MinimalTiptapEditor
                value={formData.notes}
                onChange={canEdit ? handleNotesChange : undefined}
                output="html"
                placeholder={canEdit ? "Write something..." : ""}
                showToolbar={false}
                editorContentClassName="px-6 py-3 !max-w-none prose-sm"
                immediatelyRender={false}
                editable={canEdit}
              />
            </div>
          </CollapsibleSection>

          {metadataFields.length > 0 && (
            <CollapsibleSection label="Metadata" defaultOpen={false}>
              {metadataFields.map(([key, value]) => (
                <PropertyRow
                  key={key}
                  label={key}
                  copyValue={typeof value === 'string' ? value : undefined}
                >
                  <span className="text-muted-foreground truncate">
                    {key.includes('_at') || key.includes('date')
                      ? formatDate(value)
                      : formatValue(value)}
                  </span>
                </PropertyRow>
              ))}
            </CollapsibleSection>
          )}
          <CollapsibleSection label="Relations" defaultOpen={false}>
            <div className="p-4">
              <Relationships
                sketchId={sketchId as string}
                nodeId={node.id}
                nodeLength={nodesLength}
              />
            </div>
          </CollapsibleSection>

          <CollapsibleSection label="Neighbors" defaultOpen={false}>
            <div className="h-64">
              <NeighborsGraph
                sketchId={sketchId as string}
                currentNode={node}
                nodeLength={nodesLength}
              />
            </div>
          </CollapsibleSection>

          {canEdit && (
            <CollapsibleSection label="Style" defaultOpen={false}>
              <PropertyRow label={`Size (${nodeSize})`}>
                <Slider
                  value={[nodeSize]}
                  onValueChange={([val]) => handleSizeChange(val)}
                  min={0}
                  max={100}
                  step={1}
                />
              </PropertyRow>

              <PropertyRow label="Color">
                <div className="flex items-center gap-1.5 flex-wrap">
                  {COLORS.map((color) => (
                    <button
                      key={color.name}
                      onClick={() => handleChange('nodeColor', color.value)}
                      className={cn(
                        'w-4 h-4 rounded-full transition-all',
                        color.value ? '' : 'bg-muted-foreground/20',
                        formData.nodeColor === color.value &&
                          'ring-1 ring-offset-1 ring-offset-background ring-foreground/40'
                      )}
                      style={color.value ? { backgroundColor: color.value } : undefined}
                    />
                  ))}
                </div>
              </PropertyRow>

              <PropertyRow label="Shape">
                <ToggleGroup
                  onValueChange={(value) => handleChange('nodeShape', value || null)}
                  type="single"
                  size="sm"
                  defaultValue={node.nodeShape || 'circle'}
                  variant="outline"
                  className="shadow-none!"
                >
                  {(
                    Object.entries(NODE_SHAPES) as [NodeShape, (typeof NODE_SHAPES)[NodeShape]][]
                  ).map(([shape, Icon]) => (
                    <ToggleGroupItem key={shape} value={shape} aria-label={shape}>
                      <Icon size={14} />
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              </PropertyRow>

              <PropertyRow label="Icon">
                <button
                  onClick={() => setOpenIconPicker(true)}
                  className="text-sm text-muted-foreground hover:text-foreground transition-colors"
                >
                  {formData.nodeIcon || 'Default'}
                </button>
              </PropertyRow>

              <PropertyRow label="Image">
                <PropertyInput
                  value={formData.nodeImage || ''}
                  placeholder="URL..."
                  onBlur={(val) => {
                    const newFd = { ...formDataRef.current, nodeImage: val || null }
                    formDataRef.current = newFd
                    setFormData(newFd)
                    saveState(newFd, nodeSizeRef.current)
                  }}
                />
              </PropertyRow>
            </CollapsibleSection>
          )}
        </TabsContent>

        {/* Evidence tab: provenance first, linked evidence after */}
        <TabsContent value="evidence" className="flex-1 min-h-0 overflow-y-auto mt-0 pb-6">
          {provenanceLoading && (
            <p className="px-6 py-4 text-xs text-muted-foreground">
              Loading provenance…
            </p>
          )}
          {provenance && (
            <>
              <div className="pt-3">
                <CreatedByCard prov={provenance} />
              </div>
              <IdentityVerificationBlock
                verification={provenance.identity_verification}
              />
              <SeedConflictsBlock conflicts={provenance.seed_conflicts} />
              <PropertyProvenanceList properties={provenance.properties} />
              <PartialsBlock partials={provenance.partials} />
              <EdgeProvenanceList edges={provenance.edges} />
              <EvidenceLinksList evidence={provenance.evidence} />
            </>
          )}
          {!provenanceLoading && !provenance && (
            <p className="px-6 py-4 text-xs text-muted-foreground">
              Provenance unavailable for this entity.
            </p>
          )}
          <EvidencePanel
            targetType="node"
            targetUuid={node.uuid ?? ''}
            targetLabel={node.nodeLabel || 'this entity'}
          />
        </TabsContent>

        {/* History tab: coverage summary + chronological audit */}
        <TabsContent value="history" className="flex-1 min-h-0 overflow-y-auto mt-0 pb-6">
          {provenanceLoading && (
            <p className="px-6 py-4 text-xs text-muted-foreground">
              Loading history…
            </p>
          )}
          {provenance && (
            <>
              <CoverageCard coverage={provenance.coverage} />
              <HistoryList events={provenance.history} />
            </>
          )}
          {!provenanceLoading && !provenance && (
            <p className="px-6 py-4 text-xs text-muted-foreground">
              History unavailable for this entity.
            </p>
          )}
        </TabsContent>
      </Tabs>

      <IconPicker
        // @ts-ignore
        onIconChange={handleIconSelect}
        open={openIconPicker}
        setOpen={setOpenIconPicker}
        iconType={null}
      />
    </div>
  )
})

DetailsPanel.displayName = 'DetailsPanel'

export default DetailsPanel
export { StatusCodeBadge }

export const PopoverProperty = ({ label, property }: { label: string; property: object }) => {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button className="h-6 flex items-end text-xs cursor-pointer">
          <ArrowDownLeft className="h-3 w-3 opacity-60" />{' '}
          <span className="underline">{label}</span>
        </button>
      </PopoverTrigger>
      <PopoverContent className="mr-4">
        <PopoverHeader>
          <PopoverTitle>{label}</PopoverTitle>
          {Object.entries(property).map(([key, value]) => (
            <div key={key}>
              {key} : {JSON.stringify(value)}
            </div>
          ))}
        </PopoverHeader>
      </PopoverContent>
    </Popover>
  )
}
