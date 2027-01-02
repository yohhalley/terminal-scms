import type { KgNode, VisitsResponse, WaitCauseKind } from "./types";

export const WAIT_CAUSE_KIND_LABELS: Record<WaitCauseKind, string> = {
  tt_not_arrived: "TT not arrived",
  tt_not_ready: "TT not ready",
  landing_blocked: "Landing blocked",
  unknown: "Unknown",
};

const KG_DELAY_LABELS: Record<string, string> = {
  ...WAIT_CAUSE_KIND_LABELS,
  B5: "Wait under QC (B5)",
  B7: "Wait under RTG (B7)",
  QC_WAIT_TT: "QC waiting for TT",
  RTG_WAIT_TT: "RTG waiting for TT",
  waiting_for_tt: "Waiting for TT",
  waiting_for_qc: "Waiting for QC",
  waiting_for_rtg: "Waiting for RTG",
  operational_wait: "Operational wait",
  synthetic_skip: "Synthetic skip",
};

const BACKEND_ENUM_LABELS: Record<string, string> = {
  not_yet_measured: "Not yet measured",
  telemetry_reference: "Telemetry reference speeds",
  telemetry_reference_speeds: "Telemetry reference speeds",
  tt_ideal_cycle_not_defined: "TT ideal cycle not defined",
  wait_phases_not_recorded: "Wait phases not recorded",
  fast_profile_not_representative: "Fast profile (not representative)",
};

const FUEL_KEY_LABELS: Record<string, string> = {
  driving_lph: "Driving",
  stationary_lph: "Stationary",
  driving: "Driving",
  stationary: "Stationary",
};

/**
 * D-151 / TL review of PR #210 (m-1): label each Knowledge Graph delay by its cause.
 * The KG projection stores the wait phase in `cause`: `wait_at_qc` (TT waiting at QC) and
 * `wait_at_rtg` (TT waiting at RTG) are truck waits; `waiting_for_tt` (QC/RTG waiting for a
 * truck) is a crane wait. Excluded delays (synthetic skips, simulator failures) and any
 * other cause get no such label.
 */
export function kgDelayWaitLabel(delay: {
  cause?: string | null;
  category?: string | null;
  excluded?: boolean | null;
}): string | null {
  if (delay.excluded) return null;
  if (delay.category === "synthetic_skip" || delay.category === "simulator_failure") return null;
  if (delay.cause === "wait_at_qc" || delay.cause === "wait_at_rtg") return "Truck waiting for crane";
  if (delay.cause === "waiting_for_tt") return "Crane waiting for truck";
  return null;
}

export function formatWaitCauseKind(kind: WaitCauseKind | string | null | undefined): string {
  if (!kind) return "Unknown";
  if (kind in KG_DELAY_LABELS) {
    return KG_DELAY_LABELS[kind];
  }
  return kind;
}

export function formatBackendEnum(value: string | null | undefined, fallback = "—"): string {
  if (!value) return fallback;
  if (value in BACKEND_ENUM_LABELS) {
    return BACKEND_ENUM_LABELS[value];
  }
  return value.replace(/_/g, " ");
}

export function formatFuelRateLabel(key: string): string {
  if (key in FUEL_KEY_LABELS) {
    return FUEL_KEY_LABELS[key];
  }
  return key.replace(/_lph$/i, "").replace(/_/g, " ");
}

/**
 * D-140 1B: wait_cause_che is a CHE id string or null (never "unknown").
 */
export function formatWaitCauseChe(che: string | null | undefined): string {
  if (che && che.trim().length > 0 && che.trim().toLowerCase() !== "unknown") {
    return che.trim();
  }
  return "Unattributed";
}

export function formatPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) {
    return "—";
  }
  return `${(ratio * 100).toFixed(1)}%`;
}

export function formatSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "—";
  }
  if (seconds >= 3600) {
    const hrs = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    const rem = Math.round(seconds % 60);
    return `${hrs}h ${mins}m ${rem}s`;
  }
  if (seconds >= 120) {
    const mins = Math.floor(seconds / 60);
    const rem = (seconds % 60).toFixed(0);
    return `${mins}m ${rem}s`;
  }
  return `${seconds.toFixed(1)} s`;
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return "—";
  }
  return formatSeconds(ms / 1000);
}

export function formatSimTimeMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return "—";
  }
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const hrs = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `T+${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
}

export function formatRate(val: number | null | undefined, unit: string): string {
  if (val === null || val === undefined || !Number.isFinite(val)) {
    return "—";
  }
  return `${val.toFixed(1)} ${unit}`;
}

export function nodeDisplayName(node: KgNode): string {
  const candidates = [
    node.che_name,
    node.container_number,
    node.vessel_name,
    node.visit_code,
    node.entity_code,
    node.step_kind,
    node.process_type,
    node.cause,
    node.name,
  ];
  for (const c of candidates) {
    if (typeof c === "string" && c.trim().length > 0) {
      return c.trim();
    }
  }
  if (typeof node.container_visit_id === "number") {
    return `Container #${node.container_visit_id}`;
  }
  if (typeof node.carrier_visit_id === "number") {
    return `Visit #${node.carrier_visit_id}`;
  }
  if (typeof node.leg_id === "number") {
    return `Move L${node.leg_id}`;
  }
  const parts = node.key.split(":");
  return parts.length >= 3 ? parts.slice(2).join(":") : node.key;
}

// The default run is the first entry of epochs (the same one visits.json returns
// when no reset_epoch is requested).
export function currentRunEpoch(visits: VisitsResponse | null, selectedEpoch = ""): string {
  if (!visits) return "";
  return visits.epochs?.[0] || (!selectedEpoch ? visits.reset_epoch || "" : "");
}

function shortTimeZoneName(d: Date): string {
  const name = (locale?: string) =>
    new Intl.DateTimeFormat(locale, { timeZoneName: "short" })
      .formatToParts(d)
      .find((part) => part.type === "timeZoneName")?.value ?? "";
  const local = name();
  // Some browser locales show an offset (en-US: GMT+1). Prefer a named short label
  // such as CET or PST when another common locale provides one.
  if (local && !/^(GMT|UTC)[+-]/.test(local)) return local;
  for (const locale of ["en-GB", "en-US"]) {
    const candidate = name(locale);
    if (candidate && !/^(GMT|UTC)[+-]/.test(candidate)) return candidate;
  }
  return local;
}

export function runStartedLabel(visits: VisitsResponse | null, epoch: string, currentEpoch: string): string {
  let started: string | null | undefined = null;
  if (visits) {
    const run = Array.isArray(visits.epoch_runs)
      ? visits.epoch_runs.find((r) => r.reset_epoch === epoch)
      : undefined;
    if (run) {
      started = run.first_message_at;
    } else if (visits.reset_epoch === epoch) {
      started = visits.reset_epoch_first_message_at;
    }
  }
  let label = "Run started: unknown";
  if (started) {
    const d = new Date(started);
    if (!Number.isNaN(d.getTime())) {
      const pad = (n: number) => String(n).padStart(2, "0");
      const zone = shortTimeZoneName(d);
      label = "Run started " + d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
        + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + (zone ? " " + zone : "");
    }
  }
  return currentEpoch && epoch === currentEpoch ? label + " (current)" : label;
}
