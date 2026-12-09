// Shapes of GET /equipment/live.json and GET /equipment/<id>/live.json (D-119 §5.4).
// Only the fields the islands read are typed; the backend sends more.

export interface CurrentAction {
  status?: string | null;
  tag?: string | null;
  summary?: string | null;
  order_id?: number | string | null;
  container_number?: string | null;
  step_number?: number | null;
  total_steps?: number | null;
  handoff_partner?: string | null;
  started_at?: string | null;
  no_result?: boolean;
  no_result_badge?: string | null;
  no_result_summary?: string | null;
  no_result_detail?: string | null;
}

export interface LiveEquipment {
  id: number;
  tos_che_id?: string | number | null;
  name: string;
  type?: string | null;
  site_id: number;
  site_code?: string | null;
  enterprise_code?: string | null;
  powered_on: boolean;
  working: boolean;
  device_connected: boolean;
  data_valid: boolean;
  connected: boolean;
  stale: boolean;
  state_source?: string | null;
  last_seen?: string | null;
  latitude?: number | null;
  longitude?: number | null;
  heading?: number | null;
  speed_mps?: number | null;
  fuel_level?: number | null;
  energy_level?: number | null;
  simulation_session_id?: string | null;
  current_action?: CurrentAction | null;
}

export interface FleetPayload {
  generated_at: string;
  equipment: LiveEquipment[];
}

export interface ActionSummary {
  tag: string;
  summary: string;
  category: string;
}

export interface NoResultView {
  badge: string;
  summary: string;
  detail: string;
}

export interface ActionDetail {
  label: string;
  value: string;
}

export interface DetailPayload {
  generated_at: string;
  equipment: LiveEquipment;
  action_summary: ActionSummary;
  no_result: NoResultView | null;
  action_details: ActionDetail[];
  site_zone: string;
}
