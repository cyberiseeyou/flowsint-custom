import { fetchWithAuth } from './api'

/** Reference to a graph entity in timeline payloads. */
export interface TimelineEntityRef {
  id: string
  uuid: string
  label: string
  type: string
  role: string
}

/** Evidence node backing a timeline event or highlight. */
export interface TimelineEvidenceRef {
  node_id: string
  node_uuid: string
  label: string
  type: string
  source: string
  url: string
}

/** One structured timeline event from the backend builder. */
export interface TimelineEvent {
  id: string
  kind: string
  title: string
  event: string
  date: string
  start: string
  end: string
  precision: 'day' | 'month' | 'year' | 'range' | string
  entity: TimelineEntityRef
  related_entities: TimelineEntityRef[]
  entity_ids: string[]
  entity_uuids: string[]
  edge_ids: string[]
  edge_uuids: string[]
  focus_node_id: string
  focus_node_uuid: string
  lane_id: string
  lane_node_id: string
  lane_label: string
  who: string
  relationship: string
  why: string
  source: string
  evidence: TimelineEvidenceRef[]
  historical: boolean
  highlight: boolean
}

/** Swimlane metadata (primary subjects first). */
export interface TimelineLane {
  id: string
  node_id: string
  label: string
  type: string
  role: string
  rank: number
  event_count: number
  first: string
  last: string
}

/** Briefing highlight: who, role/relationship, why, evidence. */
export interface TimelineHighlight {
  id: string
  event_id: string
  kind: string
  date: string
  start: string
  end: string
  title: string
  event: string
  who: string
  relationship: string
  why: string
  source: string
  entity: TimelineEntityRef
  related_entities: TimelineEntityRef[]
  entity_ids: string[]
  entity_uuids: string[]
  edge_ids: string[]
  edge_uuids: string[]
  focus_node_id: string
  focus_node_uuid: string
  evidence: TimelineEvidenceRef[]
}

/** Node activity interval for temporal brushing. */
export interface NodeActivityInterval {
  node_id: string
  node_uuid: string
  start: string
  end: string
  basis: string
}

/** Edge activity interval for temporal brushing. */
export interface EdgeActivityInterval {
  edge_id: string
  edge_uuid: string
  start: string
  end: string
  basis: string
}

/** Full coordinated-timeline payload for one sketch. */
export interface SketchTimeline {
  sketch_id: string
  generated_at: string
  events: TimelineEvent[]
  lanes: TimelineLane[]
  highlights: TimelineHighlight[]
  activity: {
    nodes: NodeActivityInterval[]
    edges: EdgeActivityInterval[]
  }
  bounds: { start: string; end: string } | null
  primary_node_ids: string[]
  counts: {
    events: number
    historical_events: number
    highlights: number
    lanes: number
  }
}

export const timelineService = {
  getTimeline: async (sketchId: string): Promise<SketchTimeline> => {
    return fetchWithAuth(`/api/sketches/${sketchId}/timeline`, {
      method: 'GET'
    })
  }
}
