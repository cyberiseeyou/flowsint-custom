import { useQuery } from '@tanstack/react-query'
import { formatDistanceToNow } from 'date-fns'
import { CheckCircle2, KeyRound, XCircle } from 'lucide-react'
import { enricherService } from '@/api/enricher-service'
import { queryKeys } from '@/api/query-keys'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle
} from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow
} from '@/components/ui/table'
import type { EnricherDetail } from '@/types'
import {
  KeyStatusBadge,
  PostureBadge,
  SourceBadge,
  TypeFlow,
  formatDurationSeconds,
  formatSuccessRate
} from './enricher-badges'

function SectionTitle({ children }: { children: React.ReactNode }) {
  return (
    <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
      {children}
    </h3>
  )
}

function GuidanceList({
  title,
  items
}: {
  title: string
  items: string[]
}) {
  if (!items || items.length === 0) return null
  return (
    <div>
      <p className="mb-1 text-xs font-medium">{title}</p>
      <ul className="list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  )
}

function StatCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-3">
      <p className="text-lg font-semibold tabular-nums">{value}</p>
      <p className="text-[11px] text-muted-foreground">{label}</p>
    </div>
  )
}

function RunStatusBadge({ status }: { status: string }) {
  const styles: Record<string, string> = {
    succeeded:
      'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
    incomplete:
      'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400',
    failed: 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400',
    running: 'border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400',
    queued: 'border-muted-foreground/30 bg-muted/40 text-muted-foreground',
    cancelled: 'border-muted-foreground/30 bg-muted/40 text-muted-foreground'
  }
  return (
    <Badge variant="outline" className={styles[status] ?? styles.queued}>
      {status}
    </Badge>
  )
}

/**
 * Detail sheet for one registry enricher: posture and key
 * status, input/output schemas, parameters, run statistics,
 * and recent runs.
 */
export function EnricherDetailSheet({
  enricherName,
  onClose
}: {
  enricherName: string | null
  onClose: () => void
}) {
  const { data, isLoading, error } = useQuery<EnricherDetail>({
    queryKey: queryKeys.enrichers.registryDetail(enricherName ?? ''),
    queryFn: () => enricherService.getDetail(enricherName as string),
    enabled: Boolean(enricherName)
  })

  const keyByName = new Map((data?.required_keys ?? []).map((k) => [k.name, k]))

  return (
    <Sheet open={Boolean(enricherName)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="flex w-full flex-col sm:max-w-xl">
        <SheetHeader>
          <SheetTitle className="font-mono text-base">{enricherName}</SheetTitle>
          <SheetDescription>
            {data?.description || 'Enricher detail'}
          </SheetDescription>
        </SheetHeader>

        <ScrollArea className="flex-1 pr-4">
          {isLoading ? (
            <div className="space-y-3 px-1">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : error || !data ? (
            <p className="px-1 text-sm text-destructive">
              Couldn't load this enricher's detail.
            </p>
          ) : (
            <div className="space-y-6 px-1 pb-6">
              {/* Identity */}
              <div className="flex flex-wrap items-center gap-2">
                <PostureBadge posture={data.posture} rationale={data.posture_rationale} />
                <SourceBadge source={data.source} />
                {data.category && <Badge variant="secondary">{data.category}</Badge>}
                <KeyStatusBadge
                  keyStatus={data.key_status}
                  requiredKeys={data.required_keys}
                />
              </div>
              <p className="text-sm text-muted-foreground">{data.posture_rationale}</p>

              {/* Guidance */}
              {data.guidance && (
                <div className="space-y-3">
                  <SectionTitle>Guidance</SectionTitle>
                  <p className="text-sm">{data.guidance.purpose}</p>
                  {!data.guidance.reviewed && (
                    <p className="text-xs text-amber-600 dark:text-amber-400">
                      Guidance not yet curated for this enricher — verify
                      behavior from the description before running.
                    </p>
                  )}
                  <GuidanceList
                    title={`Required inputs (${data.guidance.required_inputs.node_type})`}
                    items={data.guidance.required_inputs.identifier_requirements}
                  />
                  <GuidanceList
                    title={`Expected outputs (${data.guidance.expected_outputs.node_type})`}
                    items={data.guidance.expected_outputs.key_data}
                  />
                  <GuidanceList title="When to use" items={data.guidance.when_to_use} />
                  <GuidanceList
                    title="When not to use"
                    items={data.guidance.when_not_to_use}
                  />
                  <GuidanceList
                    title="Prerequisites"
                    items={data.guidance.prerequisites}
                  />
                </div>
              )}

              {/* I/O */}
              <div className="space-y-2">
                <SectionTitle>Input → Output</SectionTitle>
                <TypeFlow
                  input={data.inputs?.type ?? 'Any'}
                  output={data.outputs?.type ?? 'Any'}
                />
                <div className="grid grid-cols-2 gap-3">
                  <div className="rounded-lg border p-3">
                    <p className="mb-1 text-xs font-medium">
                      Input: {data.inputs?.type ?? 'Any'}
                    </p>
                    <ul className="space-y-0.5 text-xs text-muted-foreground">
                      {(data.inputs?.properties ?? []).map((p) => (
                        <li key={p.name}>
                          <span className="font-mono">{p.name}</span> · {p.type}
                        </li>
                      ))}
                      {(data.inputs?.properties ?? []).length === 0 && <li>No properties</li>}
                    </ul>
                  </div>
                  <div className="rounded-lg border p-3">
                    <p className="mb-1 text-xs font-medium">
                      Output: {data.outputs?.type ?? 'Any'}
                    </p>
                    <ul className="space-y-0.5 text-xs text-muted-foreground">
                      {(data.outputs?.properties ?? []).map((p) => (
                        <li key={p.name}>
                          <span className="font-mono">{p.name}</span> · {p.type}
                        </li>
                      ))}
                      {(data.outputs?.properties ?? []).length === 0 && <li>No properties</li>}
                    </ul>
                  </div>
                </div>
              </div>

              {/* Keys */}
              {data.required_keys.length > 0 && (
                <div className="space-y-2">
                  <SectionTitle>API keys</SectionTitle>
                  <div className="space-y-2">
                    {data.required_keys.map((key) => (
                      <div
                        key={key.name}
                        className="flex items-start gap-2 rounded-lg border p-3"
                      >
                        {key.configured ? (
                          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                        ) : (
                          <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
                        )}
                        <div className="min-w-0">
                          <p className="font-mono text-[13px] font-medium">
                            {key.name}
                            {key.required ? '' : ' (optional)'}
                          </p>
                          <p className="text-xs text-muted-foreground">
                            {key.configured
                              ? `Configured via ${key.configured_via === 'vault' ? 'your vault' : 'environment'}`
                              : 'Not configured — add it in Settings → Vault to enable this enricher.'}
                          </p>
                          {key.description && (
                            <p className="mt-0.5 text-xs text-muted-foreground">
                              {key.description}
                            </p>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Parameters */}
              {data.params_schema.length > 0 && (
                <div className="space-y-2">
                  <SectionTitle>Parameters</SectionTitle>
                  <div className="rounded-lg border">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Name</TableHead>
                          <TableHead>Type</TableHead>
                          <TableHead>Required</TableHead>
                          <TableHead>Default</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {data.params_schema.map((param) => {
                          const key = keyByName.get(param.name)
                          return (
                            <TableRow key={param.name}>
                              <TableCell>
                                <span className="font-mono text-[13px]">{param.name}</span>
                                {param.description && (
                                  <p className="mt-0.5 max-w-[220px] text-xs text-muted-foreground">
                                    {param.description}
                                  </p>
                                )}
                              </TableCell>
                              <TableCell>
                                {param.type === 'vaultSecret' ? (
                                  <span className="inline-flex items-center gap-1 text-xs">
                                    <KeyRound className="h-3 w-3" />
                                    vault secret
                                    {key
                                      ? key.configured
                                        ? ' · set'
                                        : ' · missing'
                                      : ''}
                                  </span>
                                ) : (
                                  param.type
                                )}
                              </TableCell>
                              <TableCell>{param.required ? 'Yes' : 'No'}</TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {param.default ?? '—'}
                              </TableCell>
                            </TableRow>
                          )
                        })}
                      </TableBody>
                    </Table>
                  </div>
                </div>
              )}

              {/* Stats */}
              <div className="space-y-2">
                <SectionTitle>Run statistics</SectionTitle>
                <div className="grid grid-cols-3 gap-2">
                  <StatCell label="Runs" value={String(data.stats.runs)} />
                  <StatCell
                    label="Success rate"
                    value={formatSuccessRate(data.stats.success_rate)}
                  />
                  <StatCell
                    label="Avg nodes created"
                    value={
                      data.stats.avg_created_nodes !== null
                        ? String(data.stats.avg_created_nodes)
                        : '—'
                    }
                  />
                  <StatCell
                    label="Avg duration"
                    value={formatDurationSeconds(data.stats.avg_duration_seconds)}
                  />
                  <StatCell label="Failed" value={String(data.stats.failed)} />
                  <StatCell label="Incomplete" value={String(data.stats.incomplete)} />
                </div>
                <p className="text-xs text-muted-foreground">
                  {data.stats.last_run_at
                    ? `Last run ${formatDistanceToNow(new Date(data.stats.last_run_at), { addSuffix: true })} (${data.stats.last_status})`
                    : 'Never run in your investigations.'}
                </p>
              </div>

              {/* Recent runs */}
              <div className="space-y-2">
                <SectionTitle>Recent runs</SectionTitle>
                {data.recent_runs.length === 0 ? (
                  <p className="text-sm text-muted-foreground">
                    No runs recorded yet.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {data.recent_runs.map((run) => (
                      <div key={run.job_id} className="rounded-lg border p-3">
                        <div className="flex items-center gap-2">
                          <RunStatusBadge status={run.status} />
                          <span className="truncate text-xs text-muted-foreground">
                            {run.target_labels.join(', ') || '—'}
                          </span>
                          <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">
                            {run.created_at
                              ? formatDistanceToNow(new Date(run.created_at), {
                                  addSuffix: true
                                })
                              : ''}
                          </span>
                        </div>
                        <p className="mt-1 text-xs text-muted-foreground">
                          {run.records_returned !== null
                            ? `${run.records_returned} record(s)`
                            : '—'}
                          {run.created_nodes !== null
                            ? ` · +${run.created_nodes} node(s)`
                            : ''}
                          {run.duration_seconds !== null
                            ? ` · ${formatDurationSeconds(run.duration_seconds)}`
                            : ''}
                        </p>
                        {run.error && (
                          <p className="mt-1 line-clamp-2 text-xs text-destructive">
                            {run.error}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Documentation */}
              {data.documentation && (
                <div className="space-y-2">
                  <SectionTitle>Documentation</SectionTitle>
                  <pre className="whitespace-pre-wrap rounded-lg border bg-muted/30 p-3 text-xs leading-relaxed">
                    {data.documentation}
                  </pre>
                </div>
              )}
            </div>
          )}
        </ScrollArea>
      </SheetContent>
    </Sheet>
  )
}
