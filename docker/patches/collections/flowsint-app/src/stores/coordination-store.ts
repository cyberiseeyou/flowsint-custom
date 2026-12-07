import { create } from 'zustand'

/**
 * Cross-panel coordination state (Wave 3 F3): timeline, dossier,
 * graph, and provenance inspector talk through this store instead
 * of prop drilling. Session-only — nothing here persists.
 */

export type InspectorTab = 'details' | 'evidence' | 'history'

/** A cited fact queued for insertion into the current analysis. */
export interface DossierCitation {
  nodeId: string
  nodeUuid: string | null
  nodeLabel: string
  nodeType: string
  nodeIcon?: string | null
  nodeImage?: string | null
  /** Property name, or null for an entity-level citation. */
  property: string | null
  /** Display value for the property (truncated by the inserter). */
  value: string | null
  source: string | null
  sourceReportedAt: string | null
  collectedAt: string | null
}

interface CoordinationStore {
  inspectorTab: InspectorTab
  setInspectorTab: (tab: InspectorTab) => void

  /** Pending dossier insertion; nonce makes repeats observable. */
  dossierInsert: { nonce: number; citation: DossierCitation } | null
  requestDossierInsert: (citation: DossierCitation) => void
  clearDossierInsert: () => void

  briefingOpen: boolean
  briefingIndex: number
  openBriefing: (index?: number) => void
  closeBriefing: () => void
  setBriefingIndex: (index: number) => void

  /** Last timeline event focused from the timeline panel. */
  focusedEventId: string | null
  setFocusedEventId: (id: string | null) => void
}

export const useCoordinationStore = create<CoordinationStore>()((set) => ({
  inspectorTab: 'details',
  setInspectorTab: (tab) => set({ inspectorTab: tab }),

  dossierInsert: null,
  requestDossierInsert: (citation) =>
    set((s) => ({
      dossierInsert: { nonce: (s.dossierInsert?.nonce ?? 0) + 1, citation }
    })),
  clearDossierInsert: () => set({ dossierInsert: null }),

  briefingOpen: false,
  briefingIndex: 0,
  openBriefing: (index = 0) => set({ briefingOpen: true, briefingIndex: index }),
  closeBriefing: () => set({ briefingOpen: false }),
  setBriefingIndex: (index) => set({ briefingIndex: index }),

  focusedEventId: null,
  setFocusedEventId: (id) => set({ focusedEventId: id })
}))
