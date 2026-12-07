import { create } from 'zustand'
import {
  collectionService,
  type ClassificationKind,
  type Collection,
  type CollectionMember,
  type CollectionMemberType,
  type CollectionSuggestion,
  type EvidenceLink,
  type EvidenceRecord,
  type EvidenceTargetType,
  type RelationshipClassification,
  type SuggestionStatus,
  type VerificationStatus
} from '@/api/collection-service'

export type {
  ClassificationKind,
  Collection,
  CollectionMember,
  CollectionMemberType,
  CollectionSuggestion,
  EvidenceLink,
  EvidenceRecord,
  EvidenceTargetType,
  RelationshipClassification,
  SuggestionStatus,
  VerificationStatus
}

export const CLASSIFICATION_KINDS: ClassificationKind[] = [
  'family',
  'personal',
  'professional',
  'financial',
  'digital',
  'organizational'
]

export const VERIFICATION_STATUSES: VerificationStatus[] = [
  'unverified',
  'reported',
  'corroborated',
  'verified',
  'disputed'
]

export const ADMIRALTY_SOURCES = ['A', 'B', 'C', 'D', 'E', 'F'] as const
export const ADMIRALTY_CREDIBILITY = [1, 2, 3, 4, 5, 6] as const

interface CollectionState {
  sketchId: string | null
  collections: Collection[]
  membersByCollection: Record<string, CollectionMember[]>
  selectedCollectionId: string | null
  collapsedIds: Record<string, boolean>
  filterCollectionId: string | null
  classifications: Record<string, RelationshipClassification>
  evidenceRecords: EvidenceRecord[]
  evidenceByTarget: Record<string, EvidenceRecord[]>
  suggestions: CollectionSuggestion[]
  loading: boolean
  saving: boolean
  error: string | null

  load: (sketchId: string) => Promise<void>
  reset: () => void
  selectCollection: (collectionId: string | null) => void
  toggleCollapse: (collectionId: string) => void
  setCollapsed: (collectionId: string, collapsed: boolean) => void
  setFilterCollection: (collectionId: string | null) => void

  createCollection: (input: {
    name: string
    description?: string | null
    color?: string | null
    parentCollectionId?: string | null
  }) => Promise<Collection>
  updateCollection: (
    collectionId: string,
    input: Partial<Pick<Collection, 'name' | 'description' | 'color' | 'icon'>>
  ) => Promise<Collection>
  deleteCollection: (collectionId: string) => Promise<void>
  moveCollection: (collectionId: string, parentCollectionId: string | null) => Promise<void>
  refreshMembers: (collectionId: string) => Promise<void>
  addMember: (
    collectionId: string,
    memberType: CollectionMemberType,
    memberId: string
  ) => Promise<void>
  removeMember: (
    collectionId: string,
    memberType: CollectionMemberType,
    memberId: string
  ) => Promise<void>

  loadClassification: (relationshipUuid: string) => Promise<RelationshipClassification | null>
  classifyEdge: (input: {
    relationshipUuid: string
    label?: string | null
    classification: ClassificationKind
    customType?: string | null
    verificationStatus?: VerificationStatus | null
    confidenceSource?: string | null
    confidenceCredibility?: number | null
    notes?: string | null
    validFrom?: string | null
    validUntil?: string | null
  }) => Promise<RelationshipClassification>

  loadEvidenceForTarget: (
    targetType: EvidenceTargetType,
    targetUuid: string
  ) => Promise<EvidenceRecord[]>
  createEvidence: (input: {
    title: string
    sourceType?: string | null
    sourceUrl?: string | null
    description?: string | null
  }) => Promise<EvidenceRecord>
  linkEvidence: (
    evidenceId: string,
    targetType: EvidenceTargetType,
    targetUuid: string,
    linkType?: string | null
  ) => Promise<EvidenceLink>
  unlinkEvidence: (
    evidenceId: string,
    targetType: EvidenceTargetType,
    targetUuid: string
  ) => Promise<void>

  generateSuggestions: () => Promise<void>
  refreshSuggestions: () => Promise<void>
  acceptSuggestion: (suggestionId: string) => Promise<Collection>
  rejectSuggestion: (suggestionId: string) => Promise<void>
}

const initialState = {
  sketchId: null as string | null,
  collections: [] as Collection[],
  membersByCollection: {} as Record<string, CollectionMember[]>,
  selectedCollectionId: null as string | null,
  collapsedIds: {} as Record<string, boolean>,
  filterCollectionId: null as string | null,
  classifications: {} as Record<string, RelationshipClassification>,
  evidenceRecords: [] as EvidenceRecord[],
  evidenceByTarget: {} as Record<string, EvidenceRecord[]>,
  suggestions: [] as CollectionSuggestion[],
  loading: false,
  saving: false,
  error: null as string | null
}

const targetKey = (targetType: EvidenceTargetType, targetUuid: string) =>
  `${targetType}:${targetUuid}`

const toErrorMessage = (error: unknown): string =>
  error instanceof Error ? error.message : 'Something went wrong.'

export const useCollectionStore = create<CollectionState>()((set, get) => ({
  ...initialState,

  load: async (sketchId) => {
    set({ sketchId, loading: true, error: null })
    try {
      const [collections, suggestions, classifications, evidenceRecords] = await Promise.all([
        collectionService.listCollections(sketchId),
        collectionService.listSuggestions(sketchId),
        collectionService.listClassifications(sketchId),
        collectionService.listEvidence(sketchId)
      ])
      const membersByCollection: Record<string, CollectionMember[]> = {}
      await Promise.all(
        collections.map(async (collection) => {
          membersByCollection[collection.id] = await collectionService.listMembers(
            sketchId,
            collection.id
          )
        })
      )
      const classificationMap: Record<string, RelationshipClassification> = {}
      classifications.forEach((c) => {
        classificationMap[c.relationship_uuid] = c
      })
      set({
        collections,
        membersByCollection,
        suggestions,
        classifications: classificationMap,
        evidenceRecords,
        selectedCollectionId: null,
        filterCollectionId: null,
        loading: false
      })
    } catch (error) {
      set({ loading: false, error: toErrorMessage(error) })
    }
  },

  reset: () => set({ ...initialState }),

  selectCollection: (collectionId) => set({ selectedCollectionId: collectionId }),

  toggleCollapse: (collectionId) =>
    set((state) => ({
      collapsedIds: { ...state.collapsedIds, [collectionId]: !state.collapsedIds[collectionId] }
    })),

  setCollapsed: (collectionId, collapsed) =>
    set((state) => ({ collapsedIds: { ...state.collapsedIds, [collectionId]: collapsed } })),

  setFilterCollection: (collectionId) => set({ filterCollectionId: collectionId }),

  createCollection: async (input) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const created = await collectionService.createCollection(sketchId, {
        name: input.name,
        description: input.description ?? null,
        color: input.color ?? null,
        parent_collection_id: input.parentCollectionId ?? null
      })
      set((state) => ({
        collections: [...state.collections, created],
        membersByCollection: { ...state.membersByCollection, [created.id]: [] },
        selectedCollectionId: created.id,
        saving: false
      }))
      return created
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  updateCollection: async (collectionId, input) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const updated = await collectionService.updateCollection(sketchId, collectionId, input)
      set((state) => ({
        collections: state.collections.map((c) => (c.id === collectionId ? updated : c)),
        saving: false
      }))
      return updated
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  deleteCollection: async (collectionId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      await collectionService.deleteCollection(sketchId, collectionId)
      set((state) => {
        // Children are promoted to top-level by the backend (SET NULL);
        // refresh the local parent pointers to match.
        const collections = state.collections
          .filter((c) => c.id !== collectionId)
          .map((c) =>
            c.parent_collection_id === collectionId ? { ...c, parent_collection_id: null } : c
          )
        const membersByCollection = { ...state.membersByCollection }
        delete membersByCollection[collectionId]
        const collapsedIds = { ...state.collapsedIds }
        delete collapsedIds[collectionId]
        return {
          collections,
          membersByCollection,
          collapsedIds,
          selectedCollectionId:
            state.selectedCollectionId === collectionId ? null : state.selectedCollectionId,
          filterCollectionId:
            state.filterCollectionId === collectionId ? null : state.filterCollectionId,
          saving: false
        }
      })
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  moveCollection: async (collectionId, parentCollectionId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const moved = await collectionService.moveCollection(
        sketchId,
        collectionId,
        parentCollectionId
      )
      set((state) => ({
        collections: state.collections.map((c) => (c.id === collectionId ? moved : c)),
        saving: false
      }))
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  refreshMembers: async (collectionId) => {
    const { sketchId } = get()
    if (!sketchId) return
    const members = await collectionService.listMembers(sketchId, collectionId)
    set((state) => ({
      membersByCollection: { ...state.membersByCollection, [collectionId]: members }
    }))
  },

  addMember: async (collectionId, memberType, memberId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const member = await collectionService.addMember(sketchId, collectionId, {
        member_type: memberType,
        member_id: memberId
      })
      set((state) => ({
        membersByCollection: {
          ...state.membersByCollection,
          [collectionId]: [...(state.membersByCollection[collectionId] ?? []), member]
        },
        saving: false
      }))
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  removeMember: async (collectionId, memberType, memberId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      await collectionService.removeMember(sketchId, collectionId, memberType, memberId)
      set((state) => ({
        membersByCollection: {
          ...state.membersByCollection,
          [collectionId]: (state.membersByCollection[collectionId] ?? []).filter(
            (m) => !(m.member_type === memberType && m.member_id === memberId)
          )
        },
        saving: false
      }))
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  loadClassification: async (relationshipUuid) => {
    const { sketchId, classifications } = get()
    if (!sketchId) return null
    if (classifications[relationshipUuid]) return classifications[relationshipUuid]
    try {
      const found = await collectionService.getClassification(sketchId, relationshipUuid)
      set((state) => ({
        classifications: { ...state.classifications, [relationshipUuid]: found }
      }))
      return found
    } catch (error) {
      // 404 means "not classified yet" — not an error state.
      if (error instanceof Error && /404/.test(error.message)) return null
      throw error
    }
  },

  classifyEdge: async (input) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const saved = await collectionService.classify(sketchId, {
        relationship_uuid: input.relationshipUuid,
        label: input.label ?? null,
        classification: input.classification,
        custom_type: input.customType ?? null,
        verification_status: input.verificationStatus ?? null,
        confidence_source: input.confidenceSource ?? null,
        confidence_credibility: input.confidenceCredibility ?? null,
        notes: input.notes ?? null,
        valid_from: input.validFrom ?? null,
        valid_until: input.validUntil ?? null
      })
      // Re-read the row: the upsert response is the pre-refresh row, and
      // the panel must display exactly what persisted (the backend
      // normalizes values, e.g. upper-cases the Admiralty source).
      // NOTE: the backend treats an explicit null as "leave unchanged",
      // so clearing a field does not persist — the re-read surfaces the
      // true stored values instead of letting the form show a clear that
      // never happened. True field-clearing needs a backend change.
      const fresh = await collectionService.getClassification(sketchId, saved.relationship_uuid)
      set((state) => ({
        classifications: { ...state.classifications, [fresh.relationship_uuid]: fresh },
        saving: false
      }))
      return fresh
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  loadEvidenceForTarget: async (targetType, targetUuid) => {
    const { sketchId } = get()
    if (!sketchId) return []
    const key = targetKey(targetType, targetUuid)
    const records = await collectionService.listEvidenceByTarget(sketchId, targetType, targetUuid)
    set((state) => ({ evidenceByTarget: { ...state.evidenceByTarget, [key]: records } }))
    return records
  },

  createEvidence: async (input) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const created = await collectionService.createEvidence(sketchId, {
        title: input.title,
        source_type: input.sourceType ?? null,
        source_url: input.sourceUrl ?? null,
        description: input.description ?? null
      })
      set((state) => ({
        evidenceRecords: [...state.evidenceRecords, created],
        saving: false
      }))
      return created
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  linkEvidence: async (evidenceId, targetType, targetUuid, linkType) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const link = await collectionService.linkEvidence(sketchId, evidenceId, {
        target_type: targetType,
        target_uuid: targetUuid,
        link_type: linkType ?? null
      })
      // Refresh the target's evidence list so the new link shows.
      await get().loadEvidenceForTarget(targetType, targetUuid)
      set({ saving: false })
      return link
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  unlinkEvidence: async (evidenceId, targetType, targetUuid) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      await collectionService.unlinkEvidence(sketchId, evidenceId, targetType, targetUuid)
      const key = targetKey(targetType, targetUuid)
      set((state) => ({
        evidenceByTarget: {
          ...state.evidenceByTarget,
          [key]: (state.evidenceByTarget[key] ?? []).filter((r) => r.id !== evidenceId)
        },
        saving: false
      }))
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  generateSuggestions: async () => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const generated = await collectionService.generateSuggestions(sketchId)
      set((state) => {
        const byId = new Map(state.suggestions.map((s) => [s.id, s]))
        generated.forEach((s) => byId.set(s.id, s))
        return { suggestions: Array.from(byId.values()), saving: false }
      })
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  refreshSuggestions: async () => {
    const { sketchId } = get()
    if (!sketchId) return
    const suggestions = await collectionService.listSuggestions(sketchId)
    set({ suggestions })
  },

  acceptSuggestion: async (suggestionId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const created = await collectionService.acceptSuggestion(sketchId, suggestionId)
      set((state) => ({
        collections: [...state.collections, created],
        membersByCollection: { ...state.membersByCollection, [created.id]: [] },
        suggestions: state.suggestions.map((s) =>
          s.id === suggestionId ? { ...s, status: 'accepted' as const } : s
        ),
        selectedCollectionId: created.id,
        saving: false
      }))
      // Members were created with the collection — refresh them.
      await get().refreshMembers(created.id)
      return created
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  },

  rejectSuggestion: async (suggestionId) => {
    const { sketchId } = get()
    if (!sketchId) throw new Error('No sketch selected.')
    set({ saving: true, error: null })
    try {
      const rejected = await collectionService.rejectSuggestion(sketchId, suggestionId)
      set((state) => ({
        suggestions: state.suggestions.map((s) => (s.id === suggestionId ? rejected : s)),
        saving: false
      }))
    } catch (error) {
      set({ saving: false, error: toErrorMessage(error) })
      throw error
    }
  }
}))
