import { memo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'
import {
  probeAllServices,
  type ServiceHealth,
  type ServiceStatus
} from '@/lib/health-probes'

/**
 * Status-bar service diagnostics (review F5): API / host API /
 * Chrome CDP / FLM dots with a detail popover. Unconfigured
 * services are gray with a config/launch hint, never a false alarm.
 */

const STATUS_DOT: Record<ServiceStatus, string> = {
  online: 'bg-emerald-500',
  offline: 'bg-red-500',
  unconfigured: 'bg-muted-foreground/40',
  checking: 'bg-amber-500 animate-pulse'
}

const STATUS_LABEL: Record<ServiceStatus, string> = {
  online: 'online',
  offline: 'offline',
  unconfigured: 'not configured',
  checking: 'checking…'
}

export const ServiceHealthIndicator = memo(function ServiceHealthIndicator() {
  const { data, isFetching, refetch } = useQuery({
    queryKey: ['service-health'],
    queryFn: () =>
      probeAllServices({
        VITE_API_URL: import.meta.env.VITE_API_URL,
        VITE_HOST_API_URL: import.meta.env.VITE_HOST_API_URL,
        VITE_CHROME_CDP_URL: import.meta.env.VITE_CHROME_CDP_URL,
        VITE_FLM_URL: import.meta.env.VITE_FLM_URL
      }),
    refetchInterval: 30_000,
    staleTime: 15_000
  })

  const services: ServiceHealth[] =
    data ??
    (['API', 'Host API', 'Chrome CDP', 'FLM'] as const).map((label, i) => ({
      id: (['api', 'host-api', 'chrome-cdp', 'flm'] as const)[i],
      label,
      url: null,
      hint: '',
      status: 'checking' as ServiceStatus,
      latencyMs: null,
      detail: null
    }))

  const summary = services
    .map((s) => `${s.label}: ${STATUS_LABEL[s.status]}${s.detail ? ` (${s.detail})` : ''}`)
    .join(' · ')

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="h-6 gap-1.5 px-1.5 text-xs hover:bg-accent"
          title={summary}
        >
          {services.map((s) => (
            <span key={s.id} className="flex items-center gap-1">
              <span className={cn('h-1.5 w-1.5 rounded-full', STATUS_DOT[s.status])} />
              <span className="hidden xl:inline">{s.label}</span>
            </span>
          ))}
        </Button>
      </PopoverTrigger>
      <PopoverContent side="top" align="end" className="w-80 p-3">
        <div className="flex items-center justify-between pb-2">
          <span className="text-xs font-medium">Service diagnostics</span>
          <Button
            variant="ghost"
            size="sm"
            className="h-6 text-[11px] px-1.5"
            disabled={isFetching}
            onClick={() => refetch()}
          >
            {isFetching ? 'Checking…' : 'Re-check'}
          </Button>
        </div>
        <div className="space-y-2">
          {services.map((s) => (
            <div key={s.id} className="text-xs">
              <div className="flex items-center gap-1.5">
                <span className={cn('h-2 w-2 rounded-full shrink-0', STATUS_DOT[s.status])} />
                <span className="font-medium">{s.label}</span>
                <span className="text-muted-foreground">
                  {STATUS_LABEL[s.status]}
                  {s.detail && s.status !== 'unconfigured' ? ` · ${s.detail}` : ''}
                </span>
              </div>
              {s.url && (
                <div className="pl-3.5 font-mono text-[10px] text-muted-foreground break-all">
                  {s.url}
                </div>
              )}
              {s.status !== 'online' && s.hint && (
                <p className="pl-3.5 text-[11px] text-muted-foreground leading-relaxed">
                  {s.hint}
                </p>
              )}
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  )
})
