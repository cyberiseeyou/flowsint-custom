import { createFileRoute, redirect } from '@tanstack/react-router'

/** Moved to Settings → Custom Types; keep old links working. */
export const Route = createFileRoute('/_auth/dashboard/custom-types/$typeId')({
  beforeLoad: ({ params }) => {
    throw redirect({
      to: '/dashboard/settings/custom-types/$typeId',
      params: { typeId: params.typeId }
    })
  }
})
