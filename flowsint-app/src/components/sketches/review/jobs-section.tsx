import { memo } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Loader2, Play } from 'lucide-react'
import { SectionTitle } from './review-shared'
import type { EnrichmentJob } from '@/api/investigation-records-service'

/** Enrichment jobs section (settled-ledger aware prerequisite runs). */

export const JobRow = memo(
  ({
    job,
    busy,
    busyPrerequisite,
    canEdit,
    executedPairs,
    onRetry,
    onRunPrerequisite
  }: {
    job: EnrichmentJob
    busy: boolean
    busyPrerequisite: string | null
    canEdit: boolean
    /** `${enricher}|${targetUuid}` pairs with any execution record. */
    executedPairs: Set<string>
    onRetry: (id: string) => void
    onRunPrerequisite: (job: EnrichmentJob, enricher: string) => void
  }) => {
    const incomplete = job.status === 'incomplete'
    const variant =
      job.status === 'succeeded'
        ? 'secondary'
        : job.status === 'failed'
          ? 'destructive'
          : 'outline'
    const changes =
      job.nodes_before != null && job.nodes_after != null
        ? ` · +${job.nodes_after - job.nodes_before} nodes, +${(job.edges_after ?? 0) - (job.edges_before ?? 0)} edges`
        : ''
    const outcome = job.outcome ?? null
    const prerequisites = outcome?.suggested_prerequisites ?? []
    return (
      <div className="rounded-lg border bg-card p-3 space-y-1">
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm font-medium truncate">{job.enricher_name}</p>
          <Badge
            variant={variant}
            className={`text-[10px] px-1.5 py-0 shrink-0 ${
              incomplete
                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/30'
                : ''
            }`}
          >
            {job.status}
          </Badge>
        </div>
        <p className="text-[11px] text-muted-foreground leading-relaxed">
          {(job.target_labels ?? []).filter(Boolean).join(', ') || 'graph'}
          {job.records_returned != null && ` · ${job.records_returned} records`}
          {changes}
        </p>
        {incomplete && outcome && (
          <div className="space-y-1.5">
            {outcome.reason && (
              <p className="text-[11px] leading-relaxed">{outcome.reason}</p>
            )}
            {(outcome.sources_unchecked ?? []).length > 0 && (
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                Not checked: {(outcome.sources_unchecked ?? []).join(', ')}
              </p>
            )}
            {prerequisites.length > 0 && (
              <>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  Suggested next tools: {prerequisites.join(', ')}. This
                  pair is settled and will not re-run — suggested tools
                  run once, on their own merits.
                </p>
                {canEdit && (
                  <div className="flex flex-wrap gap-2">
                    {prerequisites.map((enricher) => {
                      const alreadyExecuted = (job.target_node_uuids ?? []).some(
                        (uuid) => executedPairs.has(`${enricher}|${uuid}`)
                      )
                      return (
                        <Button
                          key={enricher}
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          disabled={
                            busy || busyPrerequisite !== null || alreadyExecuted
                          }
                          title={
                            alreadyExecuted
                              ? 'Already executed on this target — executed pairs never re-run.'
                              : undefined
                          }
                          onClick={() => onRunPrerequisite(job, enricher)}
                        >
                          {busyPrerequisite === enricher ? (
                            <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                          ) : (
                            <Play className="h-3 w-3 mr-1" />
                          )}
                          {alreadyExecuted
                            ? `${enricher} — Executed`
                            : `Run ${enricher}`}
                        </Button>
                      )
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        )}
        {job.error && (
          <p className="text-[11px] text-destructive leading-relaxed break-words">
            {job.error.slice(0, 240)}
          </p>
        )}
        {/* Retry is investigator-only and failed-only (no-rerun rule). */}
        {canEdit && job.status === 'failed' && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            disabled={busy}
            onClick={() => onRetry(job.id)}
          >
            <Play className="h-3 w-3 mr-1" /> Retry
          </Button>
        )}
      </div>
    )
  }
)

export const JobsSection = memo(function JobsSection({
  jobs,
  busy,
  busyPrerequisites,
  canEdit,
  executedPairs,
  onRetry,
  onRunPrerequisite
}: {
  jobs: EnrichmentJob[]
  busy: boolean
  busyPrerequisites: Record<string, string | null>
  canEdit: boolean
  executedPairs: Set<string>
  onRetry: (id: string) => void
  onRunPrerequisite: (job: EnrichmentJob, enricher: string) => void
}) {
  return (
    <>
      <SectionTitle
        icon={<Play className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Enrichment jobs"
        count={jobs.length}
      />
      {jobs.length === 0 && (
        <p className="text-[11px] text-muted-foreground">No enrichment jobs recorded yet.</p>
      )}
      {jobs.map((j) => (
        <JobRow
          key={j.id}
          job={j}
          busy={busy}
          busyPrerequisite={busyPrerequisites[j.id] ?? null}
          canEdit={canEdit}
          executedPairs={executedPairs}
          onRetry={onRetry}
          onRunPrerequisite={onRunPrerequisite}
        />
      ))}
    </>
  )
})
