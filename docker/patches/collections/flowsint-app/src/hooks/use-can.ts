import { useMemo } from 'react'
import { useLoaderData } from '@tanstack/react-router'
import type { InvestigationRole } from '@/types'

type Action =
  | 'read'
  | 'create'
  | 'update'
  | 'delete'
  | 'manage'

export type Permissions = {
  can: (action: Action) => boolean
  canEdit: boolean
  canCreate: boolean
  canDelete: boolean
  canManage: boolean
  isViewer: boolean
  isOwner: boolean
  role: InvestigationRole | null
  /**
   * False while the role has not been resolved yet (loader data absent).
   * Distinct from a known viewer role: capabilities default to denied
   * while unknown, but callers must not present "View-only" as a verdict
   * until the role is known — a panel mounted before the role arrived
   * (e.g. the split node+edge details view right after a reload) would
   * otherwise freeze on the wrong message.
   */
  roleKnown: boolean
}

const ROLE_LEVEL: Record<InvestigationRole, number> = {
  owner: 4,
  admin: 3,
  editor: 2,
  viewer: 1
}

function canRolePerform(role: InvestigationRole | null, action: Action): boolean {
  if (!role) return false
  const level = ROLE_LEVEL[role]
  switch (action) {
    case 'read':
      return level >= 1
    case 'create':
    case 'update':
      return level >= 2
    case 'manage':
      return level >= 3
    case 'delete':
      return level >= 4
    default:
      return false
  }
}

export function useCan(role: InvestigationRole | null | undefined): Permissions {
  return useMemo(() => {
    const r = role ?? null
    const can = (action: Action) => canRolePerform(r, action)
    return {
      can,
      canEdit: can('update'),
      canCreate: can('create'),
      canDelete: can('delete'),
      canManage: can('manage'),
      isViewer: r === 'viewer',
      isOwner: r === 'owner',
      role: r,
      roleKnown: role !== undefined
    }
  }, [role])
}

/**
 * Read permissions from the $investigationId layout route loader data.
 * Works anywhere rendered under that route — including components in
 * RootLayout like DetailsPanel, since the route is active when they render.
 */
export function usePermissions(): Permissions {
  // Preserve `undefined` (loader data absent / route not matched) instead
  // of collapsing it to null, so callers can tell "role not loaded yet"
  // apart from "no role". Capabilities still default to denied.
  const role = useLoaderData({
    from: '/_auth/dashboard/investigations/$investigationId',
    select: (d: any) => d?.investigation?.current_user_role,
    strict: false,
  }) as InvestigationRole | null | undefined
  return useCan(role)
}
