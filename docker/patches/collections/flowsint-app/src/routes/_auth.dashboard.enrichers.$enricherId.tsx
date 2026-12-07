import { createFileRoute, redirect } from '@tanstack/react-router'

/** Templates moved to Settings → Enricher Templates; keep old links working. */
export const Route = createFileRoute('/_auth/dashboard/enrichers/$enricherId')({
  beforeLoad: ({ params }) => {
    throw redirect({
      to: '/dashboard/settings/templates/$enricherId',
      params: { enricherId: params.enricherId }
    })
  }
})
