export type AnalyticsTab = "kpis" | "timeline" | "kg";

export interface AnalyticsConfig {
  initialTab: AnalyticsTab;
  urls: {
    visits: string;
    kpis: string;
    timelineBase: string;
    kgSummary: string;
    kgSubgraph: string;
    kgContainersBase: string;
  };
  pollMs: number;
}

export interface VisitItem {
  carrier_visit_id: number;
  label: string;
  site_code: string | null;
  last_status: string | null;
}

export interface EpochRun {
  reset_epoch: string;
  // First time Historian received a message for this run (ISO Z), or null.
  first_message_at: string | null;
}

export interface VisitsResponse {
  reset_epoch: string | null;
  epochs: string[];
  // Optional until the backend serving these fields is deployed.
  reset_epoch_first_message_at?: string | null;
  // Sorted by first_message_at descending, nulls last. Order can differ from epochs:
  // always look up by reset_epoch.
  epoch_runs?: EpochRun[] | null;
  visits: VisitItem[];
  reason?: string;
}

export type WaitCauseKind =
  | "tt_not_arrived"
  | "tt_not_ready"
  | "landing_blocked"
  | "unknown";

export interface WaitByCauseItem {
  wait_cause_che: string | null;
  wait_cause_kind: WaitCauseKind;
  wait_s: number;
  moves: number;
}

export interface QcMoveSegment {
  name?: string;
  label?: string;
  duration_s?: number;
  distance_m?: number;
  speed_mps?: number;
  [key: string]: unknown;
}

export interface QcMove {
  order_id: number | null;
  leg_id: number | null;
  container_visit_id: number | null;
  che_id: number | null;
  crane: string | null;
  move_type: string;
  excluded: boolean;
  excluded_reason: string | null;
  t_ideal_s: number | null;
  t_actual_s: number | null;
  p: number | null;
  above_standard: boolean;
  above_standard_flag: string | null;
  ideal_source: string;
  fallback_warning: boolean;
  fallback_warning_text: string | null;
  assumption_flags: string[];
  wait_s: number | null;
  wait_cause_che: string | null;
  wait_cause_kind: WaitCauseKind | null;
  wait_phase: string | null;
  segments: QcMoveSegment[];
  deltas: Record<string, unknown> | null;
  crane_controlled_s: number | null;
}

export interface QcOeeSummary {
  value: number | null;
  performance: number | null;
  reason: string | null;
  sum_ideal_s: number | null;
  sum_actual_s: number | null;
  effective_mean_ideal_cycle_s: number | null;
  ideal_label: string;
  definition: string;
  availability: string;
  quality: string;
  actual_basis: string;
  wait_s: number | null;
  wait_reason: string | null;
  wait_by_cause: WaitByCauseItem[];
  wait_attribution_source: string;
  speed_basis: string;
  formula_version: string;
  fallback_ideal_s: number;
  fallback_policy: string;
  fallback_count: number;
  fallback_warning: boolean;
  fallback_warning_text: string | null;
  above_standard_count: number;
  above_standard_warning: string | null;
  excluded_count: number;
  cycle_s: number | null;
  implied_moves_per_h: number | null;
  moves: number;
}

/** RTG OEE contract (BE-rtg-oee-contract-2026-12-27). Every field is optional/nullable
 * defensively: the frontend must render payloads from before the backend lands. */
export interface RtgByCraneItem {
  crane?: string | null;
  che_id?: number | null;
  performance?: number | null;
  sum_ideal_s?: number | null;
  sum_actual_s?: number | null;
  moves?: number | null;
  fallback_count?: number | null;
  wait_s?: number | null;
}

export interface RtgOeeSummary {
  value?: number | null;
  performance?: number | null;
  reason?: string | null;
  sum_ideal_s?: number | null;
  sum_actual_s?: number | null;
  effective_mean_ideal_cycle_s?: number | null;
  ideal_label?: string | null;
  definition?: string | null;
  availability?: string | null;
  quality?: string | null;
  actual_basis?: string | null;
  wait_s?: number | null;
  wait_reason?: string | null;
  wait_by_cause?: WaitByCauseItem[] | null;
  wait_attribution_source?: string | null;
  speed_basis?: string | null;
  formula_version?: string | null;
  fallback_ideal_s?: number | null;
  fallback_policy?: string | null;
  fallback_count?: number | null;
  fallback_warning?: boolean | null;
  fallback_warning_text?: string | null;
  above_standard_count?: number | null;
  above_standard_warning?: string | null;
  excluded_count?: number | null;
  cycle_s?: number | null;
  implied_moves_per_h?: number | null;
  moves?: number | null;
  by_crane?: RtgByCraneItem[] | null;
}

export interface RtgSlot {
  block?: string | null;
  bay_label?: string | null;
  row?: number | string | null;
  tier?: number | string | null;
}

export interface RtgMoveSegment {
  name?: string;
  label?: string;
  seconds?: number;
  duration_s?: number;
  [key: string]: unknown;
}

export interface RtgMove {
  order_id?: number | null;
  leg_id?: number | null;
  container_visit_id?: number | null;
  che_id?: number | null;
  crane?: string | null;
  move_type?: string | null;
  excluded?: boolean | null;
  excluded_reason?: string | null;
  t_ideal_s?: number | null;
  t_actual_s?: number | null;
  p?: number | null;
  above_standard?: boolean | null;
  above_standard_flag?: string | null;
  ideal_source?: string | null;
  fallback_warning?: boolean | null;
  fallback_warning_text?: string | null;
  assumption_flags?: string[] | null;
  wait_s?: number | null;
  wait_cause_che?: string | null;
  wait_cause_kind?: WaitCauseKind | string | null;
  wait_phase?: string | null;
  segments?: RtgMoveSegment[] | null;
  deltas?: Record<string, unknown> | null;
  crane_controlled_s?: number | null;
  destination_position_code?: string | null;
  slot?: RtgSlot | null;
  geometry_source?: string | null;
  positioning_s?: number | null;
}

export interface TtOeeSummary {
  gross: number | null;
  u: number | null;
  pc: number | null;
  pc_reason: string | null;
  availability: string;
  quality: string;
  net_cycle_label: string;
  excluded_count: number;
  reason: string | null;
}

export interface TtBucket {
  code: string;
  label: string;
  seconds: number | null;
  measured: boolean;
}

export interface TtJob {
  tt: string | null;
  che_id: number | null;
  order_id: number | null;
  leg_id: number | null;
  idle_before_s: number | null;
  b4_s: number | null;
  b5_s: number | null;
  b6_s: number | null;
  b7_s: number | null;
  net_cycle_s: number | null;
  gross_cycle_s: number | null;
  excluded: boolean;
  excluded_reason: string | null;
}

export interface KpiCompanions {
  dwell_so_far_s: number | null;
  dwell_so_far_count: number;
  scripted_truck_turn_time_s: number | null;
  scripted_truck_turn_time_label: string;
  telemetry: Record<string, unknown> | null;
  tt_fuel_rates_realistic: {
    driving_lph?: number;
    stationary_lph?: number;
    speed_basis?: string;
    fast_profile_label?: string;
    [key: string]: number | string | undefined;
  };
}

export interface KpisResponse {
  meta: {
    reset_epoch: string;
    carrier_visit_id: number;
    timing_profile: string;
    representative: boolean;
    profile_label: string;
    computed_at_sim_ms: number | null;
    period: {
      start_sim_ms: number | null;
      end_sim_ms: number | null;
    };
  };
  qc_oee: QcOeeSummary;
  qc_moves: QcMove[];
  /** Added by the RTG OEE backend slice; absent on older payloads. */
  rtg_oee?: RtgOeeSummary | null;
  rtg_moves?: RtgMove[] | null;
  tt_oee: TtOeeSummary;
  tt_buckets: TtBucket[];
  tail_idle_s: number | null;
  tt_jobs: TtJob[];
  companions: KpiCompanions;
  reason?: string;
}

export interface TimelineEntry {
  kind: string;
  occurred_at: string;
  sim_time_ms: number | null;
  end_sim_time_ms: number | null;
  entity_type: string | null;
  entity_id: number | null;
  name: string | null;
  che_id: number | null;
  order_id: number | null;
  leg_id: number | null;
  session_id: string | null;
}

export interface TimelineResponse {
  reset_epoch: string;
  carrier_visit_id: number;
  entries: TimelineEntry[];
  reason?: string;
}

export interface KgTopCause {
  category: string;
  cause: string;
  wait_cause_che_id: number | null;
  wait_cause_che_name: string;
  count: number;
  total_duration_ms: number;
}

export interface KgSummaryResponse {
  reset_epoch: string;
  node_count: number;
  edge_count: number;
  counts: Record<string, number>;
  real_delay_count: number;
  excluded_delay_count: number;
  total_real_delay_ms: number;
  top_causes: KgTopCause[];
}

export interface KgNode {
  key: string;
  label: string;
  reset_epoch?: string;
  [prop: string]: unknown;
}

export interface KgEdge {
  source: string;
  target: string;
  type: string;
  [prop: string]: unknown;
}

export interface KgSubgraphResponse {
  reset_epoch: string;
  nodes: KgNode[];
  edges: KgEdge[];
  truncated: boolean;
  max_nodes: number;
  max_edges: number;
}

export interface KgDelayNode extends KgNode {
  category?: string;
  cause?: string;
  duration_ms?: number;
  start_sim_time_ms?: number;
  end_sim_time_ms?: number;
  owner_che_id?: number | null;
  owner_che_name?: string;
  wait_cause_che_id?: number | null;
  wait_cause_che_name?: string;
  wait_cause_kind?: WaitCauseKind | string;
  excluded?: boolean;
  excluded_reason?: string | null;
  process_step?: string;
}

export interface KgContainerDelaysResponse {
  reset_epoch: string;
  container: KgNode;
  delays: KgDelayNode[];
  real_delay_count: number;
  excluded_count: number;
  total_delay_ms: number;
}

export interface KgCustodyMove extends KgNode {
  leg_id?: number;
  order_id?: number;
  sim_time_ms?: number;
  occurred_at?: string;
  process_step?: string;
  process_type?: string;
  from_che_name?: string;
  to_che_name?: string;
  che_name?: string;
  step_kind?: string;
}

export interface KgContainerCustodyResponse {
  reset_epoch: string;
  container: KgNode;
  visit: KgNode | null;
  vessel: KgNode | null;
  current_che: KgNode | null;
  moves: KgCustodyMove[];
}
