/**
 * Keyboard triage mode for the Review workspace.
 *
 * One decision at a time across every review queue (merges,
 * contradictions, relationship suggestions, shared identifiers,
 * next steps/promotions, flagged leads, failed jobs) with
 * J/K navigation, A/R/M/P/E actions, range multi-select bulk
 * decisions, age/stale indicators, and inline evidence. Every
 * action calls the same backend services as the list view —
 * triage changes presentation and keyboard flow only, never
 * decision semantics. Decisions land in Activity server-side;
 * merges and exclusions offer Undo through the undo service.
 */
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { toast } from 'sonner'
import {
  ArrowDown,
  ArrowUp,
  Check,
  GitMerge,
  Keyboard,
  List,
  Loader2,
  RotateCcw,
  Sparkles,
  UserPlus,
  UserX,
  X
} from 'lucide-react'
import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { enricherService } from '@/api/enricher-service'
import { exclusionService } from '@/api/exclusion-service'
import { undoService } from '@/api/undo-service'
import {
  investigationRecordsService,
  type EnrichmentJob,
  type MergeCandidate,
  type ReviewQueue
} from '@/api/investigation-records-service'
import {
  QUEUE_LABELS,
  QUEUE_ORDER,
  actionHint,
  buildTriageQueues,
  bulkEligible,
  contradictionAcceptPlan,
  contradictionKeyOf,
  formatAge,
  isStale,
  keyActionFor,
  promotableHolder,
  sortItems,
  type TriageAction,
  type TriageItem,
  type TriageQueueId,
  type TriageSortMode
} from './triage-queue'

/** Age chip shared with the list view; stale (>7d) reads amber. */
export const AgeBadge = memo(
  ({ firstSeenAt, now }: { firstSeenAt: string | null; now?: number }) => {
    const label = formatAge(firstSeenAt, now)
    if (!label) return null
    const stale = isStale(firstSeenAt, now)
    return (
      <Badge
        variant="outline"
        className={`text-[10px] px-1.5 py-0 shrink-0 ${
          stale
            ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/40'
            : 'text-muted-foreground'
        }`}
        title={
          firstSeenAt
            ? `Evidence first seen ${new Date(firstSeenAt).toLocaleString()}`
            : undefined
        }
      >
        {label}
        {stale ? ' · stale' : ''}
      </Badge>
    )
  }
)

const KIND_LABELS: Record<TriageItem['kind'], string> = {
  merge: 'Merge candidate',
  contradiction: 'Contradiction',
  relationship: 'Relationship suggestion',
  shared_identifier: 'Shared identifier',
  next_step: 'Next step',
  flagged: 'Flagged lead',
  failed_job: 'Failed job'
}

const RELATIONSHIP_LABELS = [
  'ASSOCIATED_WITH',
  'RELATED_TO',
  'SPOUSE_OF',
  'SIBLING_OF',
  'PARENT_OF',
  'CHILD_OF',
  'ROOMMATE_OF'
]

const isEditableTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  const tag = target.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
}

interface ActionResult {
  decided: boolean
  message: string
  undoKinds?: string[]
  graphChanged?: boolean
}

interface ExcludeState {
  itemKey: string
  stage: 'choose' | 'confirm'
  targetUuid: string | null
  targetLabel: string
}

export const TriageMode = memo(function TriageMode({
  sketchId,
  queue,
  candidates,
  jobs,
  canEdit,
  onReload,
  onExit
}: {
  sketchId: string
  queue: ReviewQueue | null
  candidates: MergeCandidate[]
  jobs: EnrichmentJob[]
  canEdit: boolean
  onReload: () => Promise<void>
  onExit: () => void
}) {
  const refreshGraph = useGraphControls((s) => s.refetchGraph)
  const centerOnNode = useGraphControls((s) => s.centerOnNode)
  const setSelectedNodes = useGraphStore((s) => s.setSelectedNodes)
  const setCurrentNodeId = useGraphStore((s) => s.setCurrentNodeId)

  const [activeQueue, setActiveQueue] = useState<TriageQueueId>('all')
  const [sortMode, setSortMode] = useState<TriageSortMode>('queue')
  const [currentKey, setCurrentKey] = useState<string | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [decided, setDecided] = useState<Set<string>>(new Set())
  const [skipped, setSkipped] = useState<Set<string>>(new Set())
  const [expanded, setExpanded] = useState(false)
  const [helpOpen, setHelpOpen] = useState(false)
  const [excludeState, setExcludeState] = useState<ExcludeState | null>(null)
  const [busy, setBusy] = useState(false)
  const [bulkProgress, setBulkProgress] = useState<{ done: number; total: number } | null>(null)
  const [labelByKey, setLabelByKey] = useState<Record<string, string>>({})
  const [now, setNow] = useState(() => Date.now())
  const containerRef = useRef<HTMLDivElement>(null)
  const helpClosedAtRef = useRef(0)

  const handleHelpOpenChange = useCallback((open: boolean) => {
    setHelpOpen(open)
    if (!open) {
      helpClosedAtRef.current = Date.now()
      // Radix returns focus to the (nonexistent) trigger; restore it to
      // the triage container so keyboard control survives the dialog.
      setTimeout(() => containerRef.current?.focus(), 0)
    }
  }, [])

  const queues = useMemo(
    () => buildTriageQueues(queue, candidates, jobs),
    [queue, candidates, jobs]
  )

  const items = useMemo(() => {
    const base = queues[activeQueue].filter((item) => !decided.has(item.key))
    const sorted = sortItems(base, sortMode)
    // Skipped items sink to the end but stay reachable.
    return [
      ...sorted.filter((item) => !skipped.has(item.key)),
      ...sorted.filter((item) => skipped.has(item.key))
    ]
  }, [queues, activeQueue, sortMode, decided, skipped])

  const currentIndex = useMemo(() => {
    const found = items.findIndex((item) => item.key === currentKey)
    return found >= 0 ? found : 0
  }, [items, currentKey])
  const current: TriageItem | null = items[currentIndex] ?? null

  useEffect(() => {
    setNow(Date.now())
    containerRef.current?.focus()
  }, [])

  useEffect(() => {
    setDecided(new Set())
    setSkipped(new Set())
    setSelected(new Set())
    setCurrentKey(null)
  }, [sketchId])

  const focusNodes = useCallback(
    (uuids: string[], center: boolean) => {
      if (uuids.length === 0) return
      const nodes = useGraphStore.getState().nodes as Array<Record<string, unknown>>
      const found = nodes.filter((node) => {
        const uuid =
          (node.uuid as string | undefined) ??
          ((node.nodeProperties as Record<string, unknown> | undefined)?.uuid as
            | string
            | undefined)
        return uuid !== undefined && uuids.includes(uuid)
      })
      if (found.length === 0) return
      setSelectedNodes(found as never)
      if (center) {
        const first = found[0]
        setCurrentNodeId(first.id as string)
        if (typeof first.x === 'number' && typeof first.y === 'number') {
          centerOnNode(first.x, first.y)
        }
      }
    },
    [centerOnNode, setCurrentNodeId, setSelectedNodes]
  )

  // Highlight the current item's nodes as the cursor moves.
  useEffect(() => {
    if (current) focusNodes(current.nodeUuids, false)
  }, [current?.key]) // eslint-disable-line react-hooks/exhaustive-deps

  const moveTo = useCallback(
    (index: number) => {
      const clamped = Math.max(0, Math.min(items.length - 1, index))
      const target = items[clamped]
      if (target) {
        setCurrentKey(target.key)
        setExpanded(false)
        setExcludeState(null)
      }
    },
    [items]
  )

  const advanceAfterDecision = useCallback(
    (decidedKey: string) => {
      const remaining = items.filter((item) => item.key !== decidedKey)
      const next = remaining[currentIndex] ?? remaining[currentIndex - 1] ?? null
      setCurrentKey(next?.key ?? null)
      setExpanded(false)
      setExcludeState(null)
    },
    [items, currentIndex]
  )

  const doUndo = useCallback(
    async (actionId: string, itemKey: string) => {
      try {
        const result = await undoService.undo(sketchId, actionId)
        toast.success(`Undone: ${result.action.label}`)
        setDecided((prev) => {
          const next = new Set(prev)
          next.delete(itemKey)
          return next
        })
        refreshGraph?.()
        await onReload()
      } catch (error) {
        toast.error(error instanceof Error ? error.message : 'Undo failed.')
      }
    },
    [sketchId, onReload, refreshGraph]
  )

  const toastWithUndo = useCallback(
    async (message: string, itemKey: string, undoKinds?: string[]) => {
      if (!undoKinds || undoKinds.length === 0) {
        toast.success(message)
        return
      }
      try {
        const stack = await undoService.getStack(sketchId)
        const top = stack.undo
        const fresh =
          top?.created_at != null &&
          Date.now() - Date.parse(top.created_at) < 180_000
        if (top && fresh && undoKinds.includes(top.kind)) {
          toast.success(message, {
            // Undo needs time to be noticed and clicked.
            duration: 12_000,
            action: {
              label: 'Undo',
              onClick: () => void doUndo(top.id, itemKey)
            }
          })
          return
        }
      } catch {
        // Undo lookup is best-effort; the decision already landed.
      }
      toast.success(message)
    },
    [sketchId, doUndo]
  )

  /** Run one decision; returns what happened (no toasts here). */
  const runActionCore = useCallback(
    async (item: TriageItem, action: TriageAction): Promise<ActionResult> => {
      switch (item.kind) {
        case 'merge': {
          const candidate = item.merge as MergeCandidate
          if (action === 'accept') {
            const result = await investigationRecordsService.decideMergeCandidate(
              sketchId,
              candidate.id,
              true
            )
            return {
              decided: true,
              message:
                result.status === 'executed'
                  ? 'Merge executed.'
                  : `Merge ${result.status.replace('_', ' ')} — see the candidate for details.`,
              undoKinds: result.status === 'executed' ? ['merge_execution'] : undefined,
              graphChanged: result.status === 'executed'
            }
          }
          if (action === 'reject') {
            await investigationRecordsService.decideMergeCandidate(
              sketchId,
              candidate.id,
              false
            )
            return { decided: true, message: 'Candidate rejected.' }
          }
          break
        }
        case 'contradiction': {
          const contradiction = item.contradiction as NonNullable<TriageItem['contradiction']>
          const key = contradictionKeyOf(contradiction)
          if (!key) throw new Error('Contradiction has no stable key.')
          if (action === 'merge') {
            await investigationRecordsService.resolveContradiction(
              sketchId,
              key,
              'propose_merge'
            )
            return { decided: true, message: 'Merge proposed for review.', graphChanged: true }
          }
          if (action === 'accept') {
            const plan = contradictionAcceptPlan(contradiction)
            if (plan.type === 'resolve') {
              await investigationRecordsService.resolveContradiction(
                sketchId,
                key,
                plan.action,
                plan.value
              )
              return {
                decided: true,
                message:
                  plan.action === 'accept_value'
                    ? 'Recommended value accepted.'
                    : plan.action === 'propose_merge'
                      ? 'Merge proposed for review.'
                      : 'Marked as distinct people.',
                graphChanged: true
              }
            }
            if (plan.type === 'run_enricher') {
              const targetUuid =
                contradiction.kind === 'identity_conflict'
                  ? contradiction.node_a_uuid
                  : contradiction.node_uuid
              const nodes = useGraphStore.getState().nodes as Array<Record<string, unknown>>
              const node = nodes.find(
                (n) =>
                  n.uuid === targetUuid ||
                  (n.nodeProperties as Record<string, unknown> | undefined)?.uuid ===
                    targetUuid
              )
              if (!node) throw new Error('Target node not found in this sketch.')
              await enricherService.launch(
                plan.enricher,
                JSON.stringify({ node_ids: [node.id], sketch_id: sketchId })
              )
              return { decided: true, message: `Enricher ${plan.enricher} launched.` }
            }
            if (plan.type === 'ai_review') {
              await investigationRecordsService.reviewContradiction(sketchId, key)
              return {
                decided: false,
                message: 'AI review complete — press A to apply its recommendation.'
              }
            }
            return {
              decided: false,
              message: 'AI verdict is ambiguous — inspect with Enter and decide manually.'
            }
          }
          break
        }
        case 'relationship': {
          const suggestion = item.relationship as NonNullable<TriageItem['relationship']>
          if (action === 'accept') {
            const label = labelByKey[item.key] ?? suggestion.proposed_label
            await investigationRecordsService.acceptRelationshipSuggestion(
              sketchId,
              suggestion.node_a_uuid,
              suggestion.node_b_uuid,
              label
            )
            return {
              decided: true,
              message: `Relationship created as ${label.replace(/_/g, ' ')} (reported, unverified).`,
              graphChanged: true
            }
          }
          if (action === 'reject') {
            await investigationRecordsService.dismissSuggestion(
              sketchId,
              suggestion.key,
              'relationship'
            )
            return { decided: true, message: 'Suggestion ignored. It will not reappear.', graphChanged: true }
          }
          break
        }
        case 'shared_identifier': {
          const shared = item.sharedIdentifier as NonNullable<TriageItem['sharedIdentifier']>
          if (action === 'promote') {
            const holder = promotableHolder(shared, item.recommendedHolderUuid)
            if (!holder) return { decided: false, message: 'No holder can be promoted.' }
            await investigationRecordsService.designateSubject(sketchId, {
              node_uuid: holder.uuid,
              role: 'family_member',
              notes: 'Promoted from review triage (shared identifier)'
            })
            return {
              decided: true,
              message: `${holder.label} designated as family member.`,
              graphChanged: true
            }
          }
          if (action === 'reject') {
            const result = await investigationRecordsService.dismissSuggestion(
              sketchId,
              shared.key,
              'shared_identifier'
            )
            return {
              decided: true,
              message:
                result.possible_connection_edges_removed > 0
                  ? 'Ignored — possible-connection annotation removed.'
                  : 'Ignored. It will not reappear.',
              graphChanged: true
            }
          }
          break
        }
        case 'next_step': {
          const step = item.nextStep as NonNullable<TriageItem['nextStep']>
          const stepAction = step.action
          if (action === 'accept' || action === 'promote') {
            if (stepAction?.type === 'promote' || action === 'promote') {
              const nodeUuid =
                stepAction?.type === 'promote' ? stepAction.node_uuid : step.node_uuid
              if (!nodeUuid) return { decided: false, message: 'Step has no target node.' }
              await investigationRecordsService.designateSubject(sketchId, {
                node_uuid: nodeUuid,
                role: 'family_member',
                notes: 'Promoted from review triage (next steps)'
              })
              return {
                decided: true,
                message: `${step.label ?? 'Node'} designated as family member.`,
                graphChanged: true
              }
            }
            if (stepAction?.type === 'retry_job') {
              await investigationRecordsService.retryJob(sketchId, stepAction.job_id)
              return { decided: true, message: 'Enrichment re-launched.' }
            }
            if (stepAction?.type === 'open_review') {
              setActiveQueue(stepAction.section === 'merges' ? 'merge' : 'contradiction')
              return { decided: false, message: 'Opened the queue.' }
            }
            const enricher =
              stepAction?.type === 'launch_enricher' ? stepAction.enricher : step.enricher
            const nodeId =
              stepAction?.type === 'launch_enricher' ? stepAction.node_id : step.node_id
            if (!enricher || !nodeId)
              return { decided: false, message: 'Step is not directly runnable.' }
            await enricherService.launch(
              enricher,
              JSON.stringify({ node_ids: [nodeId], sketch_id: sketchId })
            )
            return { decided: true, message: `Enricher ${enricher} launched.` }
          }
          break
        }
        case 'failed_job': {
          if (action === 'accept') {
            await investigationRecordsService.retryJob(
              sketchId,
              (item.failedJob as EnrichmentJob).id
            )
            return { decided: true, message: 'Enrichment re-launched.' }
          }
          break
        }
        default:
          break
      }
      return { decided: false, message: 'Nothing to do for this item.' }
    },
    [sketchId, labelByKey]
  )

  const runSingle = useCallback(
    async (item: TriageItem, action: TriageAction) => {
      if (!canEdit && action !== 'details' && action !== 'skip') {
        toast.info('Read-only access — decisions are disabled.')
        return
      }
      if (action === 'skip') {
        setSkipped((prev) => new Set(prev).add(item.key))
        moveTo(currentIndex + 1)
        return
      }
      if (action === 'details') {
        setExpanded((prev) => !prev)
        focusNodes(item.nodeUuids, true)
        return
      }
      if (action === 'exclude') {
        if (item.kind === 'merge') {
          setExcludeState({
            itemKey: item.key,
            stage: 'choose',
            targetUuid: null,
            targetLabel: ''
          })
        } else if (item.kind === 'flagged' && item.flagged?.node_uuid) {
          setExcludeState({
            itemKey: item.key,
            stage: 'confirm',
            targetUuid: item.flagged.node_uuid,
            targetLabel: item.flagged.label
          })
        }
        return
      }
      setBusy(true)
      try {
        const result = await runActionCore(item, action)
        if (result.decided) {
          setDecided((prev) => new Set(prev).add(item.key))
          setSelected((prev) => {
            const next = new Set(prev)
            next.delete(item.key)
            return next
          })
          advanceAfterDecision(item.key)
        }
        await toastWithUndo(result.message, item.key, result.undoKinds)
        if (result.graphChanged) refreshGraph?.()
        await onReload()
      } catch (error) {
        toast.error(error instanceof Error ? error.message : 'Decision failed.')
      } finally {
        setBusy(false)
        containerRef.current?.focus()
      }
    },
    [
      canEdit,
      currentIndex,
      moveTo,
      focusNodes,
      runActionCore,
      advanceAfterDecision,
      toastWithUndo,
      onReload,
      refreshGraph
    ]
  )

  const runBulk = useCallback(
    async (action: TriageAction) => {
      if (!canEdit) {
        toast.info('Read-only access — decisions are disabled.')
        return
      }
      const selectedItems = items.filter((item) => selected.has(item.key))
      const eligible = bulkEligible(selectedItems, action)
      if (eligible.length === 0) {
        toast.info('No selected items can take that action.')
        return
      }
      setBusy(true)
      setBulkProgress({ done: 0, total: eligible.length })
      let succeeded = 0
      let failed = 0
      let graphChanged = false
      for (const item of eligible) {
        try {
          const result = await runActionCore(item, action)
          if (result.decided) {
            succeeded += 1
            if (result.graphChanged) graphChanged = true
            setDecided((prev) => new Set(prev).add(item.key))
          }
        } catch {
          failed += 1
        }
        setBulkProgress((prev) =>
          prev ? { done: prev.done + 1, total: prev.total } : prev
        )
      }
      const ineligible = selectedItems.length - eligible.length
      toast.success(
        `Bulk ${action}: ${succeeded} decided` +
          (ineligible > 0 ? `, ${ineligible} not eligible` : '') +
          (failed > 0 ? `, ${failed} failed` : '') +
          '.'
      )
      setSelected(new Set())
      setBulkProgress(null)
      setBusy(false)
      if (graphChanged) refreshGraph?.()
      await onReload()
      containerRef.current?.focus()
    },
    [canEdit, items, selected, runActionCore, onReload, refreshGraph]
  )

  const confirmExclude = useCallback(async () => {
    if (!excludeState?.targetUuid || !current) return
    setBusy(true)
    try {
      const result = await exclusionService.create(sketchId, {
        node_id: excludeState.targetUuid,
        reason: `Wrong person — not the subject (${excludeState.targetLabel})`
      })
      setDecided((prev) => new Set(prev).add(current.key))
      advanceAfterDecision(current.key)
      await toastWithUndo(
        `Excluded ${excludeState.targetLabel}: ${result.deleted_node_count} node(s) soft-deleted; fingerprint blocked.`,
        current.key,
        ['exclusion_create']
      )
      refreshGraph?.()
      await onReload()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to exclude candidate.')
    } finally {
      setBusy(false)
      setExcludeState(null)
      containerRef.current?.focus()
    }
  }, [excludeState, current, sketchId, advanceAfterDecision, toastWithUndo, onReload, refreshGraph])

  const toggleSelect = useCallback((key: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }, [])

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (busy) return
      if (event.ctrlKey || event.metaKey || event.altKey) return
      if (isEditableTarget(event.target)) {
        if (event.key === 'Escape') containerRef.current?.focus()
        return
      }
      const key = event.key

      if (helpOpen) {
        if (key === 'Escape' || key === '?') {
          event.preventDefault()
          handleHelpOpenChange(false)
        }
        return
      }

      if (excludeState) {
        if (key === 'Escape') {
          event.preventDefault()
          setExcludeState(null)
          return
        }
        if (excludeState.stage === 'choose' && current?.kind === 'merge') {
          const candidate = current.merge as MergeCandidate
          if (key === '1') {
            event.preventDefault()
            setExcludeState({
              itemKey: current.key,
              stage: 'confirm',
              targetUuid: candidate.node_a_uuid,
              targetLabel: candidate.node_a_label ?? 'Person A'
            })
            return
          }
          if (key === '2') {
            event.preventDefault()
            setExcludeState({
              itemKey: current.key,
              stage: 'confirm',
              targetUuid: candidate.node_b_uuid,
              targetLabel: candidate.node_b_label ?? 'Person B'
            })
            return
          }
        }
        if (excludeState.stage === 'confirm' && key === 'Enter') {
          event.preventDefault()
          void confirmExclude()
          return
        }
        return
      }

      if (key === '?') {
        event.preventDefault()
        setHelpOpen(true)
        return
      }
      if (key === 'Escape') {
        event.preventDefault()
        // Radix closes the help dialog in the capture phase, before this
        // handler runs; ignore the same Escape so it does not also exit.
        if (Date.now() - helpClosedAtRef.current < 500) return
        if (selected.size > 0) setSelected(new Set())
        else if (expanded) setExpanded(false)
        else onExit()
        return
      }
      if (!current) return

      const lower = key.toLowerCase()
      if (key === 'ArrowDown' || (lower === 'j' && !event.shiftKey)) {
        event.preventDefault()
        moveTo(currentIndex + 1)
        return
      }
      if (key === 'ArrowUp' || (lower === 'k' && !event.shiftKey)) {
        event.preventDefault()
        moveTo(currentIndex - 1)
        return
      }
      if (lower === 'j' && event.shiftKey) {
        event.preventDefault()
        const next = items[currentIndex + 1]
        if (next) {
          setSelected((prev) => new Set(prev).add(current.key).add(next.key))
          moveTo(currentIndex + 1)
        }
        return
      }
      if (lower === 'k' && event.shiftKey) {
        event.preventDefault()
        const prevItem = items[currentIndex - 1]
        if (prevItem) {
          setSelected((prev) => new Set(prev).add(current.key).add(prevItem.key))
          moveTo(currentIndex - 1)
        }
        return
      }
      if (lower === 'x') {
        event.preventDefault()
        toggleSelect(current.key)
        return
      }
      if (key === 'Enter') {
        event.preventDefault()
        void runSingle(current, 'details')
        return
      }
      if (['a', 'r', 'm', 'p', 'e'].includes(lower)) {
        event.preventDefault()
        if (selected.size > 0 && lower !== 'e') {
          const action: TriageAction =
            lower === 'a'
              ? 'accept'
              : lower === 'r'
                ? 'reject'
                : lower === 'm'
                  ? 'merge'
                  : 'promote'
          void runBulk(action)
          return
        }
        const action = keyActionFor(current, lower)
        if (action !== 'none') void runSingle(current, action)
        return
      }
    },
    [
      busy,
      helpOpen,
      excludeState,
      current,
      currentIndex,
      items,
      selected,
      expanded,
      moveTo,
      toggleSelect,
      runSingle,
      runBulk,
      confirmExclude,
      onExit
    ]
  )

  const decidedCount = decided.size
  const staleCount = useMemo(
    () => items.filter((item) => isStale(item.firstSeenAt, now)).length,
    [items, now]
  )

  const switchQueue = (id: TriageQueueId) => {
    setActiveQueue(id)
    setSelected(new Set())
    setCurrentKey(null)
    setExpanded(false)
    setExcludeState(null)
    containerRef.current?.focus()
  }

  return (
    <div
      ref={containerRef}
      tabIndex={0}
      onKeyDown={onKeyDown}
      className="flex flex-col h-full min-h-0 outline-none focus-visible:ring-1 focus-visible:ring-ring rounded-md"
      aria-label="Review triage mode. Press question mark for keyboard shortcuts."
    >
      <div className="px-3 py-2 border-b space-y-2">
        <div className="flex items-center gap-1.5 flex-wrap">
          <Keyboard className="h-3.5 w-3.5 text-muted-foreground" />
          <span className="text-xs font-medium mr-1">Triage</span>
          {(['all', ...QUEUE_ORDER] as TriageQueueId[]).map((id) => (
            <Button
              key={id}
              size="sm"
              variant={activeQueue === id ? 'default' : 'outline'}
              className="h-6 text-[11px] px-2"
              onClick={() => switchQueue(id)}
            >
              {QUEUE_LABELS[id]}
              <Badge variant="secondary" className="ml-1 text-[10px] px-1 py-0">
                {queues[id].filter((item) => !decided.has(item.key)).length}
              </Badge>
            </Button>
          ))}
          <span className="ml-auto flex gap-1">
            <Button
              size="sm"
              variant="ghost"
              className="h-6 text-[11px] px-2"
              onClick={() =>
                setSortMode((prev) => (prev === 'queue' ? 'oldest' : 'queue'))
              }
            >
              {sortMode === 'queue' ? 'Queue order' : 'Oldest first'}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 text-[11px] px-2"
              onClick={() => setHelpOpen(true)}
            >
              ? Keys
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 text-[11px] px-2"
              onClick={onExit}
            >
              <List className="h-3 w-3 mr-1" /> List
            </Button>
          </span>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex-1 h-1.5 rounded bg-muted overflow-hidden">
            <div
              className="h-full bg-primary transition-all"
              style={{
                width: `${
                  items.length + decidedCount === 0
                    ? 100
                    : Math.round((decidedCount / (items.length + decidedCount)) * 100)
                }%`
              }}
            />
          </div>
          <span className="text-[11px] text-muted-foreground whitespace-nowrap">
            {current
              ? `Item ${currentIndex + 1} of ${items.length}`
              : 'Queue clear'}
            {decidedCount > 0 ? ` · ${decidedCount} decided` : ''}
            {staleCount > 0 ? ` · ${staleCount} stale` : ''}
          </span>
        </div>
        {selected.size > 0 && (
          <div className="flex items-center gap-2 rounded-md bg-primary/10 px-2 py-1">
            <span className="text-[11px] font-medium">
              {selected.size} selected
              {bulkProgress
                ? ` — working ${bulkProgress.done}/${bulkProgress.total}`
                : ''}
            </span>
            <Button size="sm" className="h-6 text-[11px]" disabled={busy} onClick={() => void runBulk('accept')}>
              A Accept all
            </Button>
            <Button size="sm" variant="outline" className="h-6 text-[11px]" disabled={busy} onClick={() => void runBulk('reject')}>
              R Reject all
            </Button>
            <Button size="sm" variant="outline" className="h-6 text-[11px]" disabled={busy} onClick={() => void runBulk('promote')}>
              P Promote all
            </Button>
            <Button size="sm" variant="ghost" className="h-6 text-[11px]" onClick={() => setSelected(new Set())}>
              Esc Clear
            </Button>
          </div>
        )}
      </div>

      <ScrollArea className="flex-1 min-h-0">
        <div className="px-3 py-3 space-y-3">
          {!current && (
            <div className="rounded-lg border bg-card p-4 text-center space-y-1">
              <Check className="h-5 w-5 mx-auto text-emerald-500" />
              <p className="text-sm font-medium">Nothing left in this queue</p>
              <p className="text-[11px] text-muted-foreground">
                {decidedCount > 0
                  ? `${decidedCount} decision${decidedCount === 1 ? '' : 's'} recorded this session.`
                  : 'New items appear here as enrichment runs complete.'}
              </p>
            </div>
          )}

          {current && (
            <div className="rounded-lg border-2 border-primary/40 bg-card p-3 space-y-2">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                      {KIND_LABELS[current.kind]}
                    </Badge>
                    <AgeBadge firstSeenAt={current.firstSeenAt} now={now} />
                    {skipped.has(current.key) && (
                      <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                        skipped
                      </Badge>
                    )}
                    {selected.has(current.key) && (
                      <Badge variant="outline" className="text-[10px] px-1.5 py-0 bg-primary/10">
                        selected
                      </Badge>
                    )}
                  </div>
                  <p className="text-sm font-medium leading-snug">{current.title}</p>
                </div>
                <div className="flex gap-1 shrink-0">
                  <Button size="sm" variant="ghost" className="h-7 w-7 p-0" disabled={currentIndex === 0} onClick={() => moveTo(currentIndex - 1)} aria-label="Previous item">
                    <ArrowUp className="h-3.5 w-3.5" />
                  </Button>
                  <Button size="sm" variant="ghost" className="h-7 w-7 p-0" disabled={currentIndex >= items.length - 1} onClick={() => moveTo(currentIndex + 1)} aria-label="Next item">
                    <ArrowDown className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>

              <TriageEvidence
                item={current}
                expanded={expanded}
                canEdit={canEdit}
                busy={busy}
                label={labelByKey[current.key]}
                onLabelChange={(label) =>
                  setLabelByKey((prev) => ({ ...prev, [current.key]: label }))
                }
                onPromoteHolder={(uuid, label) => {
                  void (async () => {
                    setBusy(true)
                    try {
                      await investigationRecordsService.designateSubject(sketchId, {
                        node_uuid: uuid,
                        role: 'family_member',
                        notes: 'Promoted from review triage (shared identifier)'
                      })
                      setDecided((prev) => new Set(prev).add(current.key))
                      advanceAfterDecision(current.key)
                      toast.success(`${label} designated as family member.`)
                      refreshGraph?.()
                      await onReload()
                    } catch (error) {
                      toast.error(error instanceof Error ? error.message : 'Promotion failed.')
                    } finally {
                      setBusy(false)
                      containerRef.current?.focus()
                    }
                  })()
                }}
                onPromotePrimary={(uuid) => {
                  void (async () => {
                    setBusy(true)
                    try {
                      await investigationRecordsService.designateSubject(sketchId, {
                        node_uuid: uuid,
                        role: 'primary_subject',
                        notes: 'Promoted from review triage (next steps)'
                      })
                      setDecided((prev) => new Set(prev).add(current.key))
                      advanceAfterDecision(current.key)
                      toast.success('Designated as primary subject.')
                      refreshGraph?.()
                      await onReload()
                    } catch (error) {
                      toast.error(error instanceof Error ? error.message : 'Designation failed.')
                    } finally {
                      setBusy(false)
                      containerRef.current?.focus()
                    }
                  })()
                }}
                onAcceptValue={(value) => {
                  void (async () => {
                    const contradiction = current.contradiction
                    const key = contradiction ? contradictionKeyOf(contradiction) : null
                    if (!key) return
                    setBusy(true)
                    try {
                      await investigationRecordsService.resolveContradiction(
                        sketchId,
                        key,
                        'accept_value',
                        value
                      )
                      setDecided((prev) => new Set(prev).add(current.key))
                      advanceAfterDecision(current.key)
                      toast.success(`Value accepted: ${value}`)
                      refreshGraph?.()
                      await onReload()
                    } catch (error) {
                      toast.error(
                        error instanceof Error ? error.message : 'Resolution failed.'
                      )
                    } finally {
                      setBusy(false)
                      containerRef.current?.focus()
                    }
                  })()
                }}
              />

              {excludeState && excludeState.itemKey === current.key && (
                <div className="rounded-md border border-destructive/40 bg-destructive/5 p-2 space-y-1.5">
                  {excludeState.stage === 'choose' && current.kind === 'merge' ? (
                    <>
                      <p className="text-[11px] font-medium">
                        Exclude which person as the wrong match?
                      </p>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          onClick={() =>
                            setExcludeState({
                              itemKey: current.key,
                              stage: 'confirm',
                              targetUuid: (current.merge as MergeCandidate).node_a_uuid,
                              targetLabel:
                                (current.merge as MergeCandidate).node_a_label ?? 'Person A'
                            })
                          }
                        >
                          1 · {(current.merge as MergeCandidate).node_a_label ?? 'Person A'}
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          onClick={() =>
                            setExcludeState({
                              itemKey: current.key,
                              stage: 'confirm',
                              targetUuid: (current.merge as MergeCandidate).node_b_uuid,
                              targetLabel:
                                (current.merge as MergeCandidate).node_b_label ?? 'Person B'
                            })
                          }
                        >
                          2 · {(current.merge as MergeCandidate).node_b_label ?? 'Person B'}
                        </Button>
                        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => setExcludeState(null)}>
                          Esc Cancel
                        </Button>
                      </div>
                    </>
                  ) : (
                    <>
                      <p className="text-[11px] font-medium">
                        Exclude {excludeState.targetLabel} as the wrong person? Their
                        fan-out soft-deletes and the fingerprint is blocked.
                      </p>
                      <div className="flex gap-2">
                        <Button size="sm" variant="destructive" className="h-7 text-xs" disabled={busy} onClick={() => void confirmExclude()}>
                          {busy ? <Loader2 className="h-3 w-3 mr-1 animate-spin" /> : <UserX className="h-3 w-3 mr-1" />}
                          Enter · Exclude + remove fan-out
                        </Button>
                        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => setExcludeState(null)}>
                          Esc Cancel
                        </Button>
                      </div>
                    </>
                  )}
                </div>
              )}

              <div className="flex flex-wrap gap-2 pt-1">
                {(['accept', 'merge', 'promote', 'reject', 'exclude'] as TriageAction[]).map(
                  (action) => {
                    const key =
                      action === 'accept'
                        ? 'a'
                        : action === 'merge'
                          ? 'm'
                          : action === 'promote'
                            ? 'p'
                            : action === 'reject'
                              ? 'r'
                              : 'e'
                    if (keyActionFor(current, key) !== action) return null
                    const hint = actionHint(current, action)
                    if (!hint) return null
                    return (
                      <Button
                        key={action}
                        size="sm"
                        variant={action === 'accept' ? 'default' : 'outline'}
                        className={`h-7 text-xs ${action === 'exclude' ? 'text-destructive hover:text-destructive' : ''}`}
                        disabled={!canEdit || busy}
                        onClick={() => void runSingle(current, action)}
                      >
                        {busy ? (
                          <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                        ) : action === 'accept' ? (
                          <Check className="h-3 w-3 mr-1" />
                        ) : action === 'merge' ? (
                          <GitMerge className="h-3 w-3 mr-1" />
                        ) : action === 'promote' ? (
                          <UserPlus className="h-3 w-3 mr-1" />
                        ) : action === 'reject' ? (
                          <X className="h-3 w-3 mr-1" />
                        ) : (
                          <UserX className="h-3 w-3 mr-1" />
                        )}
                        {key.toUpperCase()} · {hint}
                      </Button>
                    )
                  }
                )}
                <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => void runSingle(current, 'details')}>
                  Enter · {expanded ? 'Collapse' : 'Inspect'}
                </Button>
                {keyActionFor(current, 'r') === 'skip' && (
                  <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => void runSingle(current, 'skip')}>
                    R · Skip
                  </Button>
                )}
              </div>
            </div>
          )}

          {items.length > 1 && (
            <div className="space-y-1">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Up next
              </p>
              {items.map((item, index) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => moveTo(index)}
                  className={`w-full flex items-center gap-2 rounded-md border px-2 py-1.5 text-left ${
                    index === currentIndex
                      ? 'border-primary/50 bg-primary/5'
                      : 'bg-card hover:bg-muted/50'
                  }`}
                >
                  <span
                    className={`h-3.5 w-3.5 rounded-sm border shrink-0 flex items-center justify-center ${
                      selected.has(item.key) ? 'bg-primary text-primary-foreground' : ''
                    }`}
                    onClick={(event) => {
                      event.stopPropagation()
                      toggleSelect(item.key)
                      containerRef.current?.focus()
                    }}
                  >
                    {selected.has(item.key) && <Check className="h-2.5 w-2.5" />}
                  </span>
                  <Badge variant="secondary" className="text-[10px] px-1.5 py-0 shrink-0">
                    {KIND_LABELS[item.kind]}
                  </Badge>
                  <span className="text-xs truncate flex-1">{item.title}</span>
                  {skipped.has(item.key) && (
                    <span className="text-[10px] text-muted-foreground shrink-0">skipped</span>
                  )}
                  <AgeBadge firstSeenAt={item.firstSeenAt} now={now} />
                </button>
              ))}
            </div>
          )}
        </div>
      </ScrollArea>

      <div className="px-3 py-1.5 border-t flex items-center gap-3 flex-wrap">
        <span className="text-[11px] text-muted-foreground">
          <kbd className="font-mono">J/K</kbd> move · <kbd className="font-mono">X</kbd> select ·{' '}
          <kbd className="font-mono">Shift+J/K</kbd> range ·{' '}
          <kbd className="font-mono">Enter</kbd> inspect ·{' '}
          <kbd className="font-mono">?</kbd> keys
        </span>
        {!canEdit && (
          <span className="text-[11px] text-amber-600 dark:text-amber-400">
            Read-only — decisions disabled
          </span>
        )}
        {current && (
          <span className="ml-auto text-[11px] text-muted-foreground">
            {(['a', 'm', 'p', 'r', 'e'] as const)
              .map((k) => {
                const action = keyActionFor(current, k)
                if (action === 'none') return null
                const hint = actionHint(current, action)
                return hint ? `${k.toUpperCase()} ${hint}` : null
              })
              .filter(Boolean)
              .join(' · ')}
          </span>
        )}
      </div>

      <Dialog open={helpOpen} onOpenChange={handleHelpOpenChange}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Triage keyboard shortcuts</DialogTitle>
          </DialogHeader>
          <div className="space-y-1.5 text-xs">
            {[
              ['J / ↓', 'Next item'],
              ['K / ↑', 'Previous item'],
              ['X', 'Select / deselect current item'],
              ['Shift+J / Shift+K', 'Extend selection while moving'],
              ['A', 'Accept (approve merge · apply AI recommendation · accept suggestion · run step · retry job)'],
              ['M', 'Merge (approve candidate · propose merge on identity conflict)'],
              ['P', 'Promote (holder or next-step target → family member)'],
              ['R', 'Reject / dismiss where an endpoint exists; otherwise skip'],
              ['E', 'Exclude wrong person (then 1/2 to choose, Enter to confirm)'],
              ['Enter', 'Inspect: expand evidence, center node, open details'],
              ['Esc', 'Clear selection · collapse · exit triage'],
              ['?', 'This help']
            ].map(([keys, what]) => (
              <div key={keys} className="flex gap-3">
                <kbd className="font-mono text-[11px] w-28 shrink-0 rounded border bg-muted px-1.5 py-0.5 text-center">
                  {keys}
                </kbd>
                <span className="text-muted-foreground">{what}</span>
              </div>
            ))}
            <p className="text-[11px] text-muted-foreground pt-2">
              With items selected, A/R/P act on the whole selection. Bulk actions
              call the same per-item endpoints — nothing bypasses verification.
              Exclusions are never bulked. Merges and exclusions offer Undo in
              the toast; every decision is written to Activity.
            </p>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
})

const identifierText = (entry: {
  field: string
  a?: unknown
  b?: unknown
  shared?: unknown[]
}): string => {
  if (entry.shared && entry.shared.length > 0) {
    return `${entry.field}: ${entry.shared.map(String).join(', ')}`
  }
  return `${entry.field}: ${String(entry.a ?? '?')} vs ${String(entry.b ?? '?')}`
}

/** Inline evidence for the current item — decide without leaving the queue. */
const TriageEvidence = memo(function TriageEvidence({
  item,
  expanded,
  canEdit,
  busy,
  label,
  onLabelChange,
  onPromoteHolder,
  onPromotePrimary,
  onAcceptValue
}: {
  item: TriageItem
  expanded: boolean
  canEdit: boolean
  busy: boolean
  label?: string
  onLabelChange: (label: string) => void
  onPromoteHolder: (uuid: string, label: string) => void
  onPromotePrimary: (uuid: string) => void
  onAcceptValue: (value: string) => void
}) {
  switch (item.kind) {
    case 'merge': {
      const candidate = item.merge as MergeCandidate
      return (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            {[candidate.node_a_label, candidate.node_b_label].map((name, i) => (
              <div key={i} className="rounded-md bg-muted/50 px-2 py-1.5">
                <p className="text-[10px] uppercase tracking-wide text-muted-foreground">
                  {i === 0 ? 'Person A' : 'Person B'}
                </p>
                <p className="text-xs font-medium">{name ?? 'Unknown'}</p>
              </div>
            ))}
          </div>
          <div className="flex items-center gap-1.5 flex-wrap">
            {candidate.confidence != null && (
              <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                {Math.round(candidate.confidence * 100)}% match
              </Badge>
            )}
            <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
              {candidate.matching_identifiers.length} matching
            </Badge>
            {candidate.conflicting_identifiers.length > 0 && (
              <Badge variant="outline" className="text-[10px] px-1.5 py-0 text-destructive border-destructive/40">
                {candidate.conflicting_identifiers.length} conflicting
              </Badge>
            )}
          </div>
          {candidate.matching_identifiers.length > 0 && (
            <div className="text-[11px] leading-relaxed">
              <span className="text-muted-foreground">Matching: </span>
              {candidate.matching_identifiers.map(identifierText).join(' · ')}
            </div>
          )}
          {candidate.conflicting_identifiers.length > 0 && (
            <div className="text-[11px] leading-relaxed text-destructive">
              <span>Conflicting: </span>
              {candidate.conflicting_identifiers.map(identifierText).join(' · ')}
            </div>
          )}
          {candidate.reasons.length > 0 && (
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              {candidate.reasons.join(' ')}
            </p>
          )}
        </div>
      )
    }
    case 'contradiction': {
      const c = item.contradiction as NonNullable<TriageItem['contradiction']>
      const review = c.ai_review ?? null
      const recommendedValue =
        review?.verdict === 'accept_value' ? review.recommended_value : null
      return (
        <div className="space-y-2">
          {c.kind === 'conflicting_values' ? (
            (c.values ?? []).map((v) => {
              const isRecommended = recommendedValue != null && v.value === recommendedValue
              return (
                <div
                  key={v.value}
                  className={`flex items-center gap-1.5 text-[11px] leading-relaxed ${
                    isRecommended
                      ? 'rounded bg-emerald-500/10 px-1.5 py-0.5 font-medium'
                      : 'text-muted-foreground'
                  }`}
                >
                  <span>
                    {v.value} — {v.sources.join(', ')}
                  </span>
                  {isRecommended && (
                    <Badge variant="outline" className="text-[10px] px-1.5 py-0 bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/30">
                      recommended
                    </Badge>
                  )}
                  {canEdit && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-5 px-1.5 text-[10px] ml-auto"
                      disabled={busy}
                      onClick={() => onAcceptValue(v.value)}
                    >
                      Accept value
                    </Button>
                  )}
                </div>
              )
            })
          ) : (
            <p className="text-[11px] text-muted-foreground">
              Share {(c.shared_identifiers ?? []).map((x) => `${x.type} ${x.label}`).join(', ')}
              {c.birth_conflict ? ' · birth dates conflict' : ''}
              {c.name_conflict ? ' · names conflict' : ''}
            </p>
          )}
          {review ? (
            <div className="rounded-md bg-muted/50 p-2 space-y-1">
              <div className="flex items-center gap-1.5">
                <Sparkles className="h-3 w-3 text-muted-foreground" />
                <span className="text-[11px] font-medium">
                  AI verdict: {review.verdict.replace('_', ' ')}
                </span>
                <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                  {Math.round(review.confidence * 100)}%
                </Badge>
                <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                  → {review.recommended_action.replace('_', ' ')}
                </Badge>
              </div>
              {review.reasoning && (
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {review.reasoning}
                </p>
              )}
              {expanded && review.note && (
                <p className="text-[11px] text-muted-foreground leading-relaxed">{review.note}</p>
              )}
            </div>
          ) : (
            <p className="text-[11px] text-muted-foreground">
              No AI verdict yet — A runs the review first.
            </p>
          )}
          {expanded && c.kind === 'identity_conflict' && (
            <p className="text-[11px] text-muted-foreground">
              M proposes a merge candidate for the usual approve flow; A applies
              the AI recommendation (mark distinct when births are far apart).
            </p>
          )}
        </div>
      )
    }
    case 'relationship': {
      const s = item.relationship as NonNullable<TriageItem['relationship']>
      return (
        <div className="space-y-2">
          {(s.shared_identifiers?.length ?? 0) > 0 && (
            <p className="text-[11px] text-muted-foreground">
              Shared: {s.shared_identifiers?.map((i) => `${i.type.toLowerCase()} ${i.label}`).join(', ')}
            </p>
          )}
          {(s.shared_locations?.length ?? 0) > 0 && (
            <p className="text-[11px] text-muted-foreground">
              Co-residence: {s.shared_locations.map((l) => l.label).join(', ')}
            </p>
          )}
          <p className="text-[11px] text-muted-foreground leading-relaxed">{s.evidence}</p>
          <div className="flex items-center gap-2">
            <label className="text-[11px] text-muted-foreground shrink-0">Relationship</label>
            <select
              className="h-7 text-xs rounded-md border bg-background px-1.5"
              value={label ?? s.proposed_label}
              disabled={!canEdit}
              onChange={(e) => onLabelChange(e.target.value)}
            >
              {RELATIONSHIP_LABELS.map((l) => (
                <option key={l} value={l}>
                  {l.replace(/_/g, ' ')}
                </option>
              ))}
              {!RELATIONSHIP_LABELS.includes(s.proposed_label) && (
                <option value={s.proposed_label}>{s.proposed_label.replace(/_/g, ' ')}</option>
              )}
            </select>
            <span className="text-[11px] text-muted-foreground">
              accepted as reported, unverified
            </span>
          </div>
        </div>
      )
    }
    case 'shared_identifier': {
      const shared = item.sharedIdentifier as NonNullable<TriageItem['sharedIdentifier']>
      return (
        <div className="space-y-2">
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            {shared.verdict.replace('_', ' ')}
          </Badge>
          <div className="space-y-1">
            {shared.holders.map((h) => (
              <div key={h.uuid} className="flex items-center gap-1.5 text-[11px] leading-relaxed">
                <span className="font-medium">{h.label}</span>
                {h.uuid === item.recommendedHolderUuid && (
                  <Badge variant="secondary" className="text-[9px] px-1 py-0">
                    family evidence · P promotes
                  </Badge>
                )}
                <span className="text-muted-foreground">
                  {h.role.replace('_', ' ')}
                  {h.holder_kind ? ` · ${h.holder_kind} holder` : ''}
                  {h.last_reported ? ` · reported ${h.last_reported}` : ''}
                  {expanded && h.temporal_basis ? ` · ${h.temporal_basis}` : ''}
                </span>
                {canEdit &&
                  h.temporal_relevance !== 'reference' &&
                  h.role !== 'primary_subject' &&
                  h.role !== 'family_member' && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-5 px-1.5 text-[10px] ml-auto"
                      disabled={busy}
                      onClick={() => onPromoteHolder(h.uuid, h.label)}
                    >
                      <UserPlus className="h-3 w-3 mr-0.5" /> Promote
                    </Button>
                  )}
              </div>
            ))}
          </div>
          <p className="text-[11px] text-muted-foreground leading-relaxed">{shared.evidence}</p>
          <p className="text-[11px] text-muted-foreground">
            Each person links to this {shared.identifier.type.toLowerCase()} node — no
            direct person-to-person edge is proposed.
          </p>
        </div>
      )
    }
    case 'next_step': {
      const step = item.nextStep as NonNullable<TriageItem['nextStep']>
      const promoteUuid =
        step.action?.type === 'promote' ? step.action.node_uuid : null
      return (
        <div className="space-y-2">
          {step.detail && (
            <p className="text-[11px] text-muted-foreground leading-relaxed">{step.detail}</p>
          )}
          <div className="flex flex-wrap items-center gap-1.5">
            {step.phase_label && (
              <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                {step.phase_label}
              </Badge>
            )}
            {step.phase === 2 && step.link_strength != null && (
              <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                {step.link_strength} link{step.link_strength === 1 ? '' : 's'} to primary
              </Badge>
            )}
            {(step.link_evidence ?? []).map((evidence) => (
              <Badge key={evidence} variant="outline" className="text-[10px] px-1.5 py-0 font-normal">
                {evidence}
              </Badge>
            ))}
          </div>
          {expanded && promoteUuid && canEdit && (
            <Button
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => onPromotePrimary(promoteUuid)}
            >
              Designate as primary subject instead
            </Button>
          )}
        </div>
      )
    }
    case 'flagged': {
      return (
        <div className="space-y-1">
          {item.flagged?.reason ? (
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              {item.flagged.reason}
            </p>
          ) : (
            <p className="text-[11px] text-muted-foreground">
              Flagged for investigator review. Enter inspects the node; E excludes
              it as the wrong person.
            </p>
          )}
        </div>
      )
    }
    case 'failed_job': {
      const job = item.failedJob as EnrichmentJob
      return (
        <div className="space-y-1">
          <p className="text-[11px] text-muted-foreground">
            {(job.target_labels ?? []).filter(Boolean).join(', ') || 'graph'}
            {job.created_at
              ? ` · ${new Date(job.created_at).toLocaleString()}`
              : ''}
          </p>
          {job.error && (
            <p className="text-[11px] text-destructive leading-relaxed break-words">
              {job.error.slice(0, expanded ? 1000 : 240)}
            </p>
          )}
          {expanded && (
            <p className="text-[11px] text-muted-foreground">
              <RotateCcw className="h-3 w-3 inline mr-1" />
              A re-launches this enricher on its original targets.
            </p>
          )}
        </div>
      )
    }
  }
})
