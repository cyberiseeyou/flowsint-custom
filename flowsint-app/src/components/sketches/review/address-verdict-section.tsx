import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ExternalLink, Loader2, MapPin, RefreshCw } from 'lucide-react'
import { useGraphStore } from '@/stores/graph-store'
import { SectionTitle } from './review-shared'
import {
  addressVerdictService,
  formatVerdictDate,
  formatVerdictScore,
  peopleFromNodes,
  verdictCategoryMeta,
  type AddressCandidate,
  type AddressVerdictResponse
} from '@/api/address-verdict-service'

/**
 * Address verdict section: the backend's call on which reported
 * address for a person is current, with Admiralty confidence,
 * rationale, what would confirm it, and every candidate address
 * with its sources. Defaults to the primary subject (backend picks
 * when no person_uuid is sent); the picker switches to any
 * Individual node in the loaded graph.
 */

const CategoryBadge = ({ category }: { category: string | null | undefined }) => {
  const meta = verdictCategoryMeta(category)
  return (
    <Badge variant="outline" className={`text-[10px] px-1.5 py-0 shrink-0 ${meta.className}`}>
      {meta.label}
    </Badge>
  )
}

const CandidateCard = memo(({ candidate }: { candidate: AddressCandidate }) => (
  <div className="rounded-lg border bg-card p-3 space-y-2">
    <div className="flex items-start justify-between gap-2">
      <p className="text-sm font-medium leading-snug">{candidate.address}</p>
      <CategoryBadge category={candidate.category} />
    </div>
    {candidate.normalized && candidate.normalized !== candidate.address && (
      <p className="text-[11px] text-muted-foreground">Normalized: {candidate.normalized}</p>
    )}
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
        Score {formatVerdictScore(candidate.score)}
      </Badge>
      <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
        {candidate.independent_sources} independent source
        {candidate.independent_sources === 1 ? '' : 's'}
      </Badge>
      {(candidate.source_tiers ?? []).length > 0 && (
        <Badge variant="outline" className="text-[10px] px-1.5 py-0 font-normal">
          Tiers {(candidate.source_tiers ?? []).join(', ')}
        </Badge>
      )}
      <Badge variant="outline" className="text-[10px] px-1.5 py-0 font-normal">
        Latest reported {formatVerdictDate(candidate.latest_reported_date)}
      </Badge>
      {candidate.is_current_flag && (
        <Badge
          variant="outline"
          className="text-[10px] px-1.5 py-0 bg-green-500/15 text-green-600 dark:text-green-400 border-green-500/30"
        >
          Flagged current
        </Badge>
      )}
      {candidate.stale_flag && (
        <Badge
          variant="outline"
          className="text-[10px] px-1.5 py-0 bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/30"
        >
          Stale
        </Badge>
      )}
    </div>
    {(candidate.sources ?? []).length > 0 && (
      <ul className="space-y-1">
        {(candidate.sources ?? []).map((source, i) => (
          <li
            key={`${source.source}-${source.reported_date ?? ''}-${i}`}
            className="text-[11px] text-muted-foreground leading-relaxed"
          >
            <span className="text-foreground">{source.source}</span>
            {source.tier != null && <> · tier {source.tier}</>}
            {source.reported_date && (
              <> · reported {formatVerdictDate(source.reported_date)}</>
            )}
            {source.collected_at && (
              <> · collected {formatVerdictDate(source.collected_at)}</>
            )}
            {source.url && (
              <>
                {' · '}
                <a
                  href={source.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-0.5 underline underline-offset-2 hover:text-foreground"
                >
                  source <ExternalLink className="h-3 w-3" />
                </a>
              </>
            )}
          </li>
        ))}
      </ul>
    )}
  </div>
))

export const AddressVerdictSection = memo(function AddressVerdictSection({
  sketchId
}: {
  sketchId: string
}) {
  const nodes = useGraphStore((s) => s.nodes)
  const people = useMemo(() => peopleFromNodes(nodes), [nodes])
  // '' = let the backend pick the primary subject.
  const [selectedUuid, setSelectedUuid] = useState('')
  const [data, setData] = useState<AddressVerdictResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestSeq = useRef(0)

  const load = useCallback(
    async (personUuid: string) => {
      const seq = ++requestSeq.current
      setLoading(true)
      setError(null)
      try {
        const result = await addressVerdictService.getAddressVerdict(
          sketchId,
          personUuid || null
        )
        if (requestSeq.current === seq) setData(result)
      } catch (err) {
        if (requestSeq.current === seq) {
          setError(err instanceof Error ? err.message : 'Failed to load address verdict.')
        }
      } finally {
        if (requestSeq.current === seq) setLoading(false)
      }
    },
    [sketchId]
  )

  useEffect(() => {
    void load(selectedUuid)
  }, [load, selectedUuid])

  const verdict = data?.verdict
  const candidates = data?.candidates ?? []
  // Keep the picker honest when the resolved/selected person is not
  // in the loaded graph (e.g. graph not loaded yet, backend default).
  const extraPerson =
    data?.person_uuid && !people.some((p) => p.uuid === data.person_uuid)
      ? { uuid: data.person_uuid, label: data.person_label ?? data.person_uuid.slice(0, 8) }
      : null

  return (
    <>
      <SectionTitle
        icon={<MapPin className="h-3.5 w-3.5 text-muted-foreground" />}
        title="Address verdict"
        count={candidates.length}
        action={
          <Button
            size="sm"
            variant="ghost"
            className="h-6 text-[11px] px-1.5"
            onClick={() => void load(selectedUuid)}
            disabled={loading}
          >
            <RefreshCw className={`h-3 w-3 mr-1 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
        }
      />
      <div className="flex items-center gap-2">
        <label className="text-[11px] text-muted-foreground shrink-0" htmlFor="address-verdict-person">
          Person
        </label>
        <select
          id="address-verdict-person"
          className="h-7 text-xs rounded-md border bg-background px-1.5 flex-1 min-w-0"
          value={selectedUuid}
          onChange={(e) => setSelectedUuid(e.target.value)}
        >
          <option value="">Primary subject (auto)</option>
          {extraPerson && <option value={extraPerson.uuid}>{extraPerson.label}</option>}
          {people.map((person) => (
            <option key={person.uuid} value={person.uuid}>
              {person.label}
              {person.isPrimary ? ' — primary subject' : person.role ? ` — ${person.role}` : ''}
            </option>
          ))}
        </select>
      </div>

      {loading && !data && (
        <p className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <Loader2 className="h-3 w-3 animate-spin" /> Loading address verdict…
        </p>
      )}
      {error && (
        <div className="rounded-lg border bg-card p-3 space-y-2">
          <p className="text-[11px] text-red-600 dark:text-red-400 leading-relaxed">{error}</p>
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs"
            onClick={() => void load(selectedUuid)}
            disabled={loading}
          >
            Retry
          </Button>
        </div>
      )}

      {data && verdict && (
        <div className="rounded-lg border bg-card p-3 space-y-2">
          <div className="flex items-start justify-between gap-2">
            <p className="text-sm font-medium leading-snug">
              {verdict.address ?? 'No address on record'}
            </p>
            <CategoryBadge category={verdict.category} />
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {data.person_label && (
              <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
                {data.person_label}
              </Badge>
            )}
            {verdict.confidence_admiralty && (
              <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                Admiralty {verdict.confidence_admiralty}
              </Badge>
            )}
            <Badge variant="outline" className="text-[10px] px-1.5 py-0 font-normal">
              Score {formatVerdictScore(verdict.score)}
            </Badge>
            {data.generated_at && (
              <span
                className="text-[10px] text-muted-foreground"
                title={data.generated_at}
              >
                Generated {formatVerdictDate(data.generated_at)}
              </span>
            )}
          </div>
          {(verdict.rationale ?? []).length > 0 && (
            <div className="space-y-1">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Rationale
              </p>
              <ul className="list-disc pl-4 space-y-0.5">
                {(verdict.rationale ?? []).map((line, i) => (
                  <li key={i} className="text-[11px] text-muted-foreground leading-relaxed">
                    {line}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(verdict.what_would_confirm ?? []).length > 0 && (
            <div className="space-y-1">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                What would confirm
              </p>
              <ul className="list-disc pl-4 space-y-0.5">
                {(verdict.what_would_confirm ?? []).map((line, i) => (
                  <li key={i} className="text-[11px] text-muted-foreground leading-relaxed">
                    {line}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {data && candidates.length > 0 && (
        <>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground pt-1">
            Candidate addresses
          </p>
          {candidates.map((candidate, i) => (
            <CandidateCard
              key={`${candidate.normalized ?? candidate.address}-${i}`}
              candidate={candidate}
            />
          ))}
        </>
      )}
      {data && !error && candidates.length === 0 && verdict?.category !== 'no_data' && (
        <p className="text-[11px] text-muted-foreground">No candidate addresses reported.</p>
      )}
    </>
  )
})
