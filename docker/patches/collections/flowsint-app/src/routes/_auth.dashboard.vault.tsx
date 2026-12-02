import { createFileRoute, redirect } from '@tanstack/react-router'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'

/** Moved to Settings → Vault; keep old links working. */
export const Route = createFileRoute('/_auth/dashboard/vault')({
  beforeLoad: () => {
    throw redirect({ to: SETTINGS_ROUTES.vault })
  }
})
