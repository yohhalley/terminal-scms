// Local ~120 s sample window: full load, incremental merge, pruning and reset detection.
import type { SpreaderPayload, SpreaderSample } from "./types";

export const WINDOW_MS = 120_000;
export const MAX_SAMPLES = 300;

export interface SpreaderBuffer {
  equipmentId: number;
  contractVersion: string;
  samples: SpreaderSample[];
  highestSim: number | null;
  payload: SpreaderPayload;
}

const simOf = (p: SpreaderPayload) => (p.latest && typeof p.latest.sim_time_ms === "number" ? p.latest.sim_time_ms : null);

function highestOf(payload: SpreaderPayload): number | null {
  let best = simOf(payload);
  for (const s of payload.samples) if (best === null || s.sim_time_ms > best) best = s.sim_time_ms;
  return best;
}

export function prune(samples: SpreaderSample[], latestSim: number | null): SpreaderSample[] {
  const sorted = [...samples].sort((a, b) => a.sim_time_ms - b.sim_time_ms);
  const kept = latestSim === null ? sorted : sorted.filter((s) => s.sim_time_ms >= latestSim - WINDOW_MS);
  return kept.slice(Math.max(0, kept.length - MAX_SAMPLES));
}

/** True when a payload shows a scenario reset / new run (spec §2). */
export function isReset(held: SpreaderBuffer, payload: SpreaderPayload, incremental: boolean): boolean {
  if (payload.equipment_id !== held.equipmentId || payload.contract_version !== held.contractVersion) return true;
  const latestSim = simOf(payload);
  return incremental && latestSim !== null && held.highestSim !== null && latestSim < held.highestSim;
}

/** Apply a payload. `incremental` is true when it was requested with since_sim_ms. */
export function applyPayload(held: SpreaderBuffer | null, payload: SpreaderPayload, incremental: boolean): SpreaderBuffer {
  const byTime = new Map<number, SpreaderSample>();
  if (incremental && held) for (const s of held.samples) byTime.set(s.sim_time_ms, s);
  for (const s of payload.samples) byTime.set(s.sim_time_ms, s);
  const top = highestOf(payload);
  return {
    equipmentId: payload.equipment_id,
    contractVersion: payload.contract_version,
    samples: prune([...byTime.values()], simOf(payload) ?? top),
    highestSim: top ?? (held && incremental ? held.highestSim : null),
    payload,
  };
}

/** since_sim_ms for the next incremental poll: highest sample held. */
export function sinceOf(buffer: SpreaderBuffer | null): number | null {
  return buffer && buffer.samples.length ? buffer.samples[buffer.samples.length - 1].sim_time_ms : null;
}
