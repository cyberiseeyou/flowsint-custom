import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { keyService, type KeyProvider, type KeyTestResult } from '@/api/key-service'
import { queryKeys } from '@/api/query-keys'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from '@/components/ui/dialog'
import { KeyRound, Loader2, PlugZap, CheckCircle2, XCircle, HelpCircle } from 'lucide-react'
import { toast } from 'sonner'

function statusLabel(provider: KeyProvider): string {
  if (!provider.configured) return provider.required ? 'Required — not configured' : 'Not configured'
  return provider.source === 'vault' ? 'Configured (Vault)' : 'Configured (Environment)'
}

function TestResultLine({ result }: { result: KeyTestResult }) {
  if (!result.supported) {
    return (
      <span className="flex items-center gap-1.5 text-muted-foreground">
        <HelpCircle className="h-3.5 w-3.5" />
        {result.detail}
      </span>
    )
  }
  if (result.valid === true) {
    return (
      <span className="flex items-center gap-1.5 text-emerald-600 dark:text-emerald-400">
        <CheckCircle2 className="h-3.5 w-3.5" />
        {result.detail}
      </span>
    )
  }
  if (result.valid === false) {
    return (
      <span className="flex items-center gap-1.5 text-destructive">
        <XCircle className="h-3.5 w-3.5" />
        {result.detail}
      </span>
    )
  }
  return (
    <span className="flex items-center gap-1.5 text-muted-foreground">
      <HelpCircle className="h-3.5 w-3.5" />
      {result.detail}
    </span>
  )
}

function ProviderCard({ provider }: { provider: KeyProvider }) {
  const queryClient = useQueryClient()
  const [dialogOpen, setDialogOpen] = useState(false)
  const [apiKey, setApiKey] = useState('')
  const [testResult, setTestResult] = useState<KeyTestResult | null>(null)

  const saveMutation = useMutation({
    mutationFn: () => keyService.create({ name: provider.key_name, key: apiKey }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.keys.list })
      queryClient.invalidateQueries({ queryKey: queryKeys.keys.providers })
      queryClient.invalidateQueries({ queryKey: ['enrichers'] })
      setDialogOpen(false)
      setApiKey('')
      setTestResult(null)
      toast.success(`${provider.provider} key saved to the vault.`)
    },
    onError: (error) => {
      toast.error('Failed to save the key. Please try again.')
      console.error('Error saving provider key:', error)
    }
  })

  const testMutation = useMutation({
    mutationFn: () => keyService.test(provider.key_name),
    onSuccess: (result) => setTestResult(result),
    onError: (error) => {
      toast.error('Connection test failed to run.')
      console.error('Error testing provider key:', error)
    }
  })

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex items-start justify-between gap-3">
          <div className="space-y-1">
            <CardTitle className="text-base flex items-center gap-2">
              <KeyRound className="h-4 w-4 text-muted-foreground" />
              {provider.provider}
            </CardTitle>
            <CardDescription className="font-mono text-xs">{provider.key_name}</CardDescription>
          </div>
          <Badge
            variant="outline"
            className={
              provider.configured
                ? 'border-emerald-500/50 text-emerald-600 dark:text-emerald-400'
                : provider.required
                  ? 'border-amber-500/50 text-amber-600 dark:text-amber-400'
                  : 'text-muted-foreground'
            }
          >
            {statusLabel(provider)}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-muted-foreground">
          Used by{' '}
          {provider.enrichers.length > 0
            ? provider.enrichers.join(', ')
            : 'no enrichers'}
          {provider.required ? ' (required)' : ' (optional — enrichers run keyless where supported)'}
        </p>
        {testResult && (
          <div className="text-xs">
            <TestResultLine result={testResult} />
          </div>
        )}
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => setDialogOpen(true)}>
            {provider.configured && provider.source === 'vault' ? 'Replace key' : 'Add key'}
          </Button>
          {provider.testable && (
            <Button
              size="sm"
              variant="ghost"
              disabled={!provider.configured || testMutation.isPending}
              onClick={() => testMutation.mutate()}
            >
              {testMutation.isPending ? (
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
              ) : (
                <PlugZap className="h-4 w-4 mr-2" />
              )}
              Test connection
            </Button>
          )}
        </div>
      </CardContent>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-[425px]">
          <DialogHeader>
            <DialogTitle>
              {provider.configured && provider.source === 'vault' ? 'Replace' : 'Add'} {provider.provider} key
            </DialogTitle>
            <DialogDescription>
              Stored encrypted in your vault as <span className="font-mono">{provider.key_name}</span>.
              Enrichers resolve it vault-first, with the environment as fallback.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2 py-4">
            <Label htmlFor={`key-${provider.key_name}`}>API Key</Label>
            <Input
              id={`key-${provider.key_name}`}
              type="password"
              placeholder={`Enter your ${provider.provider} API key`}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)} disabled={saveMutation.isPending}>
              Cancel
            </Button>
            <Button onClick={() => saveMutation.mutate()} disabled={saveMutation.isPending || !apiKey.trim()}>
              {saveMutation.isPending && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              Save key
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}

export function ProviderCards() {
  const { data: providers = [], isLoading } = useQuery<KeyProvider[]>({
    queryKey: queryKeys.keys.providers,
    queryFn: () => keyService.providers()
  })

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground py-4">
        <Loader2 className="h-4 w-4 animate-spin" />
        Loading provider keys…
      </div>
    )
  }

  if (providers.length === 0) return null

  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-base font-semibold">Provider keys</h3>
        <p className="text-sm text-muted-foreground">
          Keys your enrichers can use, with live configured status. Vault entries win over
          environment variables of the same name.
        </p>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {providers.map((provider) => (
          <ProviderCard key={provider.key_name} provider={provider} />
        ))}
      </div>
    </div>
  )
}
