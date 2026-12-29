// SVG markup for the RTG bay cross-section drawn behind the trail (S5, plan §4).
// Slot grid from context.rows x context.tiers, target_slot highlighted, truck lane and truck.
// No occupancy is drawn (D-153 Q3 A). Inline styles keep the template CSS unchanged.
import type { Plot } from "./geometry";
import { fmt, refNum } from "./geometry";
import { isEvenBay, rowPitch, tierBottom, type RtgContext } from "./rtgContext";
import type { SpreaderReference } from "./types";

const esc = (v: unknown) => String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const n1 = (v: number) => String(Math.round(v * 10) / 10);
type Attrs = Array<string | number | null | undefined>;
function tag(name: string, attrs: Attrs, inner?: string) {
  let out = "<" + name;
  for (let i = 0; i < attrs.length; i += 2) {
    const v = attrs[i + 1];
    if (v !== null && v !== undefined) out += ` ${attrs[i]}="${typeof v === "number" ? n1(v) : esc(v)}"`;
  }
  return inner === undefined ? out + "/>" : `${out}>${inner}</${name}>`;
}
const title = (s: string) => tag("title", [], esc(s));
const text = (x: number, y: number, body: string, attrs: Attrs = []) =>
  tag("text", ["x", x, "y", y, "font-size", 8, "fill", "#4a5553", ...attrs], esc(body));

export interface BayViewMarkup {
  /** Drawn first, behind the trail. */
  back: string;
  /** Small notes under the plot for omitted parts ("say why", plan §3.4). */
  notes: string[];
}

const MISSING_TEXT: Record<string, string> = {
  no_bay: "Bay not known",
  no_active_leg: "No active leg: no target slot",
  target_slot_unreadable: "Target slot not readable",
  truck_state_unknown: "Truck state unknown",
};

export function rtgBayView(ctx: RtgContext, plot: Plot, ref: SpreaderReference, svgH: number): BayViewMarkup {
  const parts: string[] = [];
  const ground = refNum(ref, "yard_ground_m") ?? 0;
  const pitch = rowPitch(ctx);
  const halfW = (pitch * plot.scale) / 2;
  const yGround = plot.y(ground);
  const target = ctx.target_slot;

  // Truck lane: a band around the lane offset, from the ground up to the chassis deck when known.
  const laneX = plot.x(ctx.lane_offset_m);
  let chassis = refNum(ref, "tt_chassis_deck_m");
  let ladenTop = refNum(ref, "tt_laden_top_m");
  if (ladenTop !== null && ladenTop <= ground) ladenTop = null;
  if (chassis !== null && (chassis <= ground || (ladenTop !== null && chassis >= ladenTop))) chassis = null;
  const laneTop = chassis !== null ? plot.y(chassis) : plot.y(ground + pitch);
  parts.push(tag("rect", ["data-role", "rtg-truck-lane", "x", laneX - halfW, "y", laneTop, "width", halfW * 2,
    "height", Math.max(0, yGround - laneTop), "fill", "#8a9491", "fill-opacity", 0.14],
    title(`${ctx.lane_label} ${fmt(ctx.lane_offset_m)} m`)));
  parts.push(tag("line", ["data-role", "rtg-truck-lane-line", "x1", laneX, "x2", laneX, "y1", plot.yTop, "y2", yGround,
    "stroke", "#c3cbc9", "stroke-width", 0.6, "stroke-dasharray", "2 3"]));

  // Slot grid.
  const cells: string[] = [];
  ctx.rows.forEach((row) => {
    const cx = plot.x(row.offset_m);
    ctx.tiers.forEach((tier, ti) => {
      const top = plot.y(tier.top_m);
      const bottom = plot.y(tierBottom(ctx, ti, ground));
      const isTarget = !!target && target.row_label === row.label && target.tier === tier.tier;
      const tip = isTarget && target
        ? `Target slot ${target.code || `row ${row.label} tier ${tier.tier}`}${target.role ? ` (${target.role === "set_down" ? "set-down" : "pick"})` : ""}`
        : `Row ${row.label}, tier ${tier.tier}`;
      cells.push(tag("rect", ["data-role", "rtg-slot", "data-row", row.label, "data-tier", tier.tier,
        "data-target", isTarget ? "true" : null,
        "x", cx - halfW + 0.6, "y", top + 0.6, "width", Math.max(1, halfW * 2 - 1.2), "height", Math.max(1, bottom - top - 1.2),
        "fill", isTarget ? "#f2b632" : "#eef1f0", "fill-opacity", isTarget ? 0.75 : 0.9,
        "stroke", isTarget ? "#9a6a00" : "#b9c2bf", "stroke-width", isTarget ? 1.6 : 0.6], title(tip)));
    });
    cells.push(text(cx, svgH - 12, row.label, ["text-anchor", "middle", "data-role", "rtg-row-label"]));
  });
  parts.push(tag("g", ["data-role", "rtg-slot-grid", "data-rows", ctx.rows.length, "data-tiers", ctx.tiers.length], cells.join("")));

  // Tier tops, clearance and travel: same one-decimal labels as today's RTG guides.
  const right = plot.x0 + plot.plotW;
  const lines: string[] = [];
  const hline = (key: string, h: number, label: string, solid = false) => {
    const y = plot.y(h);
    lines.push(tag("g", ["data-guide", key],
      tag("line", ["x1", plot.x0, "x2", right, "y1", y, "y2", y, "stroke", solid ? "#5d6a67" : "#9aa5a2",
        "stroke-width", solid ? 1.2 : 0.7, "stroke-dasharray", solid ? null : "3 3"], title(key === "tt_laden_top_m" ? label : `${label.split(" ")[0]} ${fmt(h)} m`))
      + tag("text", ["class", "sp-label", "data-label", key, "x", right + 4, "y", y + 3], esc(label))));
  };
  hline("yard_ground_m", ground, `Ground ${fmt(ground)} m`, true);
  if (ladenTop !== null) hline("tt_laden_top_m", ladenTop, `TT box top ${fmt(ladenTop)} m`);
  ctx.tiers.forEach((t) => hline(`tier_${t.tier}`, t.top_m, `Tier ${t.tier} ${fmt(t.top_m)} m`));
  if (ctx.h_clear_m !== null) hline("h_clear_m", ctx.h_clear_m, `Clear ${fmt(ctx.h_clear_m)} m`);
  if (ctx.h_top_m !== null) hline("h_top_m", ctx.h_top_m, `Top ${fmt(ctx.h_top_m)} m`);
  parts.push(lines.join(""));

  // Truck in the lane.
  if (ctx.truck.present === true && chassis !== null) {
    const yChassis = plot.y(chassis);
    let inner = tag("rect", ["data-role", "rtg-truck-chassis", "x", laneX - halfW + 1, "y", yChassis, "width", Math.max(1, halfW * 2 - 2),
      "height", Math.max(1, yGround - yChassis), "fill", "#dfe3e2", "stroke", "#5d6a67", "stroke-width", 0.8]);
    if (ctx.truck.laden === true && ladenTop !== null) {
      inner += tag("rect", ["data-role", "rtg-truck-box", "x", laneX - halfW + 2, "y", plot.y(ladenTop), "width", Math.max(1, halfW * 2 - 4),
        "height", Math.max(1, yChassis - plot.y(ladenTop)), "fill", "#d9e6f2", "stroke", "#1f6fb2", "stroke-width", 0.8]);
    }
    const who = ctx.truck.che ? `Truck ${ctx.truck.che}` : "Truck";
    const load = ctx.truck.laden === true ? ", laden" : ctx.truck.laden === false ? ", empty chassis" : "";
    inner += title(who + load + " in the truck lane");
    if (ctx.truck.che) inner += text(laneX, yGround - 2, ctx.truck.che, ["text-anchor", "middle", "data-role", "rtg-truck-label"]);
    parts.push(tag("g", ["data-role", "rtg-truck", "data-laden", ctx.truck.laden === null ? "unknown" : String(ctx.truck.laden)], inner));
  }

  // Bay caption: one bay, under its (possibly even) label.
  if (ctx.bay_label !== null) {
    const even = isEvenBay(ctx);
    const caption = `Bay ${ctx.bay_label}` + (even ? ` (40 ft: ${ctx.bay_span_labels.join(" + ")})` : "");
    parts.push(tag("text", ["data-role", "rtg-bay-caption", "data-even-bay", even ? "true" : null, "x", plot.x0, "y", plot.yTop - 2,
      "font-size", 8, "fill", "#4a5553"], esc(caption) + title(even ? `One 40 ft bay covering 20 ft cells ${ctx.bay_span_labels.join(" and ")}` : `Bay ${ctx.bay_label}`)));
  }

  const notes: string[] = [];
  for (const m of ctx.missing) if (MISSING_TEXT[m] && !notes.includes(MISSING_TEXT[m])) notes.push(MISSING_TEXT[m]);
  return { back: tag("g", ["data-role", "rtg-bay-view"], parts.join("")), notes };
}
