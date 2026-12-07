import { fetchWithAuth } from './api'

export type CollectionMemberType = 'node' | 'relationship'
export type ClassificationKind =
  | 'family'
  | 'personal'
  | 'professional'
  | 'financial'
  | 'digital'
  | 'organizational'
export type VerificationStatus =
  | 'unverified'
  | 'reported'
  | 'corroborated'
  | 'verified'
  | 'disputed'
export type SuggestionStatus = 'pending' | 'accepted' | 'rejected'
export type EvidenceTargetType = 'node' | 'relationship' | 'collection'

export interface Collection {
  id: string
  sketch_id: string
  parent_collection_id: string | null
  name: string
  description: string | null
  color: string | null
  icon: string | null
  is_automatic: boolean
  created_by: string | null
  created_at: string
  updated_at: string
}

export interface CollectionMember {
  id: string
  collection_id: string
  member_type: CollectionMemberType
  member_id: string
  added_by: string | null
  added_at: string
}

export interface RelationshipClassification {
  id: string
  relationship_uuid: string
  label: string
  classification: ClassificationKind
  custom_type: string | null
  verification_status: VerificationStatus
  confidence_source: string | null
  confidence_credibility: number | null
  notes: string | null
  valid_from: string | null
  valid_until: string | null
  classified_by: string | null
  created_at: string
  updated_at: string
}

export interface RunEvidenceOutcome {
  status: string
  enricher: string
  records_returned: number | null
  target_count: number
  created_count: number
  changed_count: number
  sources_checked: string[]
  sources_unchecked: { source: string; reason: string | null }[]
  suggested_prerequisites: string[]
  record_document_uuids: string[]
  payload_ref: string | null
  reason?: string
  error?: string
  gate?: Record<string, unknown>
  scan_id?: string
  input_gate?: { dropped_empty: number; gate_blocked: number; inputs_provided: number }
  payload?: Record<string, unknown>
}

export interface EvidenceRecord {
  id: string
  title: string
  source_type: string | null
  source_url: string | null
  /** All source URLs the run consulted (source_url is primary). */
  source_urls: string[] | null
  /** Raw-payload reference: scan id, job id, or record Document uuid. */
  payload_ref: string | null
  /** Structured run outcome for auto-created evidence; null for manual records. */
  outcome: RunEvidenceOutcome | null
  description: string | null
  collected_at: string
  created_by: string | null
  /** Set on automatic run evidence; null for investigator-created records. */
  enrichment_job_id: string | null
}

export interface EvidenceLink {
  id: string
  evidence_id: string
  target_type: EvidenceTargetType
  target_uuid: string
  link_type: string | null
  created_at: string
}

export interface SuggestionMember {
  member_type: CollectionMemberType
  member_id: string
}

export interface CollectionSuggestion {
  id: string
  sketch_id: string
  suggested_name: string
  rule_name: string
  member_uuids: SuggestionMember[]
  confidence_source: string | null
  confidence_credibility: number | null
  status: SuggestionStatus
  reviewed_by: string | null
  created_at: string
}

const base = (sketchId: string) => `/api/sketches/${sketchId}`

// NOTE on trailing slashes: the API app runs with redirect_slashes=False
// and registers the three root routes as "/" (collections, evidence,
// relationship-classifications). A request without the trailing slash
// 404s. All other routes take no trailing slash.

export const collectionService = {
  // --- Collections ---
  listCollections: async (sketchId: string, topLevelOnly = false): Promise<Collection[]> => {
    return fetchWithAuth(`${base(sketchId)}/collections/?top_level_only=${topLevelOnly}`, {
      method: 'GET'
    })
  },
  getCollection: async (sketchId: string, collectionId: string): Promise<Collection> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}`, {
      method: 'GET'
    })
  },
  createCollection: async (
    sketchId: string,
    body: {
      name: string
      description?: string | null
      color?: string | null
      icon?: string | null
      parent_collection_id?: string | null
    }
  ): Promise<Collection> => {
    return fetchWithAuth(`${base(sketchId)}/collections/`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  updateCollection: async (
    sketchId: string,
    collectionId: string,
    body: Partial<Pick<Collection, 'name' | 'description' | 'color' | 'icon'>>
  ): Promise<Collection> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    })
  },
  deleteCollection: async (sketchId: string, collectionId: string): Promise<null> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}`, {
      method: 'DELETE'
    })
  },
  moveCollection: async (
    sketchId: string,
    collectionId: string,
    parentCollectionId: string | null
  ): Promise<Collection> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}/move`, {
      method: 'POST',
      body: JSON.stringify({ parent_collection_id: parentCollectionId })
    })
  },
  listMembers: async (sketchId: string, collectionId: string): Promise<CollectionMember[]> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}/members`, {
      method: 'GET'
    })
  },
  addMember: async (
    sketchId: string,
    collectionId: string,
    body: { member_type: CollectionMemberType; member_id: string }
  ): Promise<CollectionMember> => {
    return fetchWithAuth(`${base(sketchId)}/collections/${collectionId}/members`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  removeMember: async (
    sketchId: string,
    collectionId: string,
    memberType: CollectionMemberType,
    memberId: string
  ): Promise<null> => {
    return fetchWithAuth(
      `${base(sketchId)}/collections/${collectionId}/members/${memberType}/${encodeURIComponent(memberId)}`,
      { method: 'DELETE' }
    )
  },

  // --- Suggestions ---
  generateSuggestions: async (sketchId: string): Promise<CollectionSuggestion[]> => {
    return fetchWithAuth(`${base(sketchId)}/collections/suggestions/generate`, {
      method: 'POST'
    })
  },
  listSuggestions: async (
    sketchId: string,
    status?: SuggestionStatus
  ): Promise<CollectionSuggestion[]> => {
    const query = status ? `?status=${status}` : ''
    return fetchWithAuth(`${base(sketchId)}/collections/suggestions${query}`, {
      method: 'GET'
    })
  },
  getSuggestion: async (sketchId: string, suggestionId: string): Promise<CollectionSuggestion> => {
    return fetchWithAuth(`${base(sketchId)}/collections/suggestions/${suggestionId}`, {
      method: 'GET'
    })
  },
  acceptSuggestion: async (sketchId: string, suggestionId: string): Promise<Collection> => {
    return fetchWithAuth(`${base(sketchId)}/collections/suggestions/${suggestionId}/accept`, {
      method: 'POST'
    })
  },
  rejectSuggestion: async (
    sketchId: string,
    suggestionId: string
  ): Promise<CollectionSuggestion> => {
    return fetchWithAuth(`${base(sketchId)}/collections/suggestions/${suggestionId}/reject`, {
      method: 'POST'
    })
  },

  // --- Relationship classifications ---
  classify: async (
    sketchId: string,
    body: {
      relationship_uuid: string
      label?: string | null
      classification: ClassificationKind
      custom_type?: string | null
      verification_status?: VerificationStatus | null
      confidence_source?: string | null
      confidence_credibility?: number | null
      notes?: string | null
      valid_from?: string | null
      valid_until?: string | null
    }
  ): Promise<RelationshipClassification> => {
    return fetchWithAuth(`${base(sketchId)}/relationship-classifications/`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  listClassifications: async (sketchId: string): Promise<RelationshipClassification[]> => {
    return fetchWithAuth(`${base(sketchId)}/relationship-classifications/`, {
      method: 'GET'
    })
  },
  getClassification: async (
    sketchId: string,
    relationshipUuid: string
  ): Promise<RelationshipClassification> => {
    return fetchWithAuth(
      `${base(sketchId)}/relationship-classifications/${encodeURIComponent(relationshipUuid)}`,
      { method: 'GET' }
    )
  },
  updateClassification: async (
    sketchId: string,
    relationshipUuid: string,
    body: Partial<{
      label: string | null
      classification: ClassificationKind
      custom_type: string | null
      verification_status: VerificationStatus | null
      confidence_source: string | null
      confidence_credibility: number | null
      notes: string | null
      valid_from: string | null
      valid_until: string | null
    }>
  ): Promise<RelationshipClassification> => {
    return fetchWithAuth(
      `${base(sketchId)}/relationship-classifications/${encodeURIComponent(relationshipUuid)}`,
      { method: 'PUT', body: JSON.stringify(body) }
    )
  },

  // --- Evidence ---
  createEvidence: async (
    sketchId: string,
    body: {
      title: string
      source_type?: string | null
      source_url?: string | null
      description?: string | null
    }
  ): Promise<EvidenceRecord> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  listEvidence: async (sketchId: string): Promise<EvidenceRecord[]> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/`, { method: 'GET' })
  },
  getEvidence: async (sketchId: string, evidenceId: string): Promise<EvidenceRecord> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/${evidenceId}`, { method: 'GET' })
  },
  updateEvidence: async (
    sketchId: string,
    evidenceId: string,
    body: Partial<Pick<EvidenceRecord, 'title' | 'source_type' | 'source_url' | 'description'>>
  ): Promise<EvidenceRecord> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/${evidenceId}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    })
  },
  listEvidenceByTarget: async (
    sketchId: string,
    targetType: EvidenceTargetType,
    targetUuid: string
  ): Promise<EvidenceRecord[]> => {
    return fetchWithAuth(
      `${base(sketchId)}/evidence/target/${targetType}/${encodeURIComponent(targetUuid)}`,
      { method: 'GET' }
    )
  },
  listEvidenceLinks: async (sketchId: string, evidenceId: string): Promise<EvidenceLink[]> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/${evidenceId}/links`, { method: 'GET' })
  },
  linkEvidence: async (
    sketchId: string,
    evidenceId: string,
    body: { target_type: EvidenceTargetType; target_uuid: string; link_type?: string | null }
  ): Promise<EvidenceLink> => {
    return fetchWithAuth(`${base(sketchId)}/evidence/${evidenceId}/links`, {
      method: 'POST',
      body: JSON.stringify(body)
    })
  },
  unlinkEvidence: async (
    sketchId: string,
    evidenceId: string,
    targetType: EvidenceTargetType,
    targetUuid: string
  ): Promise<null> => {
    return fetchWithAuth(
      `${base(sketchId)}/evidence/${evidenceId}/links/${targetType}/${encodeURIComponent(targetUuid)}`,
      { method: 'DELETE' }
    )
  }
}
