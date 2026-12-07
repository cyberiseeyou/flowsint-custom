export interface EnricherProperty {
  name: string
  type: string
}

export interface EnricherIO {
  type: string
  properties: EnricherProperty[]
}

export interface EnricherParamSchemaItem {
  name: string
  type: string
  description: string
  default: string
  required: boolean
  provider?: string
}

// Per-user key status attached by GET /enrichers (Track C).
// The registry catalog below carries its own RequiredKey shape
// from GET /enrichers/registry.
export interface EnricherRequiredKey {
  name: string
  provider: string
  required: boolean
  configured: boolean
  source: 'vault' | 'env' | 'missing'
}

export interface Enricher {
  id: string
  class_name: string
  category: string
  name: string
  module: string
  documentation: string | null
  description: string | null
  inputs: EnricherIO
  outputs: EnricherIO
  type: string
  required_params: boolean
  params: Record<string, string>
  params_schema: EnricherParamSchemaItem[]
  required_keys?: EnricherRequiredKey[]
  /** Base type this enricher was inherited through (custom types). */
  inherited_via?: string
  /** Custom type the enricher list was resolved for. */
  custom_type?: string
  settings?: Record<string, string>
  icon: string | null
  wobblyType?: boolean
}

// ================================
// NODE DATA TYPE FOR ENRICHER STORE
// ================================

export interface EnricherNodeData extends Enricher, Record<string, unknown> {
  color?: string
  computationState?: 'pending' | 'processing' | 'completed' | 'error'
  key: string
  /** Stable step UUID (conditional recipes); survives renames. */
  step_id?: string
  /** Investigator-facing step name; identity stays step_id. */
  label?: string
  /** Step conditions evaluated before execution (AND-composed). */
  conditions?: import('@/lib/flow-conditions').FlowCondition[]
}

// ================================
// DATA STRUCTURES
// ================================

export interface ScansData {
  [category: string]: Enricher[]
}

export interface EnricherData {
  items: ScansData
}

// ================================
// COMPONENT PROPS INTERFACES
// ================================

export interface EnricherItemProps {
  enricher: Enricher
  category: string
}

export interface EnricherNodeProps {
  data: EnricherNodeData
  isConnectable?: boolean
  selected?: boolean
}

// ================================
// ENRICHER DATA STRUCTURES
// ================================

export interface EnrichersData {
  [category: string]: Enricher[]
}

export interface EnricherData {
  items: EnrichersData
}

// ================================
// COMPONENT PROPS INTERFACES
// ================================

export interface EnricherItemProps {
  enricher: Enricher
  category: string
}

// ================================
// REGISTRY CATALOG (GET /enrichers/registry)
// ================================

export type EnricherPosture = 'passive' | 'standard' | 'active'
export type EnricherSource = 'host' | 'core' | 'template'
export type EnricherKeyStatus = 'ready' | 'missing_key' | 'no_key_needed'

export interface RequiredKey {
  name: string
  description: string | null
  required: boolean
  configured: boolean
  configured_via: 'vault' | 'env' | null
}

export interface EnricherRunStats {
  runs: number
  succeeded: number
  incomplete: number
  failed: number
  cancelled: number
  success_rate: number | null
  avg_created_nodes: number | null
  avg_duration_seconds: number | null
  last_run_at: string | null
  last_status: string | null
}

/** Structured AI-facing guidance for one enricher (enricher_guidance). */
export interface EnricherGuidance {
  name: string
  reviewed: boolean
  purpose: string
  category: string | null
  input_type: string
  output_type: string
  required_inputs: {
    node_type: string
    identifier_requirements: string[]
  }
  expected_outputs: {
    node_type: string
    key_data: string[]
  }
  when_to_use: string[]
  when_not_to_use: string[]
  prerequisites: string[]
  posture: EnricherPosture
  posture_rationale: string
}

export interface RegistryEntry {
  name: string
  class_name: string | null
  module: string | null
  description: string | null
  documentation: string | null
  category: string | null
  inputs: EnricherIO | null
  outputs: EnricherIO | null
  params_schema: EnricherParamSchemaItem[]
  required_params: boolean | null
  icon: string | null
  source: EnricherSource
  posture: EnricherPosture
  posture_rationale: string
  posture_reviewed: boolean
  guidance: EnricherGuidance
  required_keys: RequiredKey[]
  key_status: EnricherKeyStatus
  /** Custom types that inherit this enricher via their base type. */
  inherited_custom_types?: { name: string; via: string }[]
  stats: EnricherRunStats
}

export interface EnricherRecentRun {
  job_id: string
  sketch_id: string | null
  investigation_id: string | null
  status: string
  records_returned: number | null
  created_nodes: number | null
  duration_seconds: number | null
  target_labels: string[]
  error: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string | null
}

export interface EnricherDetail extends RegistryEntry {
  recent_runs: EnricherRecentRun[]
}
