// Display clock on Sim/TimeMs, interpolation, phase-edge snap and abrupt-jump guard (spec §5),
// plus the trail segments with laden/empty split and sim-age fading (spec §4).
import { WINDOW_MS } from "./buffer";
import type { SpreaderSample } from "./types";

export interface Point {
  sim: number;
  h: number;
  t: number;
  locked: boolean;
  phase: string;
}

const finite = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);

export function toPoints(samples: SpreaderSample[]): Point[] {
  const out: Point[] = [];
  for (const s of samples) {
    if (!finite(s.hoist_height_m) || !finite(s.trolley_offset_m)) continue;
    out.push({ sim: s.sim_time_ms, h: s.hoist_height_m, t: s.trolley_offset_m, locked: s.twistlock_locked, phase: s.phase || "" });
  }
  return out;
}

export function timeScaleOf(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 1;
}

export interface Anchor { sim: number; wall: number }

/** t_disp = anchor.sim + (now − anchor.wall) · time_scale − one working cadence. */
export function displayTime(anchor: Anchor, now: number, timeScale: unknown, workingMs: number): number {
  return anchor.sim + (now - anchor.wall) * timeScaleOf(timeScale) - workingMs;
}

export function isJump(a: Point, b: Point, workingMs: number): boolean {
  if (a.phase === "unlocking" && b.phase === "idle") return true;
  const dt = b.sim - a.sim;
  const moved = Math.hypot(b.h - a.h, b.t - a.t);
  if (dt > 3 * workingMs && moved > 1) return true;
  if (Math.abs(b.h - a.h) > (Math.max(dt, 0) / 1000) * 2.5 + 0.5) return true;
  return false;
}

export interface DisplayPosition { h: number; t: number; locked: boolean; phase: string; index: number }

/** Position of the marker at sim time tDisp. Holds the newest point past the end (no extrapolation). */
export function positionAt(points: Point[], tDisp: number, workingMs: number): DisplayPosition | null {
  if (!points.length) return null;
  const at = (p: Point, index: number): DisplayPosition => ({ h: p.h, t: p.t, locked: p.locked, phase: p.phase, index });
  if (tDisp <= points[0].sim) return at(points[0], 0);
  const last = points.length - 1;
  if (tDisp >= points[last].sim) return at(points[last], last);
  let i = 0;
  while (i < last && points[i + 1].sim <= tDisp) i += 1;
  const a = points[i];
  const b = points[i + 1];
  if (tDisp === a.sim) return at(a, i);
  if (isJump(a, b, workingMs)) return at(a, i);
  const span = b.sim - a.sim;
  const f = span > 0 ? (tDisp - a.sim) / span : 1;
  // Edge samples are exact corners: linear interpolation between an edge and its
  // neighbours already passes exactly through it, so corners are never rounded.
  return { h: a.h + (b.h - a.h) * f, t: a.t + (b.t - a.t) * f, locked: a.locked, phase: a.phase, index: i };
}

/** Reduced motion: the marker steps to the newest sample at or before tDisp. */
export function steppedPosition(points: Point[], tDisp: number): DisplayPosition | null {
  if (!points.length) return null;
  let i = 0;
  while (i < points.length - 1 && points[i + 1].sim <= tDisp) i += 1;
  const p = points[i];
  return { h: p.h, t: p.t, locked: p.locked, phase: p.phase, index: i };
}

export interface TrailSegment {
  a: Point;
  b: Point;
  laden: boolean;
  opacity: number;
  lockChange: "lock" | "unlock" | null;
}

export function trailOpacity(ageMs: number): number {
  const age = Math.min(Math.max(ageMs, 0), WINDOW_MS);
  return 0.15 + 0.75 * (1 - age / WINDOW_MS);
}

export function trailSegments(points: Point[], latestSim: number, workingMs: number): TrailSegment[] {
  const out: TrailSegment[] = [];
  for (let i = 0; i + 1 < points.length; i += 1) {
    const a = points[i];
    const b = points[i + 1];
    if (isJump(a, b, workingMs)) continue;
    out.push({
      a, b,
      laden: b.locked,
      opacity: trailOpacity(latestSim - b.sim),
      lockChange: a.locked === b.locked ? null : (b.locked ? "lock" : "unlock"),
    });
  }
  return out;
}

/** Direction arrows from the change of position since the previous sample. */
export function directions(points: Point[]): { hoist: string; trolley: string } {
  if (points.length < 2) return { hoist: "", trolley: "" };
  const a = points[points.length - 2];
  const b = points[points.length - 1];
  const dh = b.h - a.h;
  const dt = b.t - a.t;
  return {
    hoist: Math.abs(dh) < 0.01 ? "" : dh > 0 ? "↑" : "↓",
    trolley: Math.abs(dt) < 0.01 ? "" : dt > 0 ? "→" : "←",
  };
}

/** Spreader has not moved across the last working cadence. */
export function unmovedForCadence(points: Point[], latestSim: number, workingMs: number): boolean {
  if (points.length < 2) return false;
  const recent = points.filter((p) => p.sim >= latestSim - workingMs);
  const before = points.filter((p) => p.sim < latestSim - workingMs);
  if (!before.length || !recent.length) return false;
  const ref = before[before.length - 1];
  return recent.every((p) => Math.abs(p.h - ref.h) < 0.01 && Math.abs(p.t - ref.t) < 0.01)
    && Math.abs(points[points.length - 1].h - ref.h) < 0.01;
}
