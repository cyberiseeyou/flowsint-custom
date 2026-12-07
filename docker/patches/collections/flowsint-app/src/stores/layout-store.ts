import { create } from 'zustand'
import { persist } from 'zustand/middleware'

/**
 * Legacy layout flags shared between the top bar, the dock
 * workspace, and non-graph routes.
 *
 * Track I5 removed the left menu bar: `isSidebarCollapsed` /
 * `toggleSidebar` are gone, and persisted `layout-storage` is
 * migrated (version 1) to drop sidebar-era keys. `togglePanel`
 * now toggles the hideable context panel on non-graph routes
 * and the Entities dock panel on graph routes (dock-workspace
 * syncs the flag); its top-bar button lives in top-navbar.tsx.
 */
interface LayoutStore {
  isOpenConsole: boolean
  isOpenPanel: boolean
  isOpenDetails: boolean
  isOpenChat: boolean
  isOpenAnalysis: boolean
  chatWidth: number
  chatHeight: number
  openConsole: () => void
  toggleConsole: () => void
  togglePanel: () => void
  toggleChat: () => void
  toggleDetails: () => void
  toggleAnalysis: () => void
  closePanel: () => void
  openPanel: () => void
  closeChat: () => void
  openChat: () => void
  openDetails: () => void
  closeDetails: () => void
  setChatDimensions: (width: number, height: number) => void
  activeTab: string
  activeEnricherTab: string
  setActiveTab: (tab: 'entities' | 'items' | string) => void
  setActiveEnricherTab: (tab: 'flows' | 'items' | string) => void
}

export const useLayoutStore = create<LayoutStore>()(
  persist(
    (set) => ({
      isOpenConsole: false,
      isOpenPanel: true,
      isOpenDetails: false,
      isOpenChat: false,
      isOpenAnalysis: false,
      chatWidth: 500,
      chatHeight: 600,
      activeTab: 'entities',
      activeEnricherTab: 'flows',
      openConsole: () => set(() => ({ isOpenConsole: true })),
      toggleConsole: () => set((state) => ({ isOpenConsole: !state.isOpenConsole })),
      togglePanel: () => set((state) => ({ isOpenPanel: !state.isOpenPanel })),
      toggleDetails: () => set((state) => ({ isOpenDetails: !state.isOpenDetails })),
      toggleChat: () => set((state) => ({ isOpenChat: !state.isOpenChat })),
      toggleAnalysis: () => set((state) => ({ isOpenAnalysis: !state.isOpenAnalysis })),
      closePanel: () => set({ isOpenPanel: false }),
      openPanel: () => set({ isOpenPanel: true }),
      closeChat: () => set({ isOpenChat: false }),
      openChat: () => set({ isOpenChat: true }),
      closeDetails: () => set({ isOpenAnalysis: false }),
      openDetails: () => set({ isOpenAnalysis: true }),
      setChatDimensions: (width: number, height: number) =>
        set({ chatWidth: width, chatHeight: height }),
      setActiveTab: (tab: string) => set({ activeTab: tab }),
      setActiveEnricherTab: (tab: string) => set({ activeEnricherTab: tab })
    }),
    {
      name: 'layout-storage',
      version: 1,
      migrate: (persisted) => {
        const state =
          persisted && typeof persisted === 'object'
            ? { ...(persisted as Record<string, unknown>) }
            : {}
        // Sidebar-era keys: the menu bar no longer exists.
        delete state.isSidebarCollapsed
        delete state.toggleSidebar
        return state as unknown as LayoutStore
      },
      partialize: (state) => ({
        isOpenPanel: state.isOpenPanel,
        isOpenAnalysis: state.isOpenAnalysis,
        isOpenDetails: state.isOpenDetails,
        chatWidth: state.chatWidth,
        chatHeight: state.chatHeight,
        activeTab: state.activeTab,
        activeEnricherTab: state.activeEnricherTab
      })
    }
  )
)
