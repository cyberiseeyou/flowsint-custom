import { createFileRoute, redirect } from '@tanstack/react-router'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'

/** Moved to Settings → Custom Types; keep old links working. */
export const Route = createFileRoute('/_auth/dashboard/custom-types/')({
  beforeLoad: () => {
    throw redirect({ to: SETTINGS_ROUTES.customTypes })
  }
})
