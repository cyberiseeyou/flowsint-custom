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
import { ExternalLink, PictureInPicture2 } from 'lucide-react'
import { useTheme } from '@/components/theme-provider'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useLayoutStore } from '@/stores/layout-store'
import { useGraphStore } from '@/stores/graph-store'
import { useGraphControls } from '@/stores/graph-controls-store'
import { useKeyboardShortcut } from '@/hooks/use-keyboard-shortcut'
import { buildPreset } from './presets'
import {
  applyPreset,
  closePanel,
  getDockApi,
  isPanelOpen,
  openPanel,
  persistLayout,
  registerDockApi
} from './workspace-actions'
import type { PanelId } from './panel-defs'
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

const HeaderActions = (props: IDockviewHeaderActionsProps) => {
  const { group, containerApi } = props
  return (
    <div className="flex items-center gap-0.5 px-1">
      <button
        type="button"
        title="Float panel group"
        className="p-1 rounded hover:bg-muted text-muted-foreground hover:text-foreground"
        onClick={() =>
          containerApi.addFloatingGroup(group, {
            x: Math.max(40, window.innerWidth / 2 - 320),
            y: 80,
            width: 640,
            height: 480
          })
        }
      >
        <PictureInPicture2 className="h-3.5 w-3.5" />
      </button>
      <button
        type="button"
        title="Pop out to new window"
        className="p-1 rounded hover:bg-muted text-muted-foreground hover:text-foreground"
        onClick={() => void containerApi.addPopoutGroup(group)}
      >
        <ExternalLink className="h-3.5 w-3.5" />
      </button>
    </div>
  )
}

const Watermark = () => (
  <div className="h-full w-full flex items-center justify-center">
    <p className="text-sm text-muted-foreground">
      Workspace is empty — use the Workspace menu or Ctrl+J to open panels.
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

    const { layouts, defaultLayout } = useWorkspaceStore.getState()
    const saved = layouts[sketchId] ?? defaultLayout
    let restored = false
    if (saved) {
      try {
        api.fromJSON(saved)
        restored = api.panels.length > 0
      } catch {
        restored = false
      }
    }
    if (!restored) {
      buildPreset(api, 'Investigate')
      useWorkspaceStore.getState().setActivePreset(sketchId, 'Investigate')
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

  useKeyboardShortcut({ key: '1', alt: true, callback: () => applyPreset('Investigate') })
  useKeyboardShortcut({ key: '2', alt: true, callback: () => applyPreset('Review') })
  useKeyboardShortcut({ key: '3', alt: true, callback: () => applyPreset('Timeline') })
  useKeyboardShortcut({ key: '4', alt: true, callback: () => applyPreset('Dossier') })
  useKeyboardShortcut({ key: '5', alt: true, callback: () => applyPreset('Automate') })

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
