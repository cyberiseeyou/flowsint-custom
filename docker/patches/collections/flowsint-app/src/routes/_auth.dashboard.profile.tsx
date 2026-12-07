import { createFileRoute, redirect } from '@tanstack/react-router'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'

/** Moved to Settings → Profile; keep old links working. */
export const Route = createFileRoute('/_auth/dashboard/profile')({
  beforeLoad: () => {
    throw redirect({ to: SETTINGS_ROUTES.profile })
  }
})
