import { createFileRoute, redirect } from '@tanstack/react-router'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'

export const Route = createFileRoute('/_auth/dashboard/settings/')({
  beforeLoad: () => {
    throw redirect({ to: SETTINGS_ROUTES.vault })
  }
})
