import {
  Home,
  type LucideIcon,
  PanelLeft,
  PanelLeftClose,
  PanelLeftOpen,
  Puzzle,
  Settings,
  Workflow
} from 'lucide-react'
import { Link } from '@tanstack/react-router'
import { useLayoutStore } from '@/stores/layout-store'
import { Button } from '../ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '../ui/tooltip'
import { memo } from 'react'
import { isMac } from '@/lib/utils'
import { NavUser } from '../nav-user'
import { cn } from '@/utils/cn'
import { ENRICHERS_ROUTE, SETTINGS_ROUTES } from '@/lib/settings-routes'
import { useAuthStore } from '@/stores/auth-store'
import { getDisplayName } from '@/lib/user-display'

interface NavItem {
  icon: LucideIcon
  label: string
  href: string
  /** Match the route exactly (dashboard home) instead of by prefix. */
  exact?: boolean
}

interface NavGroup {
  label: string
  items: NavItem[]
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Work',
    items: [
      { icon: Home, label: 'Dashboard', href: '/dashboard', exact: true },
      { icon: Workflow, label: 'Flows', href: '/dashboard/flows' }
    ]
  },
  {
    label: 'Library',
    items: [{ icon: Puzzle, label: 'Enrichers', href: ENRICHERS_ROUTE }]
  },
  {
    label: 'Admin',
    items: [{ icon: Settings, label: 'Settings', href: SETTINGS_ROUTES.root }]
  }
]

export const Sidebar = memo(() => {
  const togglePanel = useLayoutStore((s) => s.togglePanel)
  const isSidebarCollapsed = useLayoutStore((s) => s.isSidebarCollapsed)
  const toggleSidebar = useLayoutStore((s) => s.toggleSidebar)
  const user = useAuthStore((s) => s.user)
  const displayName = getDisplayName(user)

  const collapsed = isSidebarCollapsed

  return (
    <div
      className={cn(
        'border-r h-full flex flex-col shrink-0 bg-card transition-[width] duration-200',
        collapsed ? 'w-14' : 'w-52'
      )}
    >
      <nav className="flex flex-col gap-4 overflow-y-auto p-2" aria-label="Main">
        {NAV_GROUPS.map((group) => (
          <div key={group.label} className="flex flex-col gap-1">
            {!collapsed && (
              <span className="px-2 pt-1 text-[0.65rem] font-semibold uppercase tracking-wider text-muted-foreground/70">
                {group.label}
              </span>
            )}
            {group.items.map((item) => {
              const IconComponent = item.icon
              const linkClasses = cn(
                'flex items-center rounded-sm text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground',
                collapsed ? 'h-12 w-full justify-center' : 'h-9 gap-3 px-2'
              )
              const activeClasses = cn(linkClasses, 'bg-accent text-foreground font-medium')
              const link = (
                <Link
                  to={item.href}
                  activeOptions={{ exact: item.exact ?? false }}
                  className={linkClasses}
                  activeProps={{ className: activeClasses }}
                >
                  <IconComponent strokeWidth={1.5} className="h-4 w-4 shrink-0" />
                  {!collapsed && <span className="truncate">{item.label}</span>}
                </Link>
              )
              return collapsed ? (
                <TooltipProvider key={item.href}>
                  <Tooltip>
                    <TooltipTrigger asChild>{link}</TooltipTrigger>
                    <TooltipContent side="right">{item.label}</TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              ) : (
                <div key={item.href}>{link}</div>
              )
            })}
          </div>
        ))}
      </nav>
      <div className="grow"></div>
      <div
        className={cn(
          'flex flex-col gap-2 border-t p-3',
          collapsed ? 'items-center' : 'items-stretch'
        )}
      >
        <div className={cn('flex items-center', collapsed ? 'justify-center' : 'gap-2')}>
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" onClick={togglePanel}>
                  <PanelLeft className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">
                Toggle panel
                <span className="text-[.7rem] ml-1 opacity-60">({isMac ? '⌘' : 'ctrl'}B)</span>
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" onClick={toggleSidebar}>
                  {collapsed ? (
                    <PanelLeftOpen className="h-4 w-4" />
                  ) : (
                    <PanelLeftClose className="h-4 w-4" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">
                {collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
        <div className={cn('flex items-center', collapsed ? 'justify-center' : 'gap-2 px-1')}>
          <NavUser />
          {!collapsed && (
            <div className="grid min-w-0 flex-1 text-left text-sm leading-tight">
              <span className="truncate font-medium">{displayName}</span>
              {user?.email && (
                <span className="truncate text-xs text-muted-foreground">{user.email}</span>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )
})
