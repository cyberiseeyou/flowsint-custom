import { fetchWithAuth } from './api'

export interface KeyProvider {
  key_name: string
  provider: string
  required: boolean
  configured: boolean
  source: 'vault' | 'env' | 'missing'
  enrichers: string[]
  testable: boolean
}

export interface KeyTestResult {
  key_name: string
  configured: boolean
  source: 'vault' | 'env' | 'missing'
  supported: boolean
  valid: boolean | null
  detail: string
}

export const keyService = {
  get: () => fetchWithAuth(`/api/keys`, { method: 'GET' }),
  getById: (key_id: string) => fetchWithAuth(`/api/keys/${key_id}`, { method: 'GET' }),
  create: (data: { name: string; key: string }) =>
    fetchWithAuth(`/api/keys/create`, {
      method: 'POST',
      body: JSON.stringify(data)
    }),
  chatKeyExists: () => fetchWithAuth(`/api/keys/chat-key-exists`, { method: 'GET' }),
  deleteById: (key_id: string) => fetchWithAuth(`/api/keys/${key_id}`, { method: 'DELETE' }),
  providers: (): Promise<KeyProvider[]> => fetchWithAuth(`/api/keys/providers`, { method: 'GET' }),
  test: (name: string): Promise<KeyTestResult> =>
    fetchWithAuth(`/api/keys/test`, {
      method: 'POST',
      body: JSON.stringify({ name })
    })
}
