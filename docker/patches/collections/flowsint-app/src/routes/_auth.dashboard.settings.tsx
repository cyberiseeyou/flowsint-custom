import { createFileRoute, Link, Outlet } from '@tanstack/react-router'
import { Keyboard, Lock, Monitor, Puzzle, Shapes, User, type LucideIcon } from 'lucide-react'
import { cn } from '@/utils/cn'
import { SETTINGS_ROUTES } from '@/lib/settings-routes'

export const Route = createFileRoute('/_auth/dashboard/settings')({
  component: SettingsLayout
})

interface SettingsNavItem {
  icon: LucideIcon
  label: string
  description: string
  href: string
}

const SETTINGS_NAV: SettingsNavItem[] = [
  {
    icon: Lock,
    label: 'Vault',
    description: 'API keys for third-party services',
    href: SETTINGS_ROUTES.vault
  },
  {
    icon: User,
    label: 'Profile',
    description: 'Name, avatar and account details',
    href: SETTINGS_ROUTES.profile
  },
  {
    icon: Monitor,
    label: 'Display',
    description: 'Theme and graph appearance',
    href: SETTINGS_ROUTES.display
  },
  {
    icon: Shapes,
    label: 'Custom Types',
    description: 'Your own node types',
    href: SETTINGS_ROUTES.customTypes
  },
  {
    icon: Puzzle,
    label: 'Enricher Templates',
    description: 'YAML-defined HTTP enrichers (beta)',
    href: SETTINGS_ROUTES.templates
  },
  {
    icon: Keyboard,
    label: 'Keyboard Shortcuts',
    description: 'Every shortcut in one place',
    href: SETTINGS_ROUTES.shortcuts
  }
]

function SettingsLayout() {
  return (
    <div className="flex h-full w-full min-h-0 bg-background">
      <aside className="hidden w-64 shrink-0 flex-col border-r bg-card md:flex">
        <div className="border-b px-5 py-4">
          <h1 className="text-lg font-semibold text-foreground">Settings</h1>
          <p className="text-xs text-muted-foreground">
            Configuration, keys and preferences.
          </p>
        </div>
        <nav className="flex flex-col gap-1 overflow-y-auto p-3" aria-label="Settings">
          {SETTINGS_NAV.map((item) => {
            const Icon = item.icon
            return (
              <Link
                key={item.href}
                to={item.href}
                activeOptions={{ exact: false }}
                className="flex items-start gap-3 rounded-md px-3 py-2 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                activeProps={{
                  className:
                    'flex items-start gap-3 rounded-md px-3 py-2 text-sm bg-accent text-foreground font-medium'
                }}
              >
                <Icon className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.5} />
                <span className="flex flex-col">
                  <span>{item.label}</span>
                  <span className="text-xs font-normal text-muted-foreground">
                    {item.description}
                  </span>
                </span>
              </Link>
            )
          })}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <nav
          className="flex gap-1 overflow-x-auto border-b bg-card p-2 md:hidden"
          aria-label="Settings"
        >
          {SETTINGS_NAV.map((item) => {
            const Icon = item.icon
            return (
              <Link
                key={item.href}
                to={item.href}
                activeOptions={{ exact: false }}
                className={cn(
                  'flex shrink-0 items-center gap-2 rounded-md px-3 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground'
                )}
                activeProps={{
                  className:
                    'flex shrink-0 items-center gap-2 rounded-md px-3 py-1.5 text-sm bg-accent text-foreground font-medium'
                }}
              >
                <Icon className="h-4 w-4" strokeWidth={1.5} />
                {item.label}
              </Link>
            )
          })}
        </nav>
        <div className="min-h-0 flex-1">
          <Outlet />
        </div>
      </div>
    </div>
  )
}
