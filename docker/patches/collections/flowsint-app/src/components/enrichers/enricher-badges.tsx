import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ArrowRight, KeyRound, ShieldAlert, ShieldCheck, ShieldHalf } from 'lucide-react'
import type {
  EnricherKeyStatus,
  EnricherPosture,
  EnricherSource,
  RequiredKey
} from '@/types'

const POSTURE_STYLES: Record<EnricherPosture, string> = {
  passive:
    'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
  standard:
    'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400',
  active: 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400'
}

const POSTURE_ICONS: Record<EnricherPosture, typeof ShieldCheck> = {
  passive: ShieldCheck,
  standard: ShieldHalf,
  active: ShieldAlert
}

const POSTURE_LABELS: Record<EnricherPosture, string> = {
  passive: 'Passive',
  standard: 'Standard',
  active: 'Active'
}

/** OPSEC posture chip with the mechanism rationale as a tooltip. */
export function PostureBadge({
  posture,
  rationale
}: {
  posture: EnricherPosture
  rationale?: string
}) {
  const Icon = POSTURE_ICONS[posture]
  const badge = (
    <Badge variant="outline" className={`gap-1 ${POSTURE_STYLES[posture]}`}>
      <Icon className="h-3 w-3" />
      {POSTURE_LABELS[posture]}
    </Badge>
  )
  if (!rationale) return badge
  return (
    <Tooltip>
      <TooltipTrigger asChild>{badge}</TooltipTrigger>
      <TooltipContent className="max-w-xs">{rationale}</TooltipContent>
    </Tooltip>
  )
}

/** Where the enricher executes: host OSINT API, in-container, or template. */
export function SourceBadge({ source }: { source: EnricherSource }) {
  const label = source === 'host' ? 'Host' : source === 'core' ? 'Core' : 'Template'
  return (
    <Badge variant="secondary" className="text-[10px] px-1.5 py-0">
      {label}
    </Badge>
  )
}

/** Roll-up of an enricher's required API keys. */
export function KeyStatusBadge({
  keyStatus,
  requiredKeys
}: {
  keyStatus: EnricherKeyStatus
  requiredKeys: RequiredKey[]
}) {
  if (keyStatus === 'no_key_needed') {
    return <span className="text-xs text-muted-foreground">No key</span>
  }
  const missing = requiredKeys.filter((k) => k.required && !k.configured)
  if (keyStatus === 'missing_key') {
    return (
      <Badge
        variant="outline"
        className="gap-1 border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
      >
        <KeyRound className="h-3 w-3" />
        Missing {missing.map((k) => k.name).join(', ')}
      </Badge>
    )
  }
  return (
    <Badge
      variant="outline"
      className="gap-1 border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
    >
      <KeyRound className="h-3 w-3" />
      Key ready
    </Badge>
  )
}

/** "Domain → Ip" type-flow label. */
export function TypeFlow({ input, output }: { input: string; output: string }) {
  return (
    <span className="inline-flex items-center gap-1 text-xs text-muted-foreground whitespace-nowrap">
      <span className="font-medium text-foreground">{input}</span>
      <ArrowRight className="h-3 w-3" />
      <span className="font-medium text-foreground">{output}</span>
    </span>
  )
}

/** Compact success-rate label ("83%" or "—" when never run). */
export function formatSuccessRate(rate: number | null): string {
  if (rate === null || rate === undefined) return '—'
  return `${Math.round(rate * 100)}%`
}

/** Compact duration label from seconds. */
export function formatDurationSeconds(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`
  const minutes = Math.floor(seconds / 60)
  const rest = Math.round(seconds % 60)
  return `${minutes}m ${rest}s`
}

/** Compact duration label from milliseconds. */
export function formatDurationMs(ms: number | null): string {
  if (ms === null || ms === undefined) return '—'
  return formatDurationSeconds(ms / 1000)
}
