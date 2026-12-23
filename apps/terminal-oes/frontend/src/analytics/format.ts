import type { KgNode, WaitCauseKind } from "./types";

export const WAIT_CAUSE_KIND_LABELS: Record<WaitCauseKind, string> = {
  tt_not_arrived: "TT not arrived",
  tt_not_ready: "TT not ready",
  landing_blocked: "Landing blocked",
  unknown: "Unknown",
};

export function formatWaitCauseKind(kind: WaitCauseKind | string | null | undefined): string {
  if (!kind) return "Unknown";
  if (kind in WAIT_CAUSE_KIND_LABELS) {
    return WAIT_CAUSE_KIND_LABELS[kind as WaitCauseKind];
  }
  return kind;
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
