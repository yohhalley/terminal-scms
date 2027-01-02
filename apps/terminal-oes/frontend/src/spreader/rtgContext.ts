// RTG bay cross-section context from GET /equipment/<id>/spreader.json
// (BE contract "BE-rtg-spreader-context-contract-2026-12-27", S3 -> S5).
// Parsing is defensive: anything that does not match the contract shape yields null,
// and the widget then keeps today's RTG guides.

export interface RtgContextRow { label: string; offset_m: number }
export interface RtgContextTier { tier: number; top_m: number }

export interface RtgTargetSlot {
  code: string;
  bay_label: string;
  row_label: string;
  tier: number;
  row_offset_m: number;
  top_m: number;
  role: "set_down" | "pick" | null;
}

export interface RtgTruck {
  present: boolean | null;
  che: string | null;
  laden: boolean | null;
  /** Served by the backend; never derived from present or laden. */
  wait_state: "waiting_for_crane" | null;
}

export interface RtgContext {
  block: string | null;
  bay_label: string | null;
  bay_span_labels: string[];
  max_rows: number | null;
  max_tier: number | null;
  rows: RtgContextRow[];
  tiers: RtgContextTier[];
  h_clear_m: number | null;
  h_top_m: number | null;
  lane_offset_m: number;
  lane_label: string;
  target_slot: RtgTargetSlot | null;
  truck: RtgTruck;
  missing: string[];
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const fin = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const str = (v: unknown): v is string => typeof v === "string";
const strOrNull = (v: unknown): string | null => (str(v) ? v : null);
const boolOrNull = (v: unknown): boolean | null => (typeof v === "boolean" ? v : null);

/**
 * The RTG context of a payload, or null when the bay view must not be drawn:
 * QC, context absent or null, a non-"rtg" kind, or a grid without usable rows/tiers.
 */
export function rtgContextOf(payload: { kind: string; context?: unknown }): RtgContext | null {
  if (payload.kind !== "RTG") return null;
  const c = payload.context;
  if (!isObj(c) || c.kind !== "rtg") return null;
  if (!Array.isArray(c.rows) || !Array.isArray(c.tiers)) return null;
  const rows: RtgContextRow[] = [];
  // Lane-side order as served; never re-ordered here (plan §3.3).
  for (const r of c.rows) if (isObj(r) && str(r.label) && fin(r.offset_m)) rows.push({ label: r.label, offset_m: r.offset_m });
  const tiers: RtgContextTier[] = [];
  for (const t of c.tiers) if (isObj(t) && fin(t.tier) && fin(t.top_m)) tiers.push({ tier: t.tier, top_m: t.top_m });
  if (!rows.length || !tiers.length || rows.length !== c.rows.length || tiers.length !== c.tiers.length) return null;
  tiers.sort((a, b) => a.tier - b.tier);
  // Rows must be distinct; tiers must be the consecutive stack 1..n with strictly rising tops.
  if (new Set(rows.map((r) => r.label)).size !== rows.length) return null;
  if (new Set(rows.map((r) => r.offset_m)).size !== rows.length) return null;
  for (let i = 0; i < tiers.length; i += 1) {
    if (tiers[i].tier !== i + 1) return null;
    if (i > 0 && tiers[i].top_m <= tiers[i - 1].top_m) return null;
  }

  let target: RtgTargetSlot | null = null;
  const t = c.target_slot;
  if (isObj(t) && str(t.row_label) && fin(t.tier) && fin(t.row_offset_m) && fin(t.top_m)) {
    target = {
      code: str(t.code) ? t.code : "",
      bay_label: str(t.bay_label) ? t.bay_label : "",
      row_label: t.row_label,
      tier: t.tier,
      row_offset_m: t.row_offset_m,
      top_m: t.top_m,
      role: t.role === "set_down" || t.role === "pick" ? t.role : null,
    };
  }
  const lane = isObj(c.truck_lane) ? c.truck_lane : {};
  const truck = isObj(c.truck) ? c.truck : {};
  return {
    block: strOrNull(c.block),
    bay_label: strOrNull(c.bay_label),
    bay_span_labels: Array.isArray(c.bay_span_labels) ? c.bay_span_labels.filter(str) : [],
    max_rows: fin(c.max_rows) ? c.max_rows : null,
    max_tier: fin(c.max_tier) ? c.max_tier : null,
    rows,
    tiers,
    h_clear_m: fin(c.h_clear_m) ? c.h_clear_m : null,
    h_top_m: fin(c.h_top_m) ? c.h_top_m : null,
    lane_offset_m: fin(lane.offset_m) ? lane.offset_m : 0,
    lane_label: str(lane.label) && lane.label ? lane.label : "truck lane",
    target_slot: target,
    truck: {
      present: boolOrNull(truck.present), che: strOrNull(truck.che), laden: boolOrNull(truck.laden),
      wait_state: truck.wait_state === "waiting_for_crane" ? "waiting_for_crane" : null,
    },
    missing: Array.isArray(c.missing) ? c.missing.filter(str) : [],
  };
}

/** An even (40 ft) bay covers two 20 ft cells and is drawn as one bay under its even label. */
export const isEvenBay = (ctx: RtgContext): boolean => ctx.bay_span_labels.length > 1;

/** Row pitch in metres from neighbouring row offsets (fallback when there is one row). */
export function rowPitch(ctx: RtgContext): number {
  const gaps: number[] = [];
  for (let i = 1; i < ctx.rows.length; i += 1) {
    const d = Math.abs(ctx.rows[i].offset_m - ctx.rows[i - 1].offset_m);
    if (d > 0) gaps.push(d);
  }
  if (gaps.length) return Math.min(...gaps);
  const d = Math.abs(ctx.rows[0].offset_m - ctx.lane_offset_m);
  return d > 0 ? d * 0.7 : 2.8;
}

/** Bottom of a tier: the previous tier's top, or the ground for tier 1. */
export function tierBottom(ctx: RtgContext, index: number, ground: number): number {
  return index > 0 ? ctx.tiers[index - 1].top_m : ground;
}
