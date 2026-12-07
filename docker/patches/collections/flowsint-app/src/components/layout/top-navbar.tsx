import { Command } from '../command'
import { GlobalSearch, openGlobalSearch } from '../global-search'
import { Link, useNavigate, useParams } from '@tanstack/react-router'
import InvestigationSelector from './investigation-selector'
import SketchSelector from './sketch-selector'
import { memo, useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Switch } from '../ui/switch'
import { Label } from '../ui/label'
import { useLayoutStore } from '@/stores/layout-store'
import { Button } from '@/components/ui/button'
import { AvatarGroup } from '@/components/ui/avatar'
import { investigationService } from '@/api/investigation-service'
import { queryKeys } from '@/api/query-keys'
import type { Collaborator } from '@/types'
import { ImportSheet } from '../sketches/import-sheet'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuTrigger
} from '@/components/ui/dropdown-menu'
import {
  Home,
  Keyboard,
  Lock,
  Monitor,
  PanelLeft,
  Puzzle,
  Search,
  Settings,
  Settings2,
  Shapes,
  Upload,
  User,
  Workflow,
  type LucideIcon
} from 'lucide-react'
import { isMac } from '@/lib/utils'
import { useGraphSettingsStore } from '@/stores/graph-settings-store'
import { useMutation } from '@tanstack/react-query'
import { Separator } from '../ui/separator'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { useConfirm } from '../use-confirm-dialog'
import { sketchService } from '@/api/sketch-service'
import { toast } from 'sonner'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { SHORTCUTS, shortcutLabel } from '@/lib/keyboard-shortcuts'
import { usePermissions } from '@/hooks/use-can'
import { NavUser } from '../nav-user'
import { ENRICHERS_ROUTE, SETTINGS_ROUTES } from '@/lib/settings-routes'
import { PanelLauncher } from '../sketches/workspace/panel-launcher'
import { PresetMenu } from '../sketches/workspace/workspace-menu'
import { GroupToggles } from '../sketches/workspace/group-toggles'

/**
 * Top bar — the app's only global navigation (Track I5 removed
 * the left menu bar). Everything the old sidebar reached lives
 * here or in Ctrl+K:
 *
 * - Dashboard / Flows / Enrichers registry links (Work + Library)
 * - Investigation + sketch switchers
 * - Command palette (Ctrl+K) and entity search (Ctrl+Shift+K)
 * - Context-panel toggle (Ctrl+B; Entities panel on graph pages)
 * - Dock-group toggles (left/right/bottom groups; graph pages)
 * - Workspace preset menu + Panels launcher (graph pages)
 * - Settings menu (every Settings section) + sketch settings
 * - User menu (profile, vault, theme, log out)
 */

interface TopNavLink {
  icon: LucideIcon
  label: string
  href: string
  exact?: boolean
}

const TOP_NAV_LINKS: TopNavLink[] = [
  { icon: Home, label: 'Dashboard', href: '/dashboard', exact: true },
  { icon: Workflow, label: 'Flows', href: '/dashboard/flows' },
  { icon: Puzzle, label: 'Enrichers', href: ENRICHERS_ROUTE }
]

interface SettingsLink {
  icon: LucideIcon
  label: string
  href: string
}

const SETTINGS_LINKS: SettingsLink[] = [
  { icon: Lock, label: 'Vault', href: SETTINGS_ROUTES.vault },
  { icon: User, label: 'Profile', href: SETTINGS_ROUTES.profile },
  { icon: Monitor, label: 'Display', href: SETTINGS_ROUTES.display },
  { icon: Shapes, label: 'Custom Types', href: SETTINGS_ROUTES.customTypes },
  { icon: Puzzle, label: 'Enricher Templates', href: SETTINGS_ROUTES.templates },
  { icon: Keyboard, label: 'Keyboard Shortcuts', href: SETTINGS_ROUTES.shortcuts }
]

const SettingsMenu = memo(() => (
  <DropdownMenu>
    <Tooltip>
      <TooltipTrigger asChild>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="sm" className="h-8 gap-1.5 px-2" aria-label="Settings">
            <Settings className="h-4 w-4" />
            <span className="hidden xl:inline">Settings</span>
          </Button>
        </DropdownMenuTrigger>
      </TooltipTrigger>
      <TooltipContent>Settings</TooltipContent>
    </Tooltip>
    <DropdownMenuContent align="end" className="min-w-[220px]">
      <DropdownMenuLabel>Settings</DropdownMenuLabel>
      {SETTINGS_LINKS.map((item) => {
        const Icon = item.icon
        return (
          <DropdownMenuItem key={item.href} asChild>
            <Link to={item.href}>
              <Icon className="h-4 w-4" />
              {item.label}
            </Link>
          </DropdownMenuItem>
        )
      })}
    </DropdownMenuContent>
  </DropdownMenu>
))

export const TopNavbar = memo(() => {
  const { investigationId, id, type } = useParams({ strict: false })
  const toggleAnalysis = useLayoutStore((s) => s.toggleAnalysis)
  const isOpenAnalysis = useLayoutStore((s) => s.isOpenAnalysis)
  const togglePanel = useLayoutStore((s) => s.togglePanel)
  const isOpenPanel = useLayoutStore((s) => s.isOpenPanel)
  const isGraphWorkspace = type === 'graph' && !!id

  const { data: collaborators = [] } = useQuery<Collaborator[]>({
    queryKey: queryKeys.investigations.collaborators(investigationId!),
    queryFn: () => investigationService.getCollaborators(investigationId!),
    enabled: !!investigationId
  })

  const handleToggleAnalysis = useCallback(() => toggleAnalysis(), [toggleAnalysis])

  return (
    <header
      className="flex items-center bg-card h-11 border-b shrink-0 px-3 gap-2"
      data-tour-id="navigation"
    >
      <div className="flex items-center gap-2 min-w-0">
        <Link to="/dashboard" className="flex items-center gap-2 shrink-0" aria-label="Flowsint dashboard">
          <img src="/icon.png" alt="Flowsint" className="h-8 w-8" />
          <span className="text-lg font-semibold hidden sm:inline">Flowsint</span>
        </Link>
        <nav className="flex items-center gap-0.5" aria-label="Main">
          {TOP_NAV_LINKS.map((item) => {
            const Icon = item.icon
            return (
              <Link
                key={item.href}
                to={item.href}
                activeOptions={{ exact: item.exact ?? false }}
                className="flex items-center gap-1.5 rounded-sm px-2 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                activeProps={{
                  className:
                    'flex items-center gap-1.5 rounded-sm px-2 py-1.5 text-sm bg-accent text-foreground font-medium'
                }}
              >
                <Icon strokeWidth={1.5} className="h-4 w-4 shrink-0" />
                <span className="hidden lg:inline">{item.label}</span>
              </Link>
            )
          })}
        </nav>
        <div className="hidden lg:flex items-center gap-2 min-w-0">
          {investigationId && <InvestigationSelector />}
          {id && (
            <>
              <span className="opacity-30 text-sm">/</span>
              <SketchSelector />
            </>
          )}
        </div>
      </div>
      <div className="grow flex items-center justify-center min-w-0 gap-2">
        <div className="min-w-0 flex-1 max-w-[16rem]">
          <Command />
        </div>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              onClick={openGlobalSearch}
              className="text-xs h-8 border flex rounded-full items-center gap-2 hover:border-muted-foreground text-muted-foreground shrink-0"
              aria-label="Search entities across investigations"
            >
              <Search className="h-4 w-4" />
              <span className="hidden md:inline">Search entities</span>
              <kbd className="pointer-events-none inline-flex h-5 select-none items-center gap-1 rounded bg-muted px-1.5 font-mono text-[10px] font-medium text-muted-foreground">
                {shortcutLabel('globalSearch', isMac)}
              </kbd>
            </Button>
          </TooltipTrigger>
          <TooltipContent>Search entities across investigations</TooltipContent>
        </Tooltip>
        <GlobalSearch />
      </div>
      <div className="flex items-center gap-1.5 shrink-0">
        {investigationId && collaborators.length > 0 && (
          <>
            <AvatarGroup users={collaborators.map((c) => c.user)} size="sm" max={5} />
            <Separator orientation="vertical" className="h-5" />
          </>
        )}
        {type === 'graph' && (
          <div className="hidden md:flex items-center space-x-2">
            <Switch checked={isOpenAnalysis} onCheckedChange={handleToggleAnalysis} id="notes" />
            <Label htmlFor="notes">
              Toggle notes
              <span className="text-[.7rem] -ml-1 opacity-60">
                ({shortcutLabel('notesPanel', isMac)})
              </span>
            </Label>
          </div>
        )}
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              onClick={togglePanel}
              aria-pressed={isOpenPanel}
              aria-label={isGraphWorkspace ? 'Toggle Entities panel' : 'Toggle context panel'}
              className="h-8 w-8"
            >
              <PanelLeft className="h-4 w-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            {isGraphWorkspace ? 'Toggle Entities panel' : 'Toggle context panel'}
            <span className="text-[.7rem] ml-1 opacity-60">
              ({shortcutLabel('contextPanel', isMac)})
            </span>
          </TooltipContent>
        </Tooltip>
        {isGraphWorkspace && id && (
          <>
            <GroupToggles sketchId={id} />
            <PresetMenu sketchId={id} />
            <PanelLauncher sketchId={id} />
          </>
        )}
        <SettingsMenu />
        {id && <InvestigationMenu investigationId={investigationId} sketchId={id} />}
        <NavUser />
      </div>
    </header>
  )
})

export function InvestigationMenu({
  investigationId,
  sketchId
}: {
  investigationId?: string
  sketchId: string
}) {
  const { canEdit } = usePermissions()
  const toggleSettingsModal = useGraphSettingsStore((s) => s.toggleSettingsModal)
  const toggleKeyboardShortcutsModal = useGraphSettingsStore((s) => s.toggleKeyboardShortcutsModal)
  const setImportModalOpen = useGraphSettingsStore((s) => s.setImportModalOpen)
  const navigate = useNavigate()
  const { confirm } = useConfirm()

  useKeyboardShortcut({
    ...SHORTCUTS.graphSettings.spec,
    callback: toggleSettingsModal
  })

  useKeyboardShortcut({
    ...SHORTCUTS.shortcutsHelp.spec,
    callback: toggleKeyboardShortcutsModal
  })

  // Delete sketch mutation
  const deleteSketchMutation = useMutation({
    mutationFn: sketchService.delete,
    onSuccess: () => {
      investigationId &&
        navigate({
          to: '/dashboard/investigations/$investigationId',
          params: {
            investigationId: investigationId as string
          }
        })
    },
    onError: (error) => {
      console.error('Error deleting sketch:', error)
    }
  })

  const handleDelete = async (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()

    const confirmed = await confirm({
      title: 'Delete Sketch',
      message: `Are you sure you want to delete this sketch ? This action cannot be undone.`
    })

    if (confirmed) {
      toast.promise(deleteSketchMutation.mutateAsync(sketchId), {
        loading: 'Deleting sketch...',
        success: () => `Sketch has been deleted`,
        error: 'Failed to delete sketch'
      })
    }
  }

  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger asChild>
          <DropdownMenuTrigger asChild>
            <Button size="icon" variant="ghost" className="h-8 w-8" aria-label="Sketch settings">
              <Settings2 className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent>Sketch settings</TooltipContent>
      </Tooltip>
      <DropdownMenuContent className="w-56" align="start">
        <DropdownMenuLabel>Sketch settings</DropdownMenuLabel>
        <DropdownMenuGroup>
          <DropdownMenuItem onClick={toggleSettingsModal}>
            Sketch & graph settings
            <DropdownMenuShortcut>{shortcutLabel('graphSettings', isMac)}</DropdownMenuShortcut>
          </DropdownMenuItem>
          <DropdownMenuItem onClick={toggleKeyboardShortcutsModal}>
            Keyboard shortcuts
            <DropdownMenuShortcut>{shortcutLabel('shortcutsHelp', isMac)}</DropdownMenuShortcut>
          </DropdownMenuItem>
          <DropdownMenuItem onClick={() => navigate({ to: SETTINGS_ROUTES.display })}>
            All settings
          </DropdownMenuItem>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem>
          <a
            className="h-full w-full"
            target="_blank"
            rel="noopener noreferrer"
            href="https://github.com/reconurge/flowsint"
          >
            GitHub
          </a>
        </DropdownMenuItem>
        <DropdownMenuItem>
          <a
            className="h-full w-full"
            target="_blank"
            rel="noopener noreferrer"
            href="https://github.com/reconurge/flowsint/issues"
          >
            Support
          </a>
        </DropdownMenuItem>
        <DropdownMenuItem disabled>API</DropdownMenuItem>
        {canEdit && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => setImportModalOpen(true)}>
              <Upload /> Import entities
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={handleDelete} variant="destructive">
              Delete sketch
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
      {canEdit && <ImportSheet sketchId={sketchId} />}
    </DropdownMenu>
  )
}
