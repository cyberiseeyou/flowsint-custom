import { describe, it, expect, vi } from 'vitest'
import { probeAllServices, probeService, serviceProbes } from './health-probes'

describe('serviceProbes', () => {
  it('API defaults to same-origin /health, others unconfigured', () => {
    const probes = serviceProbes({})
    expect(probes.map((p) => [p.id, p.url])).toEqual([
      ['api', '/health'],
      ['host-api', null],
      ['chrome-cdp', null],
      ['flm', null]
    ])
  })
  it('builds health URLs from configured bases, trimming slashes', () => {
    const probes = serviceProbes({
      VITE_API_URL: 'https://flowsint.example/',
      VITE_HOST_API_URL: 'http://100.0.0.2:8765/',
      VITE_CHROME_CDP_URL: 'http://100.0.0.2:9222',
      VITE_FLM_URL: 'http://100.0.0.2:52625'
    })
    expect(probes.map((p) => p.url)).toEqual([
      'https://flowsint.example/health',
      'http://100.0.0.2:8765/health',
      'http://100.0.0.2:9222/json/version',
      'http://100.0.0.2:52625/v1/models'
    ])
    expect(probes.every((p) => p.hint.length > 0)).toBe(true)
  })
})

describe('probeService', () => {
  const probe = serviceProbes({})[0]
  it('unconfigured never fetches', async () => {
    const fetchFn = vi.fn()
    const health = await probeService(serviceProbes({})[1], fetchFn as never)
    expect(health.status).toBe('unconfigured')
    expect(fetchFn).not.toHaveBeenCalled()
  })
  it('online on 2xx with latency, offline on HTTP error', async () => {
    const ok = await probeService(
      probe,
      vi.fn(async () => ({ ok: true, status: 200 })) as never
    )
    expect(ok.status).toBe('online')
    expect(ok.latencyMs).not.toBeNull()
    const bad = await probeService(
      probe,
      vi.fn(async () => ({ ok: false, status: 503 })) as never
    )
    expect(bad).toMatchObject({ status: 'offline', detail: 'HTTP 503' })
  })
  it('offline unreachable on network failure, timeout on abort', async () => {
    const down = await probeService(
      probe,
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }) as never
    )
    expect(down).toMatchObject({ status: 'offline', detail: 'unreachable' })
    const abort = new Error('aborted')
    abort.name = 'AbortError'
    const timed = await probeService(
      probe,
      vi.fn(async () => {
        throw abort
      }) as never
    )
    expect(timed.detail).toBe('timeout')
  })
})

describe('probeAllServices', () => {
  it('probes every service', async () => {
    const health = await probeAllServices(
      {},
      vi.fn(async () => ({ ok: true, status: 200 })) as never
    )
    expect(health.map((h) => h.status)).toEqual([
      'online',
      'unconfigured',
      'unconfigured',
      'unconfigured'
    ])
  })
})
