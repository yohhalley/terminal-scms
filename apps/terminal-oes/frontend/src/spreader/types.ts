// Shapes of GET /equipment/<id>/spreader.json (PR #194, execution/services/spreader_profile.py).
// Only the fields the side-profile widget reads are typed.

export type SpreaderKind = "QC" | "RTG";

export interface SpreaderSample {
  sim_time_ms: number;
  hoist_height_m: number | null;
  trolley_offset_m: number | null;
  twistlock_locked: boolean;
  phase: string;
  edge: boolean;
}

export interface SpreaderLatest {
  sim_time_ms: number | null;
  received_at: string | null;
  hoist_height_m: number | null;
  trolley_offset_m: number | null;
  hoist_speed_mps: number | null;
  trolley_speed_mps: number | null;
  twistlock_locked: boolean | null;
  phase: string | null;
  working: boolean;
  edge: boolean | null;
}

export interface SpreaderFreshness {
  stale: boolean;
  connected: boolean;
  last_seen: string | null;
}

export interface SpreaderChips {
  spreader_size_ft: number | null;
  container_number: string | null;
  wait_cause_che: string | null;
  waiting_for: string | null;
  block: string | null;
  bay: string | null;
  gantrying: boolean;
  freshness: SpreaderFreshness;
  energy_source: string | null;
  representative: boolean | null;
}

export interface SpreaderReference {
  [key: string]: number | string | number[] | null | undefined;
}

export interface SpreaderCadence {
  working_ms: number;
  idle_ms: number;
  edge_publish?: boolean;
  time_scale: number | null;
}

export interface SpreaderPayload {
  equipment_id: number;
  code: string;
  kind: SpreaderKind;
  contract_version: string;
  latest: SpreaderLatest | null;
  samples: SpreaderSample[];
  chips: SpreaderChips;
  reference: SpreaderReference;
  cadence: SpreaderCadence;
  /** Optional RTG bay cross-section (S3). Absent on older backends, null when unknown or QC. */
  context?: unknown;
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const numOrNull = (v: unknown) => v === null || v === undefined || (typeof v === "number" && Number.isFinite(v));

function isSample(v: unknown): v is SpreaderSample {
  if (!isObj(v)) return false;
  return typeof v.sim_time_ms === "number" && Number.isFinite(v.sim_time_ms)
    && numOrNull(v.hoist_height_m) && numOrNull(v.trolley_offset_m)
    && typeof v.twistlock_locked === "boolean" && typeof v.edge === "boolean";
}

export function isSpreaderPayload(payload: unknown): payload is SpreaderPayload {
  if (!isObj(payload)) return false;
  const p = payload;
  if (typeof p.equipment_id !== "number" || (p.kind !== "QC" && p.kind !== "RTG")) return false;
  if (typeof p.contract_version !== "string") return false;
  if (!Array.isArray(p.samples) || !p.samples.every(isSample)) return false;
  if (p.latest !== null && !(isObj(p.latest) && numOrNull(p.latest.sim_time_ms))) return false;
  if (!isObj(p.chips) || !isObj(p.chips.freshness) || !isObj(p.reference) || !isObj(p.cadence)) return false;
  if (typeof p.cadence.working_ms !== "number" || p.cadence.working_ms <= 0) return false;
  return true;
}

/** QC / STS / RTG carry a spreader side-profile (same codes as the backend's spreader_kind). */
export function isSpreaderType(type: string | null | undefined): boolean {
  const code = (type || "").toUpperCase();
  return code === "QC" || code === "STS" || code === "RTG";
}
