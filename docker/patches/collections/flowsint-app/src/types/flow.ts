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
  /** Per-step input cap setting (null = default 200, 0 = unlimited). */
  max_step_inputs?: number | null
  /** Cap that will apply at launch, resolved server-side. */
  effective_max_step_inputs?: number | null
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

/** Inputs held back from a step by the per-step input cap. */
export interface FlowSkippedInputSummary {
  reason: 'input_cap'
  cap: number | null
  count: number
  labels: string[]
  truncated?: boolean
}

/** One condition's recorded outcome on a step execution. */
export interface FlowConditionResult {
  type: string
  summary: string
  input_count: number
  passed_count: number
  filtered_count: number
  filtered_labels: string[]
  filtered_truncated?: boolean
  reason?: string
  gate_passed?: boolean
}

/** One settled pair behind an already_executed skip. */
export interface FlowExecutedReference {
  enricher?: string
  target_uuid?: string
  target_label?: string
  job_id?: string
  last_status?: string
  /** Run-evidence record of the settled run (Track I3). */
  evidence_id?: string
}

/** A step's condition evaluation (conditional recipes). */
export interface FlowConditionSummary {
  conditions: FlowConditionResult[]
  input_count: number
  kept_count: number
  rejected_count: number
  filtered_count: number
  skip_reason?: string
  skip_detail?: string
  /** If steps: the track this branch took. */
  route?: 'pass' | 'fail'
  /** Skip inherited from an upstream condition block. */
  propagated?: boolean
  /** already_executed skips: settled pairs + original refs. */
  executed?: FlowExecutedReference[]
  original_job_id?: string
  original_evidence_id?: string
}

export interface FlowStepExecution {
  id: string
  branch_id: string
  branch_name: string | null
  node_id: string
  /** Stable step UUID; null on pre-step-ID executions. */
  flow_step_id: string | null
  /** Step display name snapshotted at run time. */
  step_label: string | null
  enricher_name: string
  job_id: string | null
  /** already_executed skips: the settled run's evidence id. */
  evidence_id: string | null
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
  skipped_input_count: number | null
  skipped_input_summary: FlowSkippedInputSummary | null
  /** Condition evaluation; null when the step had none. */
  condition_summary: FlowConditionSummary | null
  /** Derived server-side: step ran past the 20-minute budget. */
  timed_out: boolean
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
  capped_steps?: number
  skipped_inputs?: number
  timed_out_steps?: number
  conditioned_steps?: number
  condition_skipped_steps?: number
  condition_filtered_inputs?: number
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
  /** Effective per-step input cap snapshotted at launch. */
  max_step_inputs: number | null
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
  max_step_inputs: number | null
  effective_max_step_inputs: number | null
  created_at: string
  last_updated_at: string
  input_type: string | null
  step_count: number | null
  seeded: boolean | null
  last_execution: FlowExecution | null
}
