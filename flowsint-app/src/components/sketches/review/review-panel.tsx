import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { toast } from 'sonner'
import { AlertTriangle, Keyboard, RefreshCw } from 'lucide-react'
import { useCollectionStore } from '@/stores/collection-store'
import { useLayoutStore } from '@/stores/layout-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { usePermissions } from '@/hooks/use-can'
import { enricherService } from '@/api/enricher-service'
import { sketchService } from '@/api/sketch-service'
import { AgeBadge, TriageMode } from './triage-mode'
import { SectionTitle, contradictionKey } from './review-shared'
import { MergeCandidatesSection } from './merge-candidates-section'
import { SuggestionsSection } from './suggestions-section'
import { ContradictionsSection } from './contradictions-section'
import { NextStepsSection, stepKey } from './next-steps-section'
import { JobsSection } from './jobs-section'
import { AddressVerdictSection } from './address-verdict-section'
import {
  buildReviewFocusItems,
  moveReviewFocus,
  type ReviewFocusItem
} from './review-keyboard'
import {
  investigationRecordsService,
  type Contradiction,
  type EnrichmentJob,
  type MergeCandidate,
  type NextStep,
  type RelationshipSuggestion,
  type ReviewQueue,
  type SharedIdentifierItem
} from '@/api/investigation-records-service'

type ReviewTab =
  | 'all'
  | 'merges'
  | 'suggestions'
  | 'contradictions'
  | 'address'
  | 'steps'
  | 'jobs'

const REVIEW_TABS: { id: ReviewTab; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'merges', label: 'Merges' },
  { id: 'suggestions', label: 'Suggestions' },
  { id: 'contradictions', label: 'Contradictions' },
  { id: 'address', label: 'Address' },
  { id: 'steps', label: 'Next steps' },
  { id: 'jobs', label: 'Jobs' }
]

/**
 * Review tab: everything awaiting an investigator decision — merge
 * candidates (approve/reject/retry), relationship suggestions,
 * contradictions, flagged nodes, the address verdict, enrichment
 * jobs, and next steps.
 * Backed by /review-queue + /jobs + /merge-candidates.
 *
 * Decomposed into section components (merge-candidates / suggestions
 * / contradictions / next-steps / jobs); this panel owns loading,
 * actions, tab filtering, and list-mode keyboard triage
 * (j/k move, a accept, r reject/dismiss).
 */
export const ReviewPanel = memo(function ReviewPanel() {
  const { canEdit } = usePermissions()
  const sketchId = useCollectionStore((s) => s.sketchId)
  const refreshGraph = useGraphControls((s) => s.refetchGraph)
  const [mode, setMode] = useState<'list' | 'triage'>('list')
  const [tab, setTab] = useState<ReviewTab>('all')
  const [focusedKey, setFocusedKey] = useState<string | null>(null)
  const [queue, setQueue] = useState<ReviewQueue | null>(null)
  const [candidates, setCandidates] = useState<MergeCandidate[]>([])
  const [jobs, setJobs] = useState<EnrichmentJob[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [busySteps, setBusySteps] = useState<Record<string, boolean>>({})
  const [busyReviews, setBusyReviews] = useState<Record<string, boolean>>({})
  const [busyContradictionActions, setBusyContradictionActions] = useState<
    Record<string, boolean>
  >({})
  const [reviewAllBusy, setReviewAllBusy] = useState(false)
  const [busyPrerequisites, setBusyPrerequisites] = useState<Record<string, string | null>>({})

  const setStepBusy = (key: string, value: boolean) =>
    setBusySteps((prev) => ({ ...prev, [key]: value }))

  const scrollToSection = (section: 'merges' | 'contradictions') => {
    setTab('all')
    // Wait for the tab switch to render the target section.
    requestAnimationFrame(() =>
      document
      .getElementById(section === 'merges' ? 'review-merges' : 'review-contradictions')
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    )
  }

  const load = useCallback(async () => {
    if (!sketchId) return
    setLoading(true)
    try {
      const [q, c, j] = await Promise.all([
        investigationRecordsService.getReviewQueue(sketchId),
        investigationRecordsService.listMergeCandidates(sketchId),
        investigationRecordsService.listJobs(sketchId)
      ])
      setQueue(q)
      setCandidates(c.filter((x) => x.status !== 'rejected' && x.status !== 'executed'))
      setJobs(j)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to load review queue.')
    } finally {
      setLoading(false)
    }
  }, [sketchId])

  useEffect(() => {
    load()
  }, [load])

  const launchStep = async (step: NextStep, index: number) => {
    if (!sketchId) return
    const enricher =
      step.action?.type === 'launch_enricher' ? step.action.enricher : step.enricher
    const nodeId = step.action?.type === 'launch_enricher' ? step.action.node_id : step.node_id
    if (!enricher || !nodeId) return
    const key = stepKey(step, index)
    setStepBusy(key, true)
    try {
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: [nodeId], sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setStepBusy(key, false)
    }
  }

  const promoteStep = async (step: NextStep, index: number, role: string) => {
    if (!sketchId) return
    const nodeUuid =
      step.action?.type === 'promote' ? step.action.node_uuid : step.node_uuid
    if (!nodeUuid) return
    const key = stepKey(step, index)
    setStepBusy(key, true)
    try {
      await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: nodeUuid,
        role,
        notes: 'Promoted from review next steps'
      })
      toast.success(
        role === 'primary_subject'
          ? 'Designated as primary subject.'
          : 'Designated as family member.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Designation failed.')
    } finally {
      setStepBusy(key, false)
    }
  }

  const decide = async (id: string, approve: boolean) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.decideMergeCandidate(sketchId, id, approve)
      if (approve && result.status === 'executed') {
        toast.success('Merge executed.')
        refreshGraph?.()
      } else if (approve) {
        toast.warning(`Merge ${result.status.replace('_', ' ')} — see the candidate for details.`)
      } else {
        toast.success('Candidate rejected.')
      }
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Decision failed.')
    } finally {
      setBusy(false)
    }
  }

  const retryCandidate = async (id: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.retryMergeCandidate(sketchId, id)
      toast[result.status === 'executed' ? 'success' : 'warning'](
        `Merge ${result.status.replace('_', ' ')}.`
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Retry failed.')
    } finally {
      setBusy(false)
    }
  }

  // Settled pairs from the job ledger (any status settles).
  const executedPairs = new Set<string>()
  for (const j of jobs) {
    for (const uuid of j.target_node_uuids ?? []) {
      executedPairs.add(`${j.enricher_name}|${uuid}`)
    }
  }

  const retryJob = async (id: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.retryJob(sketchId, id)
      toast.success('Enrichment re-launched.')
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Retry failed.')
    } finally {
      setBusy(false)
    }
  }

  const acceptRelationship = async (s: RelationshipSuggestion, label: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.acceptRelationshipSuggestion(
        sketchId,
        s.node_a_uuid,
        s.node_b_uuid,
        label
      )
      toast.success(`Relationship created as ${label.replace(/_/g, ' ')} (reported, unverified).`)
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Accept failed.')
    } finally {
      setBusy(false)
    }
  }

  const dismissSuggestion = async (
    key: string,
    kind: 'relationship' | 'shared_identifier'
  ) => {
    if (!sketchId) return
    setBusy(true)
    try {
      const result = await investigationRecordsService.dismissSuggestion(sketchId, key, kind)
      toast.success(
        result.possible_connection_edges_removed > 0
          ? 'Ignored — possible-connection annotation removed.'
          : 'Ignored. It will not reappear.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Dismiss failed.')
    } finally {
      setBusy(false)
    }
  }

  const promoteHolder = async (holderUuid: string, holderLabel: string) => {
    if (!sketchId) return
    setBusy(true)
    try {
      await investigationRecordsService.designateSubject(sketchId, {
        node_uuid: holderUuid,
        role: 'family_member',
        notes: 'Promoted from shared-identifier review'
      })
      toast.success(`${holderLabel} designated as family member.`)
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Promotion failed.')
    } finally {
      setBusy(false)
    }
  }

  const discussWithAi = (prompt: string) => {
    try {
      sessionStorage.setItem('flowsint:chat-prefill', prompt)
    } catch {
      // Storage unavailable; the event below still carries it.
    }
    useLayoutStore.getState().openChat()
    window.dispatchEvent(new CustomEvent('flowsint:chat-prefill', { detail: prompt }))
    toast.success('Opened the AI assistant with this item loaded.')
  }

  const discussSharedIdentifier = (item: SharedIdentifierItem) => {
    const holders = item.holders
      .map(
        (h) =>
          `${h.label} (uuid ${h.uuid}, role ${h.role}` +
          `${h.last_reported ? `, reported ${h.last_reported}` : ''}` +
          `${h.temporal_basis ? `; ${h.temporal_basis}` : ''})`
      )
      .join('; ')
    discussWithAi(
      `Let's discuss this shared identifier from the Review tab.\n\n` +
        `${item.evidence}\n\nHolders: ${holders}.\n\n` +
        `Is this a real connection to the primary subject or sequential reuse? ` +
        `Check the holders with search_nodes/get_node and the residence timelines ` +
        `before answering, and tell me whether I should promote anyone, ignore it, ` +
        `or dig further — and with which enrichers.`
    )
  }

  const discussRelationship = (s: RelationshipSuggestion) => {
    discussWithAi(
      `Let's discuss this co-residence relationship suggestion from the Review tab.\n\n` +
        `${s.node_a_label} (uuid ${s.node_a_uuid}) and ${s.node_b_label} ` +
        `(uuid ${s.node_b_uuid}).\n${s.evidence}\nProposed label: ${s.proposed_label}.\n\n` +
        `Check both people with search_nodes/get_node. Should I accept it as ` +
        `${s.proposed_label}, use a different label, or ignore it? Explain the evidence.`
    )
  }

  // Enricher launches take Neo4j element ids; review records carry
  // durable uuids. Resolve uuids through the graph payload.
  const resolveElementIds = async (uuids: string[]): Promise<string[]> => {
    if (!sketchId || uuids.length === 0) return []
    const data = await sketchService.getGraphDataById(sketchId)
    const nodes: { id: string; uuid?: string }[] = data?.nds ?? data?.nodes ?? []
    const byUuid = new Map(nodes.filter((n) => n.uuid).map((n) => [n.uuid as string, n.id]))
    return uuids
      .map((uuid) => byUuid.get(uuid))
      .filter((id): id is string => Boolean(id))
  }

  const aiReviewContradiction = async (c: Contradiction) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    if (!key) return
    setBusyReviews((prev) => ({ ...prev, [key]: true }))
    try {
      await investigationRecordsService.reviewContradiction(sketchId, key)
      toast.success('AI review complete.')
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'AI review failed.')
    } finally {
      setBusyReviews((prev) => ({ ...prev, [key]: false }))
    }
  }

  const reviewAllContradictions = async () => {
    if (!sketchId) return
    setReviewAllBusy(true)
    try {
      const result = await investigationRecordsService.reviewAllContradictions(sketchId)
      toast.success(
        `AI reviewed ${result.reviewed.length} of ${result.total} contradictions` +
          (result.skipped > 0 ? ` (${result.skipped} skipped).` : '.')
      )
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'AI review failed.')
    } finally {
      setReviewAllBusy(false)
    }
  }

  const resolveContradiction = async (
    c: Contradiction,
    action: 'accept_value' | 'propose_merge' | 'mark_distinct',
    value?: string
  ) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    if (!key) return
    setBusyContradictionActions((prev) => ({ ...prev, [key]: true }))
    try {
      await investigationRecordsService.resolveContradiction(sketchId, key, action, value)
      toast.success(
        action === 'accept_value'
          ? 'Recommended value accepted.'
          : action === 'propose_merge'
            ? 'Merge proposed for review.'
            : 'Marked as distinct people.'
      )
      refreshGraph?.()
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Resolution failed.')
    } finally {
      setBusyContradictionActions((prev) => ({ ...prev, [key]: false }))
    }
  }

  const runContradictionEnricher = async (c: Contradiction) => {
    if (!sketchId) return
    const key = contradictionKey(c)
    const enricher = c.ai_review?.suggested_enricher
    if (!key || !enricher) return
    const targetUuid = c.kind === 'identity_conflict' ? c.node_a_uuid : c.node_uuid
    if (!targetUuid) return
    setBusyContradictionActions((prev) => ({ ...prev, [key]: true }))
    try {
      const [nodeId] = await resolveElementIds([targetUuid])
      if (!nodeId) throw new Error('Target node not found in this sketch.')
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: [nodeId], sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setBusyContradictionActions((prev) => ({ ...prev, [key]: false }))
    }
  }

  const runPrerequisite = async (job: EnrichmentJob, enricher: string) => {
    if (!sketchId) return
    setBusyPrerequisites((prev) => ({ ...prev, [job.id]: enricher }))
    try {
      const nodeIds = await resolveElementIds(job.target_node_uuids ?? [])
      if (nodeIds.length === 0) throw new Error('Target node not found in this sketch.')
      await enricherService.launch(
        enricher,
        JSON.stringify({ node_ids: nodeIds, sketch_id: sketchId })
      )
      toast.success(`Enricher ${enricher} launched.`)
      await load()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : `Failed to launch ${enricher}.`)
    } finally {
      setBusyPrerequisites((prev) => ({ ...prev, [job.id]: null }))
    }
  }

  // --- Batch dismiss low-confidence merge candidates ---
  const batchDismissLowConfidence = async (ids: string[]) => {
    if (!sketchId || ids.length === 0) return
    setBusy(true)
    let dismissed = 0
    try {
      for (const id of ids) {
        await investigationRecordsService.decideMergeCandidate(sketchId, id, false)
        dismissed += 1
      }
      toast.success(`Dismissed ${dismissed} low-confidence candidate${dismissed === 1 ? '' : 's'}.`)
    } catch (error) {
      toast.error(
        error instanceof Error
          ? `Dismissed ${dismissed} of ${ids.length}: ${error.message}`
          : 'Batch dismiss failed.'
      )
    } finally {
      setBusy(false)
      await load()
    }
  }

  // --- List-mode keyboard: j/k move, a accept, r reject/dismiss ---
  const focusItems = useMemo(
    () => buildReviewFocusItems(candidates, queue),
    [candidates, queue]
  )

  const actOnFocusItem = useCallback(
    (item: ReviewFocusItem, accept: boolean) => {
      if (!canEdit || busy) return
      if (accept && !item.canAccept) return
      if (!accept && !item.canReject) return
      if (item.kind === 'merge') {
        void decide(item.id, accept)
      } else if (item.kind === 'relationship') {
        const suggestion = queue?.relationship_suggestions.find((s) => s.key === item.id)
        if (!suggestion) return
        if (accept) void acceptRelationship(suggestion, suggestion.proposed_label)
        else void dismissSuggestion(suggestion.key, 'relationship')
      } else if (item.kind === 'shared') {
        void dismissSuggestion(item.id, 'shared_identifier')
      }
    },
    // decide/acceptRelationship/dismissSuggestion are re-created per
    // render and close over current state; focusItems identity gates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [canEdit, busy, queue, sketchId]
  )

  useEffect(() => {
    if (mode !== 'list') return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return
      const target = event.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return
      }
      const key = event.key.toLowerCase()
      if (key === 'j' || key === 'k') {
        event.preventDefault()
        const next = moveReviewFocus(focusItems, focusedKey, key === 'j' ? 1 : -1)
        setFocusedKey(next)
        if (next) {
          document
            .getElementById(`review-item-${next}`)
            ?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        }
      } else if (key === 'a' || key === 'r') {
        const item = focusItems.find((i) => i.key === focusedKey)
        if (!item) return
        event.preventDefault()
        actOnFocusItem(item, key === 'a')
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [mode, focusItems, focusedKey, actOnFocusItem])

  if (!sketchId) {
    return <p className="text-xs text-muted-foreground px-3 py-3">No sketch selected.</p>
  }

  const show = (section: Exclude<ReviewTab, 'all'>) => tab === 'all' || tab === section
  // Address verdict is not a decision count; its badge is hidden (null).
  const tabCounts: Record<ReviewTab, number | null> = {
    all:
      candidates.length +
      (queue?.shared_identifiers.length ?? 0) +
      (queue?.relationship_suggestions.length ?? 0) +
      (queue?.contradictions.length ?? 0),
    merges: candidates.length,
    suggestions:
      (queue?.shared_identifiers.length ?? 0) +
      (queue?.relationship_suggestions.length ?? 0),
    contradictions: queue?.contradictions.length ?? 0,
    address: null,
    steps: queue?.next_steps.length ?? 0,
    jobs: jobs.length
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="flex items-center justify-between px-3 py-2 border-b">
        <div className="flex items-center gap-1.5">
          <span className="text-xs font-medium mr-1">Review queue</span>
          <Button
            size="sm"
            variant={mode === 'list' ? 'default' : 'outline'}
            className="h-6 text-[11px] px-2"
            onClick={() => setMode('list')}
          >
            List
          </Button>
          <Button
            size="sm"
            variant={mode === 'triage' ? 'default' : 'outline'}
            className="h-6 text-[11px] px-2"
            onClick={() => setMode('triage')}
          >
            <Keyboard className="h-3 w-3 mr-1" /> Triage
          </Button>
        </div>
        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={load} disabled={loading}>
          <RefreshCw className={`h-3 w-3 mr-1 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </Button>
      </div>
      {mode === 'triage' ? (
        <TriageMode
          sketchId={sketchId}
          queue={queue}
          candidates={candidates}
          jobs={jobs}
          canEdit={canEdit}
          onReload={load}
          onExit={() => setMode('list')}
        />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-1 px-3 py-1.5 border-b">
            {REVIEW_TABS.map((t) => (
              <Button
                key={t.id}
                size="sm"
                variant={tab === t.id ? 'secondary' : 'ghost'}
                className="h-6 text-[11px] px-1.5"
                onClick={() => setTab(t.id)}
              >
                {t.label}
                {tabCounts[t.id] != null && (
                  <Badge variant="outline" className="ml-1 text-[10px] px-1 py-0">
                    {tabCounts[t.id]}
                  </Badge>
                )}
              </Button>
            ))}
            <span className="ml-auto text-[10px] text-muted-foreground" title="Keyboard: j/k move, a accept, r reject/dismiss">
              j/k · a/r
            </span>
          </div>
          <ScrollArea className="flex-1 min-h-0">
            <div className="px-3 pb-4 space-y-2">
              {show('merges') && (
                <MergeCandidatesSection
                  candidates={candidates}
                  busy={busy}
                  canEdit={canEdit}
                  sketchId={sketchId}
                  focusedKey={focusedKey}
                  onDecide={decide}
                  onRetry={retryCandidate}
                  onExcluded={() => void load()}
                  onBatchDismissLowConfidence={batchDismissLowConfidence}
                />
              )}
              {show('suggestions') && (
                <SuggestionsSection
                  sharedIdentifiers={queue?.shared_identifiers ?? []}
                  relationshipSuggestions={queue?.relationship_suggestions ?? []}
                  busy={busy}
                  canEdit={canEdit}
                  focusedKey={focusedKey}
                  onDismissShared={(i) => dismissSuggestion(i.key, 'shared_identifier')}
                  onDiscussShared={discussSharedIdentifier}
                  onPromoteHolder={promoteHolder}
                  onAcceptRelationship={acceptRelationship}
                  onDismissRelationship={(s) => dismissSuggestion(s.key, 'relationship')}
                  onDiscussRelationship={discussRelationship}
                />
              )}
              {show('contradictions') && (
                <ContradictionsSection
                  contradictions={queue?.contradictions ?? []}
                  busy={busy}
                  busyReviews={busyReviews}
                  busyContradictionActions={busyContradictionActions}
                  reviewAllBusy={reviewAllBusy}
                  canEdit={canEdit}
                  focusedKey={focusedKey}
                  onReviewAll={reviewAllContradictions}
                  onAiReview={aiReviewContradiction}
                  onResolve={resolveContradiction}
                  onRunEnricher={runContradictionEnricher}
                />
              )}
              {show('contradictions') && (queue?.flagged_nodes.length ?? 0) > 0 && (
                <>
                  <SectionTitle
                    icon={<AlertTriangle className="h-3.5 w-3.5 text-muted-foreground" />}
                    title="Flagged nodes"
                    count={queue!.flagged_nodes.length}
                  />
                  {queue!.flagged_nodes.map((n, i) => (
                    <div key={i} className="rounded-lg border bg-card p-3 space-y-1">
                      <div className="flex items-start justify-between gap-2">
                        <p className="text-sm font-medium">{n.label}</p>
                        <AgeBadge firstSeenAt={n.first_seen_at ?? null} />
                      </div>
                      {n.reason && (
                        <p className="text-[11px] text-muted-foreground leading-relaxed">
                          {n.reason}
                        </p>
                      )}
                    </div>
                  ))}
                </>
              )}
              {show('address') && (
                <AddressVerdictSection key={sketchId} sketchId={sketchId} />
              )}
              {show('steps') && (
                <NextStepsSection
                  steps={queue?.next_steps ?? []}
                  busy={busy}
                  busySteps={busySteps}
                  canEdit={canEdit}
                  onLaunch={launchStep}
                  onPromote={promoteStep}
                  onRetryJob={retryJob}
                  onOpenReview={scrollToSection}
                />
              )}
              {show('jobs') && (
                <JobsSection
                  jobs={jobs}
                  busy={busy}
                  busyPrerequisites={busyPrerequisites}
                  canEdit={canEdit}
                  executedPairs={executedPairs}
                  onRetry={retryJob}
                  onRunPrerequisite={runPrerequisite}
                />
              )}
            </div>
          </ScrollArea>
        </>
      )}
    </div>
  )
})
