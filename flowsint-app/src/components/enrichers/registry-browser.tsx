import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { formatDistanceToNow } from 'date-fns'
import {
  ArrowUpDown,
  LayoutGrid,
  List,
  Search,
  ShieldAlert,
  ShieldCheck,
  ShieldHalf
} from 'lucide-react'
import { enricherService } from '@/api/enricher-service'
import { queryKeys } from '@/api/query-keys'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow
} from '@/components/ui/table'
import ErrorState from '@/components/shared/error-state'
import type { RegistryEntry } from '@/types'
import {
  KeyStatusBadge,
  PostureBadge,
  SourceBadge,
  TypeFlow,
  formatSuccessRate
} from './enricher-badges'

type SortKey = 'name' | 'runs' | 'success' | 'lastRun'
type ViewMode = 'table' | 'cards'

const ALL = '__all__'

function uniqueSorted(values: (string | null | undefined)[]): string[] {
  return [...new Set(values.filter((v): v is string => Boolean(v)))].sort((a, b) =>
    a.localeCompare(b)
  )
}

function FilterSelect({
  label,
  value,
  onChange,
  options
}: {
  label: string
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string }[]
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="h-8 w-[150px] text-xs" aria-label={label}>
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{label}: All</SelectItem>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/**
 * Searchable/filterable browser over the full enricher registry:
 * every enricher with its input→output types, OPSEC posture,
 * required-key status, and run statistics.
 */
export function RegistryBrowser({
  onSelectEnricher
}: {
  onSelectEnricher: (name: string) => void
}) {
  const { data, isLoading, error, refetch } = useQuery<RegistryEntry[]>({
    queryKey: queryKeys.enrichers.registry,
    queryFn: () => enricherService.getRegistry()
  })

  const [search, setSearch] = useState('')
  const [inputType, setInputType] = useState(ALL)
  const [category, setCategory] = useState(ALL)
  const [posture, setPosture] = useState(ALL)
  const [keyStatus, setKeyStatus] = useState(ALL)
  const [source, setSource] = useState(ALL)
  const [sort, setSort] = useState<SortKey>('name')
  const [viewMode, setViewMode] = useState<ViewMode>('table')

  const entries = useMemo(() => data ?? [], [data])

  const filterOptions = useMemo(
    () => ({
      inputTypes: uniqueSorted(entries.map((e) => e.inputs?.type)),
      categories: uniqueSorted(entries.map((e) => e.category))
    }),
    [entries]
  )

  const postureCounts = useMemo(
    () => ({
      passive: entries.filter((e) => e.posture === 'passive').length,
      standard: entries.filter((e) => e.posture === 'standard').length,
      active: entries.filter((e) => e.posture === 'active').length,
      missingKey: entries.filter((e) => e.key_status === 'missing_key').length
    }),
    [entries]
  )

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase()
    const rows = entries.filter((entry) => {
      if (
        query &&
        !`${entry.name} ${entry.description ?? ''} ${entry.category ?? ''}`
          .toLowerCase()
          .includes(query)
      ) {
        return false
      }
      if (inputType !== ALL && entry.inputs?.type !== inputType) return false
      if (category !== ALL && entry.category !== category) return false
      if (posture !== ALL && entry.posture !== posture) return false
      if (keyStatus !== ALL && entry.key_status !== keyStatus) return false
      if (source !== ALL && entry.source !== source) return false
      return true
    })
    const sorted = [...rows]
    switch (sort) {
      case 'runs':
        sorted.sort((a, b) => b.stats.runs - a.stats.runs || a.name.localeCompare(b.name))
        break
      case 'success':
        sorted.sort(
          (a, b) =>
            (b.stats.success_rate ?? -1) - (a.stats.success_rate ?? -1) ||
            a.name.localeCompare(b.name)
        )
        break
      case 'lastRun':
        sorted.sort((a, b) =>
          (b.stats.last_run_at ?? '').localeCompare(a.stats.last_run_at ?? '')
        )
        break
      default:
        sorted.sort((a, b) => a.name.localeCompare(b.name))
    }
    return sorted
  }, [entries, search, inputType, category, posture, keyStatus, source, sort])

  if (error) {
    return (
      <ErrorState
        title="Couldn't load the enricher registry"
        description="Something went wrong while fetching the registry. Please try again."
        error={error}
        onRetry={() => refetch()}
      />
    )
  }

  return (
    <div className="space-y-4">
      {/* Posture summary */}
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{entries.length} enrichers</span>
        <span className="inline-flex items-center gap-1">
          <ShieldCheck className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
          {postureCounts.passive} passive
        </span>
        <span className="inline-flex items-center gap-1">
          <ShieldHalf className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
          {postureCounts.standard} standard
        </span>
        <span className="inline-flex items-center gap-1">
          <ShieldAlert className="h-3.5 w-3.5 text-rose-600 dark:text-rose-400" />
          {postureCounts.active} active
        </span>
        {postureCounts.missingKey > 0 && (
          <span>{postureCounts.missingKey} missing a required key</span>
        )}
      </div>

      {/* Search + filters */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1 sm:max-w-xs">
          <Search className="absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            placeholder="Search enrichers..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="h-8 pl-7 text-sm"
          />
        </div>
        <FilterSelect
          label="Input"
          value={inputType}
          onChange={setInputType}
          options={filterOptions.inputTypes.map((t) => ({ value: t, label: t }))}
        />
        <FilterSelect
          label="Category"
          value={category}
          onChange={setCategory}
          options={filterOptions.categories.map((c) => ({ value: c, label: c }))}
        />
        <FilterSelect
          label="Posture"
          value={posture}
          onChange={setPosture}
          options={[
            { value: 'passive', label: 'Passive' },
            { value: 'standard', label: 'Standard' },
            { value: 'active', label: 'Active' }
          ]}
        />
        <FilterSelect
          label="Keys"
          value={keyStatus}
          onChange={setKeyStatus}
          options={[
            { value: 'ready', label: 'Key ready' },
            { value: 'missing_key', label: 'Missing key' },
            { value: 'no_key_needed', label: 'No key needed' }
          ]}
        />
        <FilterSelect
          label="Source"
          value={source}
          onChange={setSource}
          options={[
            { value: 'host', label: 'Host' },
            { value: 'core', label: 'Core' },
            { value: 'template', label: 'Template' }
          ]}
        />
        <Select value={sort} onValueChange={(v) => setSort(v as SortKey)}>
          <SelectTrigger className="h-8 w-[150px] text-xs" aria-label="Sort">
            <ArrowUpDown className="mr-1 h-3 w-3" />
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="name">Sort: Name</SelectItem>
            <SelectItem value="runs">Sort: Most runs</SelectItem>
            <SelectItem value="success">Sort: Success rate</SelectItem>
            <SelectItem value="lastRun">Sort: Last run</SelectItem>
          </SelectContent>
        </Select>
        <div className="ml-auto flex items-center gap-1">
          <Button
            variant={viewMode === 'table' ? 'secondary' : 'ghost'}
            size="sm"
            className="h-8 px-2"
            onClick={() => setViewMode('table')}
            aria-label="Table view"
          >
            <List className="h-4 w-4" />
          </Button>
          <Button
            variant={viewMode === 'cards' ? 'secondary' : 'ghost'}
            size="sm"
            className="h-8 px-2"
            onClick={() => setViewMode('cards')}
            aria-label="Card view"
          >
            <LayoutGrid className="h-4 w-4" />
          </Button>
        </div>
      </div>

      <p className="text-xs text-muted-foreground">
        Showing {filtered.length} of {entries.length} enrichers
      </p>

      {isLoading ? (
        <div className="space-y-2">
          {Array.from({ length: 8 }).map((_, i) => (
            <Skeleton key={i} className="h-10 w-full" />
          ))}
        </div>
      ) : filtered.length === 0 ? (
        <div className="rounded-lg border border-dashed p-10 text-center">
          <p className="font-medium">No enrichers match these filters</p>
          <p className="mt-1 text-sm text-muted-foreground">
            Try a broader search or clear a filter.
          </p>
        </div>
      ) : viewMode === 'table' ? (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Enricher</TableHead>
                <TableHead>Input → Output</TableHead>
                <TableHead>Posture</TableHead>
                <TableHead>Keys</TableHead>
                <TableHead className="text-right">Runs</TableHead>
                <TableHead className="text-right">Success</TableHead>
                <TableHead className="text-right">Avg nodes</TableHead>
                <TableHead className="text-right">Last run</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filtered.map((entry) => (
                <TableRow
                  key={entry.name}
                  className="cursor-pointer"
                  onClick={() => onSelectEnricher(entry.name)}
                >
                  <TableCell>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[13px] font-medium">{entry.name}</span>
                      <SourceBadge source={entry.source} />
                    </div>
                    <p className="mt-0.5 line-clamp-1 max-w-md text-xs text-muted-foreground">
                      {entry.description || entry.category || ''}
                    </p>
                    {(entry.inherited_custom_types?.length ?? 0) > 0 && (
                      <p className="mt-0.5 text-[11px] text-muted-foreground">
                        Also runs on{' '}
                        {entry.inherited_custom_types!
                          .map((t) => `${t.name} (via ${t.via})`)
                          .join(', ')}
                      </p>
                    )}
                  </TableCell>
                  <TableCell>
                    <TypeFlow
                      input={entry.inputs?.type ?? 'Any'}
                      output={entry.outputs?.type ?? 'Any'}
                    />
                  </TableCell>
                  <TableCell>
                    <PostureBadge posture={entry.posture} rationale={entry.posture_rationale} />
                  </TableCell>
                  <TableCell>
                    <KeyStatusBadge
                      keyStatus={entry.key_status}
                      requiredKeys={entry.required_keys}
                    />
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{entry.stats.runs}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatSuccessRate(entry.stats.success_rate)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {entry.stats.avg_created_nodes ?? '—'}
                  </TableCell>
                  <TableCell className="text-right text-xs text-muted-foreground">
                    {entry.stats.last_run_at
                      ? formatDistanceToNow(new Date(entry.stats.last_run_at), {
                          addSuffix: true
                        })
                      : 'Never'}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {filtered.map((entry) => (
            <Card
              key={entry.name}
              className="cursor-pointer transition-all hover:border-primary/50 hover:shadow-md"
              onClick={() => onSelectEnricher(entry.name)}
            >
              <CardHeader className="pb-2">
                <div className="flex items-start justify-between gap-2">
                  <CardTitle className="font-mono text-sm">{entry.name}</CardTitle>
                  <SourceBadge source={entry.source} />
                </div>
                <CardDescription className="line-clamp-2">
                  {entry.description || 'No description'}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                <TypeFlow
                  input={entry.inputs?.type ?? 'Any'}
                  output={entry.outputs?.type ?? 'Any'}
                />
                <div className="flex flex-wrap items-center gap-1.5">
                  <PostureBadge posture={entry.posture} rationale={entry.posture_rationale} />
                  <KeyStatusBadge
                    keyStatus={entry.key_status}
                    requiredKeys={entry.required_keys}
                  />
                  {(entry.inherited_custom_types ?? []).map((t) => (
                    <span
                      key={t.name}
                      className="inline-flex items-center rounded-full border border-primary/30 bg-primary/5 px-2 py-0.5 text-[11px] font-medium text-primary"
                      title={`Inherited through the ${t.via} base type`}
                    >
                      {t.name} via {t.via}
                    </span>
                  ))}
                </div>
                <p className="text-xs text-muted-foreground">
                  {entry.stats.runs} runs · {formatSuccessRate(entry.stats.success_rate)}{' '}
                  success
                  {entry.stats.last_run_at
                    ? ` · last ${formatDistanceToNow(new Date(entry.stats.last_run_at), { addSuffix: true })}`
                    : ' · never run'}
                </p>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  )
}
