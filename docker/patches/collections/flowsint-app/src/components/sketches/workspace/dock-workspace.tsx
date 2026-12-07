import { useEffect, useMemo, useRef } from 'react'
import {
  DockviewReact,
  themeDark,
  themeLight,
  type DockviewReadyEvent,
  type IDockviewHeaderActionsProps,
  type IDockviewPanelProps
} from 'dockview-react'
import 'dockview-react/dist/styles/dockview.css'
import './dockview-theme.css'
import { ExternalLink, PictureInPicture2, Undo2, X } from 'lucide-react'
import { useTheme } from '@/components/theme-provider'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useLayoutStore } from '@/stores/layout-store'
import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { isMac } from '@/lib/utils'
import { SHORTCUTS, shortcutLabel } from '@/lib/keyboard-shortcuts'
import { buildPreset } from './presets'
import {
  applyPreset,
  closePanel,
  dockPanelBack,
  floatPanel,
  getDockApi,
  getPanelLocation,
  isPanelOpen,
  openPanel,
  persistLayout,
  popOutPanel,
  registerDockApi,
  togglePanel,
  toggleRegion
} from './workspace-actions'
import { sanitizeDockLayout } from './panel-state'
import { reconcileHiddenRegions } from './group-state'
import { PANEL_DEFS, type PanelId } from './panel-defs'
import {
  ActivityPanelView,
  AddPanelView,
  AnalysesPanelView,
  ChatPanelView,
  CollectionsPanelView,
  ConsolePanelView,
  DetailsPanelView,
  EnrichersPanelView,
  EntitiesPanelView,
  FlowsPanelView,
  GraphPanelView,
  MapPanelView,
  NotesPanelView,
  RelationshipsPanelView,
  ReviewPanelView,
  TablePanelView,
  TimelinePanelView
} from './panels'
import { BriefingMode } from '@/components/sketches/timeline/briefing-mode'

/** Left-stack tabs mirrored into layout-store `activeTab`. */
const TAB_PANELS: Record<string, PanelId> = {
  entities: 'entities',
  collections: 'collections',
  review: 'review',
  activity: 'activity',
  enrichers: 'enrichers',
  items: 'add'
}
const PANEL_TO_TAB: Partial<Record<PanelId, string>> = {
  entities: 'entities',
  collections: 'collections',
  review: 'review',
  activity: 'activity',
  enrichers: 'enrichers',
  add: 'items'
}
const VIEW_PANELS: PanelId[] = ['graph', 'table', 'map', 'relationships']



/**
 * Panel-header window controls (Track I5). Acts on the group's
 * active panel: float it, pop it out to a separate window, dock
 * it back into place at its default position, or close (hide)
 * it. Hidden panels reopen from the top-bar Panels launcher,
 * Ctrl+K, or their toggle shortcut, restoring the last position.
 * The native tab close button remains as well; both paths record
 * the placement first (tab closes via the persist snapshot).
 */
const HeaderActions = (props: IDockviewHeaderActionsProps) => {
  const { group } = props
  const activePanel =
    (props as { activePanel?: { id: string } }).activePanel ?? group.activePanel
  const activeId = activePanel?.id as PanelId | undefined
  if (!activeId || !(activeId in PANEL_DEFS)) return null
  const title = PANEL_DEFS[activeId].title
  const location = getPanelLocation(activeId)
  const buttonClass =
    'p-1 rounded hover:bg-muted text-muted-foreground hover:text-foreground'
  return (
    <div className="flex items-center gap-0.5 px-1">
      {location === 'grid' ? (
        <>
          <button
            type="button"
            title={`Float ${title}`}
            aria-label={`Float ${title}`}
            className={buttonClass}
            onClick={() => floatPanel(activeId)}
          >
            <PictureInPicture2 className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title={`Pop out ${title} to new window`}
            aria-label={`Pop out ${title} to new window`}
            className={buttonClass}
            onClick={() => popOutPanel(activeId)}
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </button>
        </>
      ) : (
        <button
          type="button"
          title={`Dock ${title} back into place`}
          aria-label={`Dock ${title} back into place`}
          className={buttonClass}
          onClick={() => dockPanelBack(activeId)}
        >
          <Undo2 className="h-3.5 w-3.5" />
        </button>
      )}
      <button
        type="button"
        title={`Close ${title} (hide)`}
        aria-label={`Close ${title}`}
        className={buttonClass}
        onClick={() => closePanel(activeId)}
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  )
}

const Watermark = () => (
  <div className="h-full w-full flex items-center justify-center">
    <p className="text-sm text-muted-foreground">
      Workspace is empty — use the Panels menu in the top bar or{' '}
      {shortcutLabel('commandPalette', isMac)} to open panels.
    </p>
  </div>
)

interface DockWorkspaceProps {
  sketchId: string
  isLoading: boolean
}

/**
 * Dockable sketch workspace (dockview). Owns layout restore/persist
 * and keeps legacy stores (layout-store tabs/flags, graph-controls
 * view) in sync so palette actions, keyboard shortcuts, and toolbar
 * gating keep working unchanged.
 */
export const DockWorkspace = ({ sketchId, isLoading }: DockWorkspaceProps) => {
  const { theme } = useTheme()
  const setDockActive = useWorkspaceStore((s) => s.setDockActive)
  const activeTab = useLayoutStore((s) => s.activeTab)
  const isOpenChat = useLayoutStore((s) => s.isOpenChat)
  const isOpenConsole = useLayoutStore((s) => s.isOpenConsole)
  const isOpenAnalysis = useLayoutStore((s) => s.isOpenAnalysis)
  const isOpenPanel = useLayoutStore((s) => s.isOpenPanel)
  const currentNodeId = useGraphStore((s) => s.currentNodeId)
  const currentEdgeId = useGraphStore((s) => s.currentEdgeId)
  const lastSelectionKey = useRef<string>('')
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const apiRef = useRef<Parameters<typeof registerDockApi>[0]>(null)
  const readyRef = useRef(false)
  // Flag values the dock has already reconciled; watchers react only
  // to changes after the workspace is ready, never to stale
  // first-render values.
  const handledRef = useRef({ chat: false, console: false, analysis: false, panel: true })

  const resolvedTheme = useMemo(() => {
    if (theme === 'dark') return themeDark
    if (theme === 'light') return themeLight
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? themeDark : themeLight
  }, [theme])

  const components = useMemo(
    () => ({
      graph: (_props: IDockviewPanelProps) => <GraphPanelView isLoading={isLoading} />,
      table: () => <TablePanelView />,
      map: () => <MapPanelView />,
      relationships: () => <RelationshipsPanelView />,
      entities: () => <EntitiesPanelView />,
      collections: () => <CollectionsPanelView />,
      review: () => <ReviewPanelView />,
      activity: () => <ActivityPanelView />,
      enrichers: () => <EnrichersPanelView />,
      add: () => <AddPanelView />,
      details: () => <DetailsPanelView />,
      notes: () => <NotesPanelView />,
      chat: () => <ChatPanelView />,
      console: () => <ConsolePanelView />,
      analyses: () => <AnalysesPanelView />,
      flows: () => <FlowsPanelView />,
      timeline: () => <TimelinePanelView />
    }),
    [isLoading]
  )

  const onReady = (event: DockviewReadyEvent) => {
    const api = event.api
    apiRef.current = api
    registerDockApi(api, sketchId)
    setDockActive(true)

    const scheduleSave = () => {
      if (saveTimer.current) clearTimeout(saveTimer.current)
      saveTimer.current = setTimeout(() => persistLayout(), 400)
    }

    // Listeners attach before restore/build so panel adds during
    // layout construction sync the legacy store flags (chat/console
    // open state) instead of the flag watchers closing fresh panels.
    api.onDidLayoutChange(scheduleSave)

    api.onDidActivePanelChange((e) => {
      const id = e.panel?.id as PanelId | undefined
      if (!id) return
      const layout = useLayoutStore.getState()
      const tab = PANEL_TO_TAB[id]
      if (tab && layout.activeTab !== tab) layout.setActiveTab(tab)
      if (VIEW_PANELS.includes(id)) {
        useGraphControls.getState().setView(id as 'graph' | 'table' | 'map' | 'relationships')
      }
    })

    api.onDidRemovePanel((panel) => {
      const layout = useLayoutStore.getState()
      if (panel.id === 'chat' && layout.isOpenChat) layout.closeChat()
      if (panel.id === 'console' && layout.isOpenConsole) layout.toggleConsole()
      if (panel.id === 'entities' && layout.isOpenPanel) layout.closePanel()
      if (panel.id === 'notes' && layout.isOpenAnalysis) layout.toggleAnalysis()
      const synced = useLayoutStore.getState()
      handledRef.current = {
        chat: synced.isOpenChat,
        console: synced.isOpenConsole,
        analysis: synced.isOpenAnalysis,
        panel: synced.isOpenPanel
      }
      const view = useGraphControls.getState().view
      if (panel.id === view && panel.id !== 'graph') {
        useGraphControls.getState().setView('graph')
        openPanel('graph')
      }
      scheduleSave()
    })

    api.onDidAddPanel((panel) => {
      const layout = useLayoutStore.getState()
      if (panel.id === 'chat' && !layout.isOpenChat) layout.openChat()
      if (panel.id === 'console' && !layout.isOpenConsole) layout.toggleConsole()
      if (panel.id === 'entities' && !layout.isOpenPanel) layout.openPanel()
      if (panel.id === 'notes' && !layout.isOpenAnalysis) layout.toggleAnalysis()
      const synced = useLayoutStore.getState()
      handledRef.current = {
        chat: synced.isOpenChat,
        console: synced.isOpenConsole,
        analysis: synced.isOpenAnalysis,
        panel: synced.isOpenPanel
      }
      scheduleSave()
    })

    const { layouts, defaultLayout, hiddenRegions } = useWorkspaceStore.getState()
    // Sanitize before restore: layouts saved before the left menu
    // bar was removed may reference unknown/`sidebar` panels.
    // Unusable layouts fall back to the Investigate preset.
    const saved = sanitizeDockLayout(layouts[sketchId] ?? defaultLayout)
    let restored = false
    if (saved) {
      // Hidden dock groups persist as snapshots beside the visible
      // layout; reconcile them against the layout being restored
      // so a group hidden at last save stays hidden (and panels
      // are never duplicated or lost across versions).
      const reconciled = reconcileHiddenRegions(
        saved,
        hiddenRegions[sketchId] ?? {}
      )
      try {
        api.fromJSON(reconciled.layout)
        restored = api.panels.length > 0
      } catch {
        restored = false
      }
      if (restored) {
        useWorkspaceStore
          .getState()
          .setHiddenRegions(sketchId, reconciled.hidden)
      }
    }
    if (!restored) {
      buildPreset(api, 'Investigate')
      useWorkspaceStore.getState().setActivePreset(sketchId, 'Investigate')
      useWorkspaceStore.getState().clearHiddenRegions(sketchId)
    }
    if (!api.getPanel('graph')) {
      openPanel('graph')
    }

    // Belt-and-braces flag sync from the restored layout.
    const layout = useLayoutStore.getState()
    if (api.getPanel('chat') && !layout.isOpenChat) layout.openChat()
    if (api.getPanel('console') && !layout.isOpenConsole) layout.toggleConsole()
    if (api.getPanel('entities') && !layout.isOpenPanel) layout.openPanel()
    if (api.getPanel('notes') && !layout.isOpenAnalysis) layout.toggleAnalysis()
    const synced = useLayoutStore.getState()
    handledRef.current = {
      chat: synced.isOpenChat,
      console: synced.isOpenConsole,
      analysis: synced.isOpenAnalysis,
      panel: synced.isOpenPanel
    }
    readyRef.current = true
    persistLayout()
  }

  useEffect(() => {
    // StrictMode remounts may not re-fire onReady; re-assert state.
    if (!getDockApi() && apiRef.current) {
      registerDockApi(apiRef.current, sketchId)
    }
    if (getDockApi()) setDockActive(true)
    return () => {
      if (apiRef.current && getDockApi() === apiRef.current) {
        persistLayout()
        registerDockApi(null, null)
        setDockActive(false)
      }
    }
  }, [setDockActive, sketchId])

  // Legacy store → dock sync (palette actions and shortcuts drive the
  // layout-store flags; the dock follows).
  useEffect(() => {
    const panelId = TAB_PANELS[activeTab]
    if (!panelId || !getDockApi()) return
    const panel = getDockApi()?.getPanel(panelId)
    if (panel && !panel.api.isActive) panel.api.setActive()
  }, [activeTab])

  useEffect(() => {
    if (!readyRef.current || !getDockApi()) return
    const current = useLayoutStore.getState().isOpenChat
    if (current === handledRef.current.chat) return
    handledRef.current.chat = current
    if (current && !isPanelOpen('chat')) openPanel('chat')
    if (!current && isPanelOpen('chat')) closePanel('chat')
  }, [isOpenChat])

  useEffect(() => {
    if (!readyRef.current || !getDockApi()) return
    const current = useLayoutStore.getState().isOpenConsole
    if (current === handledRef.current.console) return
    handledRef.current.console = current
    if (current && !isPanelOpen('console')) openPanel('console')
    if (!current && isPanelOpen('console')) closePanel('console')
  }, [isOpenConsole])

  useEffect(() => {
    if (!readyRef.current || !getDockApi()) return
    const current = useLayoutStore.getState().isOpenAnalysis
    if (current === handledRef.current.analysis) return
    handledRef.current.analysis = current
    if (current && !isPanelOpen('notes')) openPanel('notes')
    if (!current && isPanelOpen('notes')) closePanel('notes')
  }, [isOpenAnalysis])

  useEffect(() => {
    if (!readyRef.current || !getDockApi()) return
    const current = useLayoutStore.getState().isOpenPanel
    if (current === handledRef.current.panel) return
    handledRef.current.panel = current
    if (current && !isPanelOpen('entities')) openPanel('entities')
    if (!current && isPanelOpen('entities')) closePanel('entities')
  }, [isOpenPanel])

  // Selecting a node/edge surfaces the inspector, matching the old
  // auto-open details slot. Re-selecting the same item after manually
  // closing the panel does not reopen it.
  useEffect(() => {
    const key = `${currentNodeId ?? ''}|${currentEdgeId ?? ''}`
    if (key === '|' || key === lastSelectionKey.current) return
    lastSelectionKey.current = key
    if (getDockApi() && !isPanelOpen('details')) openPanel('details')
  }, [currentNodeId, currentEdgeId])

  // Workspace presets on Alt+Shift+1…5 (registry specs match by
  // `code`; plain Alt+1…5 switches tabs on ChromeOS/Firefox).
  useKeyboardShortcut({
    ...SHORTCUTS.presetInvestigate.spec,
    callback: () => applyPreset('Investigate')
  })
  useKeyboardShortcut({ ...SHORTCUTS.presetReview.spec, callback: () => applyPreset('Review') })
  useKeyboardShortcut({
    ...SHORTCUTS.presetTimeline.spec,
    callback: () => applyPreset('Timeline')
  })
  useKeyboardShortcut({ ...SHORTCUTS.presetDossier.spec, callback: () => applyPreset('Dossier') })
  useKeyboardShortcut({
    ...SHORTCUTS.presetAutomate.spec,
    callback: () => applyPreset('Automate')
  })

  // Panel show/hide toggles (Track I5; documented in Settings →
  // Keyboard Shortcuts). Every panel is also toggleable from the
  // top-bar Panels launcher and Ctrl+K.
  useKeyboardShortcut({
    ...SHORTCUTS.panelEntities.spec,
    callback: () => togglePanel('entities')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelReview.spec,
    callback: () => togglePanel('review')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelActivity.spec,
    callback: () => togglePanel('activity')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelDetails.spec,
    callback: () => togglePanel('details')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelTimeline.spec,
    callback: () => togglePanel('timeline')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelNotes.spec,
    callback: () => togglePanel('notes')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.panelChat.spec,
    callback: () => togglePanel('chat')
  })

  // Dock-group toggles: hide/show the whole left, right, or bottom
  // group as a unit (top-bar group toggles do the same). The
  // Ctrl/Cmd+Shift+Arrow combos are also word/line selection in
  // text fields, so they never fire while typing.
  useKeyboardShortcut({
    ...SHORTCUTS.groupLeft.spec,
    ignoreWhenTyping: true,
    callback: () => toggleRegion('left')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.groupRight.spec,
    ignoreWhenTyping: true,
    callback: () => toggleRegion('right')
  })
  useKeyboardShortcut({
    ...SHORTCUTS.groupBottom.spec,
    ignoreWhenTyping: true,
    callback: () => toggleRegion('bottom')
  })

  return (
    <div className="relative h-full w-full">
      <DockviewReact
        className="dockview-theme-flowsint h-full w-full"
        theme={resolvedTheme}
        components={components}
        onReady={onReady}
        defaultRenderer="always"
        watermarkComponent={Watermark}
        rightHeaderActionsComponent={HeaderActions}
      />
      <BriefingMode />
    </div>
  )
}
