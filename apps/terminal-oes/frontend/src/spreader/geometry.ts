// Equal-scale side-profile mapping and neutral reference guides (spec §3).
// Every guide value comes from the API `reference`; a missing guide is not drawn.
import type { SpreaderKind, SpreaderReference, SpreaderSample } from "./types";

export const SVG_W = 340;
export const SVG_H = 240;
const M = { left: 10, right: 92, top: 10, bottom: 24 };

export interface Ranges {
  xMin: number;
  xMax: number;
  hMin: number;
  hMax: number;
}

export interface Plot {
  scale: number;
  x0: number;
  yTop: number;
  plotW: number;
  plotH: number;
  ranges: Ranges;
  x(trolley: number): number;
  y(height: number): number;
}

export function refNum(ref: SpreaderReference, key: string): number | null {
  const v = ref[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function refList(ref: SpreaderReference, key: string): number[] {
  const v = ref[key];
  return Array.isArray(v) ? v.filter((n) => typeof n === "number" && Number.isFinite(n)) : [];
}

export function refText(ref: SpreaderReference, key: string): string | null {
  const v = ref[key];
  return typeof v === "string" && v ? v : null;
}

const finite = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);

/** Axis ranges from reference and the samples; null when the reference lacks the anchors. */
export function computeRanges(kind: SpreaderKind, ref: SpreaderReference, samples: SpreaderSample[]): Ranges | null {
  const home = refNum(ref, "trolley_home_m");
  const far = kind === "QC" ? refNum(ref, "trolley_default_m") : refNum(ref, "trolley_max_m");
  if (home === null || far === null) return null;
  let xMax = Math.max(home, far);
  let xMin = Math.min(home, far);
  const heights: number[] = [];
  for (const s of samples) {
    if (finite(s.trolley_offset_m)) {
      xMax = Math.max(xMax, s.trolley_offset_m);
      xMin = Math.min(xMin, s.trolley_offset_m);
    }
    if (finite(s.hoist_height_m)) heights.push(s.hoist_height_m);
  }
  let hMin: number;
  let hMax: number;
  if (kind === "QC") {
    const deckTop = refNum(ref, "h_top_deck_m");
    if (deckTop === null) return null;
    hMin = heights.length ? Math.min(0, Math.min(...heights) - 1) : 0;
    hMax = heights.length ? Math.max(deckTop, Math.max(...heights) + 1) : deckTop;
  } else {
    const ground = refNum(ref, "yard_ground_m");
    const top = refNum(ref, "h_top_m");
    if (ground === null || top === null) return null;
    hMin = ground;
    hMax = heights.length ? Math.max(top, Math.max(...heights) + 0.5) : top;
  }
  if (xMax - xMin <= 0 || hMax - hMin <= 0) return null;
  return { xMin, xMax, hMin, hMax };
}

/** Ranges only grow while a crane stays selected. */
export function growRanges(prev: Ranges | null, next: Ranges | null): Ranges | null {
  if (!prev) return next;
  if (!next) return prev;
  return {
    xMin: Math.min(prev.xMin, next.xMin),
    xMax: Math.max(prev.xMax, next.xMax),
    hMin: Math.min(prev.hMin, next.hMin),
    hMax: Math.max(prev.hMax, next.hMax),
  };
}

export function makePlot(ranges: Ranges): Plot {
  const availW = SVG_W - M.left - M.right;
  const availH = SVG_H - M.top - M.bottom;
  const scale = Math.min(availW / (ranges.xMax - ranges.xMin), availH / (ranges.hMax - ranges.hMin));
  const plotW = (ranges.xMax - ranges.xMin) * scale;
  const plotH = (ranges.hMax - ranges.hMin) * scale;
  const x0 = M.left + (availW - plotW) / 2;
  const yTop = M.top + (availH - plotH) / 2;
  return {
    scale, x0, yTop, plotW, plotH, ranges,
    x: (t) => x0 + (t - ranges.xMin) * scale,
    y: (h) => yTop + (ranges.hMax - h) * scale,
  };
}

export type DeckMode = "below" | "above";

/**
 * Below deck when any sample of the current move (since the last `idle`, or in the
 * window) is below the coaming or negative. No samples: above deck.
 */
export function deckMode(samples: SpreaderSample[], ref: SpreaderReference): DeckMode {
  const coaming = refNum(ref, "hatch_coaming_top_m");
  if (coaming === null || !samples.length) return "above";
  let start = 0;
  for (let i = samples.length - 1; i >= 0; i -= 1) {
    if (samples[i].phase === "idle") { start = i; break; }
  }
  for (let i = start; i < samples.length; i += 1) {
    const h = samples[i].hoist_height_m;
    if (finite(h) && (h < coaming || h < 0)) return "below";
  }
  return "above";
}

export interface Guide {
  key: string;
  axis: "h" | "v";
  value: number;
  /** Permanent label text, or null when the guide is subtle with a tooltip only. */
  label: string | null;
  title: string;
  solid?: boolean;
  subtle?: boolean;
}

export const fmt = (n: number): string => String(Math.round(n * 10) / 10);

type Row = [key: string, name: string, label: string | null, flags?: number];

export function guidesFor(kind: SpreaderKind, ref: SpreaderReference, mode: DeckMode): Guide[] {
  const out: Guide[] = [];
  const add = (axis: "h" | "v", key: string, value: number | null, name: string, label: string | null, flags = 0) => {
    if (value === null) return;
    out.push({ key, axis, value, label, title: `${name} ${fmt(value)} m`, solid: !!(flags & 1), subtle: !!(flags & 2) });
  };
  const homeLabel = refText(ref, "trolley_home_label") || "lane";
  if (kind === "QC") {
    const below = mode === "below";
    const rows: Row[] = [
      ["quay_datum_m", "Quay", "Quay", 1], ["tt_chassis_deck_m", "TT chassis deck", "TT deck"], ["tt_laden_top_m", "Top of the container on the truck", null, 2],
      ["deck_top_m", "Deck top", null, 2], ["hatch_coaming_top_m", "Hatch coaming top", "Coaming"],
      ["deck_tier1_top_m", "Deck tier 1 top", null, 2],
      ["h_clear_baseline_m", "Below-deck clearance", null, below ? 0 : 2], ["h_top_baseline_m", "Below-deck travel", null, below ? 0 : 2],
      ["h_clear_deck_m", "Above-deck clearance", null, below ? 2 : 0], ["h_top_deck_m", "Above-deck travel", null, below ? 2 : 0],
    ];
    for (const [key, name, label, flags] of rows) {
      const v = refNum(ref, key);
      add("h", key, v, name, label && v !== null ? `${label} ${fmt(v)} m` : null, flags);
    }
    // Current move's clearance/travel pair gets one combined label (SME §3).
    const ck = below ? "h_clear_baseline_m" : "h_clear_deck_m";
    const tk = below ? "h_top_baseline_m" : "h_top_deck_m";
    const c = refNum(ref, ck);
    const t = refNum(ref, tk);
    const target = out.find((g) => g.key === (t !== null ? tk : ck));
    if (target && (c !== null || t !== null)) target.label = c !== null && t !== null ? `${fmt(c)} / ${fmt(t)} m` : `${fmt((t ?? c) as number)} m`;
    add("v", "trolley_home_m", refNum(ref, "trolley_home_m"), homeLabel, null);
    add("v", "trolley_default_m", refNum(ref, "trolley_default_m"), refText(ref, "trolley_far_label") || "far", null);
  } else {
    const rows: Row[] = [
      ["yard_ground_m", "Yard ground", "Ground", 1], ["tt_chassis_deck_m", "TT chassis deck", "TT deck"], ["tt_laden_top_m", "TT laden top", "TT box top"],
      ["h_clear_m", "Clearance", "Clear"], ["h_top_m", "Travel / parked", "Top"],
    ];
    for (const [key, name, label, flags] of rows) {
      const v = refNum(ref, key);
      add("h", key, v, name, v !== null ? `${label} ${fmt(v)} m` : null, flags);
    }
    const ladenGuide = out.find((g) => g.key === "tt_laden_top_m");
    if (ladenGuide) ladenGuide.title = `TT box top ${fmt(ladenGuide.value)} m (reference truck)`;
    refList(ref, "tier_tops_m").forEach((v, i) => add("h", `tier_${i + 1}`, v, `Tier ${i + 1} top`, `Tier ${i + 1} ${fmt(v)} m`));
    add("v", "trolley_home_m", refNum(ref, "trolley_home_m"), homeLabel, null);
    refList(ref, "row_offsets_m").forEach((v, i) => add("v", `row_${i + 1}`, v, `Row ${i + 1}`, `R${i + 1}`));
  }
  return out;
}

/** Reference truck in the lane: chassis from the ground to the deck, box from the deck to laden top. */
export function truckShapes(kind: SpreaderKind, ref: SpreaderReference, plot: Plot, outline = false): string {
  const base = refNum(ref, kind === "QC" ? "quay_datum_m" : "yard_ground_m");
  const deck = refNum(ref, "tt_chassis_deck_m");
  const top = refNum(ref, "tt_laden_top_m");
  const lane = refNum(ref, "trolley_home_m");
  if (deck === null || lane === null) return "";
  const width = Math.min(24, plot.plotW);
  const x = Math.max(plot.x0, Math.min(plot.x(lane) - width / 2, plot.x0 + plot.plotW - width));
  const n = (v: number) => String(Math.round(v * 10) / 10);
  const rect = (role: string, lower: number, upper: number, fill: string, stroke: string, name: string) => {
    if (upper <= lower) return "";
    const y = Math.round(plot.y(upper) * 10) / 10;
    const bottom = Math.round(plot.y(lower) * 10) / 10;
    const style = outline
      ? '" fill="none" stroke="' + stroke + '" stroke-opacity="0.55" stroke-dasharray="3 2'
      : '" fill="' + fill + '" fill-opacity="0.35" stroke="' + stroke;
    return '<rect data-role="' + role + '" x="' + n(x) + '" y="' + n(y) + '" width="' + n(width)
      + '" height="' + n(bottom - y) + style
      + '"><title>' + name + " " + fmt(lower) + "–" + fmt(upper) + " m</title></rect>";
  };
  let out = "";
  if (base !== null) out += rect("tt-chassis", base, deck, "#8a9491", "#4a5553", "TT chassis");
  if (top !== null) out += rect("tt-box", deck, top, "#1f6fb2", "#1f4e79", "TT box");
  return out;
}
