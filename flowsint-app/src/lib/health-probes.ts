/**
 * Service diagnostics for the status bar (review F5): Flowsint API,
 * host API, Chrome CDP, and FLM (local LLM).
 *
 * Only the API has a browser-reachable health endpoint by default
 * (GET /health on VITE_API_URL). The host API / Chrome CDP / FLM
 * live on the investigator's machine/tailnet and are probed only
 * when their base URLs are configured at build time:
 *   VITE_HOST_API_URL    e.g. http://100.x.y.z:8765   (-> /health)
 *   VITE_CHROME_CDP_URL  e.g. http://100.x.y.z:9222   (-> /json/version)
 *   VITE_FLM_URL         e.g. http://100.x.y.z:52625  (-> /v1/models)
 * Unconfigured services report 'unconfigured' with a launch/config
 * hint instead of a false offline alarm. Probe failures (network,
 * CORS, timeout, non-2xx) report 'offline' — from the browser's
 * seat that is the honest answer.
 */

export type ServiceStatus = 'online' | 'offline' | 'unconfigured' | 'checking'

export interface ServiceProbe {
  id: 'api' | 'host-api' | 'chrome-cdp' | 'flm'
  label: string
  /** Health URL, or null when not configured. */
  url: string | null
  /** What to do when it is down/unconfigured. */
  hint: string
}

export interface ServiceHealth extends ServiceProbe {
  status: ServiceStatus
  /** Round-trip ms when online. */
  latencyMs: number | null
  detail: string | null
}

const trimSlash = (url: string) => url.replace(/\/+$/, '')

export const serviceProbes = (env: Record<string, string | undefined>): ServiceProbe[] => {
  const apiBase = env.VITE_API_URL ? trimSlash(env.VITE_API_URL) : ''
  return [
    {
      id: 'api',
      label: 'API',
      url: `${apiBase}/health`,
      hint: 'Flowsint API (Docker: flowsint-api). Check the API container / SER6 stack.'
    },
    {
      id: 'host-api',
      label: 'Host API',
      url: env.VITE_HOST_API_URL ? `${trimSlash(env.VITE_HOST_API_URL)}/health` : null,
      hint: 'Set VITE_HOST_API_URL to the host-api base URL; start host-api/tps_host_api.py on Kali.'
    },
    {
      id: 'chrome-cdp',
      label: 'Chrome CDP',
      url: env.VITE_CHROME_CDP_URL
        ? `${trimSlash(env.VITE_CHROME_CDP_URL)}/json/version`
        : null,
      hint: 'Set VITE_CHROME_CDP_URL; launch Chrome with --remote-debugging-port=9222 (chrome-main profile).'
    },
    {
      id: 'flm',
      label: 'FLM',
      url: env.VITE_FLM_URL ? `${trimSlash(env.VITE_FLM_URL)}/v1/models` : null,
      hint: 'Set VITE_FLM_URL to the FastFlowLM base URL; start FLM serving qwen3.5-dflash2:4b on Kali.'
    }
  ]
}

export const probeService = async (
  probe: ServiceProbe,
  fetchFn: typeof fetch = fetch,
  timeoutMs = 4000
): Promise<ServiceHealth> => {
  if (!probe.url) {
    return { ...probe, status: 'unconfigured', latencyMs: null, detail: 'not configured' }
  }
  const started = Date.now()
  try {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    try {
      const response = await fetchFn(probe.url, {
        method: 'GET',
        signal: controller.signal
      })
      const latencyMs = Date.now() - started
      if (response.ok) {
        return { ...probe, status: 'online', latencyMs, detail: `${latencyMs}ms` }
      }
      return {
        ...probe,
        status: 'offline',
        latencyMs,
        detail: `HTTP ${response.status}`
      }
    } finally {
      clearTimeout(timer)
    }
  } catch (error) {
    return {
      ...probe,
      status: 'offline',
      latencyMs: null,
      detail:
        error instanceof Error && error.name === 'AbortError'
          ? 'timeout'
          : 'unreachable'
    }
  }
}

export const probeAllServices = async (
  env: Record<string, string | undefined>,
  fetchFn: typeof fetch = fetch
): Promise<ServiceHealth[]> =>
  Promise.all(serviceProbes(env).map((probe) => probeService(probe, fetchFn)))
