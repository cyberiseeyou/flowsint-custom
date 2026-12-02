// ================================
// FLOW TYPE DEFINITIONS
// ================================

export interface Flow {
  id: string
  class_name: string
  name: string
  module: string
  description: string
  documentation: string
  category: string
  created_at: string
  last_updated_at: string
  wobblyType?: boolean
}

// ================================
// FLOW DATA STRUCTURES
// ================================

export interface FlowsData {
  [category: string]: Flow[]
}

export interface FlowData {
  items: FlowsData
}

// ================================
// COMPONENT PROPS INTERFACES
// ================================

export interface FlowItemProps {
  flow: Flow
  category: string
}

// ================================
// FLOW EXECUTIONS
// ================================

export type FlowExecutionStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled'

export type FlowStepStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'incomplete'
  | 'failed'
  | 'skipped'

export interface FlowStepSummary {
  count: number
  labels: string[]
  type?: string
  truncated?: boolean
  reused_from_step?: number
}

export interface FlowStepExecution {
  id: string
  branch_id: string
  branch_name: string | null
  node_id: string
  enricher_name: string
  job_id: string | null
  step_index: number
  depth: number
  status: FlowStepStatus
  cache_hit: boolean
  items_in: number | null
  items_out: number | null
  created_node_count: number | null
  created_edge_count: number | null
  created_node_ids: string[]
  input_summary: FlowStepSummary | null
  output_summary: FlowStepSummary | null
  error: string | null
  started_at: string | null
  completed_at: string | null
  duration_ms: number | null
}

export interface FlowExecutionSummary {
  total_steps: number
  succeeded: number
  incomplete: number
  failed: number
  skipped: number
  created_nodes: number
  created_edges: number
}

export interface FlowExecution {
  id: string
  flow_id: string | null
  flow_name: string
  sketch_id: string
  investigation_id: string | null
  celery_task_id: string | null
  status: FlowExecutionStatus
  target_node_uuids: string[]
  target_labels: string[]
  summary: FlowExecutionSummary | null
  error: string | null
  created_by: string | null
  created_at: string | null
  started_at: string | null
  completed_at: string | null
  duration_ms: number | null
  steps?: FlowStepExecution[]
}

/** Flow row as returned by GET /flows (list enrichment fields). */
export interface FlowListItem {
  id: string
  name: string
  description: string | null
  category: string[] | null
  flow_schema: { nodes?: unknown[]; edges?: unknown[]; seeded?: boolean } | null
  created_at: string
  last_updated_at: string
  input_type: string | null
  step_count: number | null
  seeded: boolean | null
  last_execution: FlowExecution | null
}
