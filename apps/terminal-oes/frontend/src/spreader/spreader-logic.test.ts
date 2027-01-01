import { describe, expect, it } from "vitest";
import { applyPayload, isReset, prune, sinceOf } from "./buffer";
import { caveatFor, headerChips, waitChipText } from "./chips";
import { computeRanges, deckMode, growRanges, truckShapes, guidesFor, makePlot, SVG_H, SVG_W } from "./geometry";
import { displayTime, isJump, positionAt, steppedPosition, timeScaleOf, toPoints, trailOpacity, trailSegments, unmovedForCadence } from "./motion";
import { isSpreaderPayload, isSpreaderType, type SpreaderPayload, type SpreaderReference, type SpreaderSample } from "./types";

export const QC_REF = {
  quay_datum_m: 0.0, tt_chassis_deck_m: 1.51, tt_laden_top_m: 4.1, container_height_m: 2.59, hatch_coaming_top_m: 16.0,
  deck_top_m: 15.51, deck_tier1_top_m: 18.1, h_clear_baseline_m: 17.5, h_top_baseline_m: 19.5,
  h_clear_deck_m: 19.6, h_top_deck_m: 21.6, trolley_home_m: 0.0, trolley_home_label: "quay lane",
  trolley_default_m: 45.0, trolley_far_label: "seaside",
};
export const RTG_REF = {
  yard_ground_m: 0.0, tt_chassis_deck_m: 1.51, tt_laden_top_m: 4.1, container_height_m: 2.59, tier_tops_m: [2.59, 5.18, 7.77],
  max_tier_height_m: 7.77, row_offsets_m: [4.0, 6.8, 9.6, 12.4], h_clear_m: 8.77, h_top_m: 10.27,
  trolley_home_m: 0.0, trolley_home_label: "truck lane", trolley_max_m: 12.4, trolley_far_label: "rows 1..4",
};

export function sample(sim: number, h: number, t: number, extra: Partial<SpreaderSample> = {}): SpreaderSample {
  return { sim_time_ms: sim, hoist_height_m: h, trolley_offset_m: t, twistlock_locked: false, phase: "traverse", edge: false, ...extra };
}

export function payload(overrides: Partial<SpreaderPayload> = {}): SpreaderPayload {
  return {
    equipment_id: 7, code: "QC01", kind: "QC", contract_version: "tcl-002.7",
    latest: {
      sim_time_ms: 10000, received_at: "2026-12-25T08:00:00Z", hoist_height_m: 10, trolley_offset_m: 5,
      hoist_speed_mps: 0.5, trolley_speed_mps: 1, twistlock_locked: false, phase: "traverse", working: true, edge: false,
    },
    samples: [sample(8000, 8, 4), sample(10000, 10, 5)],
    chips: {
      spreader_size_ft: null, container_number: null, wait_cause_che: null, waiting_for: null, block: null, bay: null,
      gantrying: false, freshness: { stale: false, connected: true, last_seen: "2026-12-25T08:00:00Z" },
      energy_source: null, representative: true,
    },
    reference: QC_REF,
    cadence: { working_ms: 2000, idle_ms: 20000, edge_publish: true, time_scale: 1 },
    ...overrides,
  };
}

describe("kind check (Q1)", () => {
  it("treats QC, STS and RTG as spreader equipment and nothing else", () => {
    for (const t of ["QC", "STS", "RTG", "qc"]) expect(isSpreaderType(t)).toBe(true);
    for (const t of ["TT", "CHE", "", null, undefined, "RMG"]) expect(isSpreaderType(t)).toBe(false);
  });
});

describe("payload validation", () => {
  it("accepts the live shape and rejects malformed bodies", () => {
    expect(isSpreaderPayload(payload())).toBe(true);
    expect(isSpreaderPayload({ ...payload(), kind: "TT" })).toBe(false);
    expect(isSpreaderPayload({ ...payload(), samples: [{ sim_time_ms: "x" }] })).toBe(false);
    expect(isSpreaderPayload(null)).toBe(false);
  });
});

describe("coordinate mapping", () => {
  it("QC: datum 0, negatives below it, upward is up, equal scale", () => {
    const ranges = computeRanges("QC", QC_REF, [sample(0, -3, 20), sample(1, 12, 30)])!;
    expect(ranges.hMin).toBe(-4);
    expect(ranges.hMax).toBe(21.6);
    expect(ranges.xMin).toBe(0);
    expect(ranges.xMax).toBe(45);
    const plot = makePlot(ranges);
    expect(plot.y(0)).toBeGreaterThan(plot.y(10));
    expect(plot.y(-3)).toBeGreaterThan(plot.y(0));
    const pxPerMX = (plot.x(10) - plot.x(0)) / 10;
    const pxPerMH = (plot.y(0) - plot.y(10)) / 10;
    expect(pxPerMX).toBeCloseTo(pxPerMH, 6);
  });

  it("extends ranges for samples beyond the reference and only grows", () => {
    const a = computeRanges("QC", QC_REF, [sample(0, 25, 50)])!;
    expect(a.xMax).toBe(50);
    expect(a.hMax).toBe(26);
    const b = computeRanges("QC", QC_REF, [])!;
    expect(growRanges(a, b)).toEqual(a);
  });

  it("RTG ranges from yard ground to h_top", () => {
    const r = computeRanges("RTG", RTG_REF, [])!;
    expect(r).toEqual({ xMin: 0, xMax: 12.4, hMin: 0, hMax: 10.27 });
  });

  it("draws no guide and no range when the reference lacks it (no FE fallback constants)", () => {
    const ref: SpreaderReference = { ...QC_REF };
    delete ref.h_clear_deck_m;
    delete ref.tt_chassis_deck_m;
    delete ref.tt_laden_top_m;
    const guides = guidesFor("QC", ref, "above");
    expect(guides.find((g) => g.key === "h_clear_deck_m")).toBeUndefined();
    expect(guides.find((g) => g.key === "tt_chassis_deck_m")).toBeUndefined();
    expect(guides.find((g) => g.key === "tt_laden_top_m")).toBeUndefined();
    expect(computeRanges("QC", { trolley_home_m: 0 }, [])).toBeNull();
  });
});

describe("QC guide labels (SME §3)", () => {
  const labels = (mode: "below" | "above") => guidesFor("QC", QC_REF, mode).filter((g) => g.label).map((g) => g.label);
  it("below-deck move labels only Quay, TT, Coaming and 17.5 / 19.5", () => {
    expect(labels("below").sort()).toEqual(["17.5 / 19.5 m", "Coaming 16 m", "Quay 0 m", "TT deck 1.5 m"].sort());
    const subtle = guidesFor("QC", QC_REF, "below").filter((g) => g.subtle).map((g) => g.key);
    expect(subtle).toEqual(expect.arrayContaining(["deck_top_m", "deck_tier1_top_m", "h_clear_deck_m", "h_top_deck_m"]));
  });
  it("above-deck move labels only Quay, TT, Coaming and 19.6 / 21.6", () => {
    expect(labels("above").sort()).toEqual(["19.6 / 21.6 m", "Coaming 16 m", "Quay 0 m", "TT deck 1.5 m"].sort());
  });
  it("detects the current move: below coaming or negative since last idle; no samples = above", () => {
    expect(deckMode([], QC_REF)).toBe("above");
    expect(deckMode([sample(0, 18, 1), sample(1, 19, 2)], QC_REF)).toBe("above");
    expect(deckMode([sample(0, 18, 1), sample(1, 12, 2)], QC_REF)).toBe("below");
    expect(deckMode([sample(0, 18, 1), sample(1, -2, 2)], QC_REF)).toBe("below");
    // earlier move below deck, then idle, then an above-deck move
    expect(deckMode([sample(0, 5, 1), sample(1, 20, 2, { phase: "idle" }), sample(2, 19, 3)], QC_REF)).toBe("above");
  });
  it("RTG keeps labels on all its guides", () => {
    const g = guidesFor("RTG", RTG_REF, "above");
    const hs = g.filter((x) => x.axis === "h");
    expect(hs.every((x) => x.label)).toBe(true);
    expect(hs.map((x) => x.value).sort((a, b) => a - b)).toEqual([0, 1.51, 2.59, 4.1, 5.18, 7.77, 8.77, 10.27]);
    expect(g.filter((x) => x.axis === "v").map((x) => x.value)).toEqual([0, 4, 6.8, 9.6, 12.4]);
  });
});

describe("trail", () => {
  it("splits laden/empty by the end sample twistlock and marks lock/unlock", () => {
    const pts = toPoints([
      sample(0, 5, 0), sample(2000, 6, 1), sample(4000, 7, 2, { twistlock_locked: true }),
      sample(6000, 8, 3, { twistlock_locked: true }), sample(8000, 9, 4),
    ]);
    const segs = trailSegments(pts, 8000, 2000);
    expect(segs.map((s) => s.laden)).toEqual([false, true, true, false]);
    expect(segs.map((s) => s.lockChange)).toEqual([null, "lock", null, "unlock"]);
  });
  it("fades by sim age over 120 s", () => {
    expect(trailOpacity(0)).toBeCloseTo(0.9);
    expect(trailOpacity(60000)).toBeCloseTo(0.525);
    expect(trailOpacity(120000)).toBeCloseTo(0.15);
    expect(trailOpacity(200000)).toBeCloseTo(0.15);
  });
  it("breaks the trail at abrupt jumps", () => {
    const pts = toPoints([sample(0, 5, 0, { phase: "unlocking" }), sample(2000, 21.6, 0, { phase: "idle" }), sample(4000, 21.6, 1, { phase: "idle" })]);
    expect(trailSegments(pts, 4000, 2000)).toHaveLength(1);
  });
});

describe("display clock and interpolation", () => {
  const pts = toPoints([sample(0, 0, 0), sample(4000, 4, 4, { edge: true }), sample(8000, 4, 8)]);
  it("uses cadence.time_scale directly, lagging one working cadence", () => {
    expect(displayTime({ sim: 10000, wall: 1000 }, 2000, 1, 2000)).toBe(9000);
    expect(displayTime({ sim: 10000, wall: 1000 }, 2000, 2, 2000)).toBe(10000);
    expect(displayTime({ sim: 10000, wall: 1000 }, 2000, null, 2000)).toBe(9000);
    expect(displayTime({ sim: 10000, wall: 1000 }, 2000, 0, 2000)).toBe(9000);
    expect(timeScaleOf(-1)).toBe(1);
    expect(timeScaleOf(Number.NaN)).toBe(1);
  });
  it("interpolates the mid-point, snaps onto edges and holds past the newest", () => {
    const mid = positionAt(pts, 2000, 2000)!;
    expect(mid.h).toBeCloseTo(2);
    expect(mid.t).toBeCloseTo(2);
    const edge = positionAt(pts, 4000, 2000)!;
    expect(edge.h).toBe(4);
    expect(edge.t).toBe(4);
    const after = positionAt(pts, 6000, 2000)!;
    expect(after.h).toBe(4);
    expect(after.t).toBe(6);
    const past = positionAt(pts, 99999, 2000)!;
    expect(past.t).toBe(8);
  });
  it("jump guard: unlocking→idle, telemetry gap, hoist faster than 2.5 m/s", () => {
    const a = toPoints([sample(0, 5, 0, { phase: "unlocking" })])[0];
    expect(isJump(a, toPoints([sample(2000, 6, 0, { phase: "idle" })])[0], 2000)).toBe(true);
    const b = toPoints([sample(0, 5, 0)])[0];
    expect(isJump(b, toPoints([sample(8000, 9, 0)])[0], 2000)).toBe(true);
    expect(isJump(b, toPoints([sample(2000, 12, 0)])[0], 2000)).toBe(true);
    expect(isJump(b, toPoints([sample(2000, 8, 0)])[0], 2000)).toBe(false);
    const jump = toPoints([sample(0, 5, 0, { phase: "unlocking" }), sample(2000, 21.6, 0, { phase: "idle" })]);
    expect(positionAt(jump, 1000, 2000)!.h).toBe(5);
    expect(positionAt(jump, 2000, 2000)!.h).toBe(21.6);
  });
  it("reduced motion steps to samples", () => {
    expect(steppedPosition(pts, 3000)!.h).toBe(0);
    expect(steppedPosition(pts, 4000)!.h).toBe(4);
  });
});

describe("buffer", () => {
  it("full load replaces, incremental merges by sim_time_ms, prunes 120 s and 300 rows", () => {
    const full = applyPayload(null, payload(), false);
    expect(full.samples.map((s) => s.sim_time_ms)).toEqual([8000, 10000]);
    expect(sinceOf(full)).toBe(10000);
    const inc = applyPayload(full, payload({
      samples: [sample(10000, 11, 5), sample(12000, 12, 6)],
      latest: { ...payload().latest!, sim_time_ms: 12000 },
    }), true);
    expect(inc.samples.map((s) => s.sim_time_ms)).toEqual([8000, 10000, 12000]);
    expect(inc.samples[1].hoist_height_m).toBe(11);
    const many = Array.from({ length: 320 }, (_, i) => sample(i * 10, 1, 1));
    expect(prune(many, 3190)).toHaveLength(300);
    expect(prune([sample(0, 1, 1), sample(130000, 1, 1)], 130000).map((s) => s.sim_time_ms)).toEqual([130000]);
  });
  it("detects backwards sim time, equipment or contract change", () => {
    const held = applyPayload(null, payload(), false);
    expect(isReset(held, payload({ latest: { ...payload().latest!, sim_time_ms: 500 }, samples: [] }), true)).toBe(true);
    expect(isReset(held, payload({ latest: { ...payload().latest!, sim_time_ms: 11000 }, samples: [] }), true)).toBe(false);
    expect(isReset(held, payload({ equipment_id: 8 }), true)).toBe(true);
    expect(isReset(held, payload({ contract_version: "other" }), false)).toBe(true);
  });
});

describe("chips", () => {
  const chipsOf = (p: SpreaderPayload, paused = false) => headerChips(p.kind, p.chips, p.latest, paused);
  it("spreader_size_ft null shows — and never 20/40", () => {
    const size = chipsOf(payload()).find((c) => c.key === "size")!;
    expect(size.text).toBe("—");
    const p = payload();
    p.chips.spreader_size_ft = 40;
    expect(chipsOf(p).find((c) => c.key === "size")!.text).toBe("40 ft");
  });
  it("wait chip variants", () => {
    const p = payload();
    expect(waitChipText({ ...p.chips, wait_cause_che: "TT02", waiting_for: "TT" }, p.latest, false)).toBe("Waiting for TT02");
    for (const w of ["TT", "handoff", "dispatch"]) expect(waitChipText({ ...p.chips, waiting_for: w }, p.latest, false)).toBe(`Waiting for ${w}`);
    expect(waitChipText({ ...p.chips, waiting_for: "bogus" }, p.latest, false)).toBeNull();
    expect(waitChipText(p.chips, p.latest, true)).toBe("Unattributed");
    expect(waitChipText(p.chips, { ...p.latest!, working: false }, true)).toBeNull();
    expect(waitChipText(p.chips, p.latest, false)).toBeNull();
  });
  it("unmoved across the last working cadence", () => {
    const still = toPoints([sample(0, 5, 1), sample(2000, 5, 1), sample(4000, 5, 1)]);
    expect(unmovedForCadence(still, 4000, 2000)).toBe(true);
    const moving = toPoints([sample(0, 5, 1), sample(2000, 6, 1), sample(4000, 7, 1)]);
    expect(unmovedForCadence(moving, 4000, 2000)).toBe(false);
  });
  it("RTG block/bay keeps zero padding and gantrying", () => {
    const p = payload({ kind: "RTG", reference: RTG_REF });
    p.chips.block = "B1";
    p.chips.bay = "01";
    expect(chipsOf(p).find((c) => c.key === "gantry")!.text).toBe("Block B1 · Bay 01");
    p.chips.gantrying = true;
    expect(chipsOf(p).find((c) => c.key === "gantry")!.text).toBe("Block B1 · Bay 01 · gantrying");
    p.chips.block = null;
    p.chips.bay = null;
    p.chips.gantrying = false;
    expect(chipsOf(p).find((c) => c.key === "gantry")!.text).toBe("Block — · Bay —");
    expect(chipsOf(payload()).find((c) => c.key === "gantry")).toBeUndefined();
  });
  it("freshness and caveat", () => {
    const p = payload();
    expect(chipsOf(p).find((c) => c.key === "freshness")!.text).toBe("Live");
    expect(chipsOf(payload({ chips: { ...p.chips, freshness: { ...p.chips.freshness, stale: true } } })).find((c) => c.key === "freshness")!.text).toBe("Stale");
    expect(chipsOf(payload({ chips: { ...p.chips, freshness: { ...p.chips.freshness, connected: false } } })).find((c) => c.key === "freshness")!.text).toBe("Disconnected");
    expect(caveatFor(false)!.badge).toBe("Fast mode — not representative");
    expect(caveatFor(null)!.badge).toBe("Timing profile unknown");
    expect(caveatFor(true)).toBeNull();
  });
});

describe("QA #197 n-1 mutation gaps (logic)", () => {
  it("M01: interpolates off the mid-point (quarter and three-quarter points)", () => {
    // Uneven spans and asymmetric values so an inverted fraction (b.sim - tDisp) / span differs.
    const pts = toPoints([sample(0, 0, 10), sample(4000, 8, 2), sample(10000, 2, 14)]);
    const q = positionAt(pts, 1000, 2000)!; // 1/4 of the first span
    expect(q.h).toBeCloseTo(2, 6);
    expect(q.t).toBeCloseTo(8, 6);
    const tq = positionAt(pts, 3000, 2000)!; // 3/4 of the first span
    expect(tq.h).toBeCloseTo(6, 6);
    expect(tq.t).toBeCloseTo(4, 6);
    const q2 = positionAt(pts, 5500, 2000)!; // 1/4 of the second span (6000 ms)
    expect(q2.h).toBeCloseTo(6.5, 6);
    expect(q2.t).toBeCloseTo(5, 6);
    const tq2 = positionAt(pts, 8500, 2000)!; // 3/4 of the second span
    expect(tq2.h).toBeCloseTo(3.5, 6);
    expect(tq2.t).toBeCloseTo(11, 6);
  });

  it("M21: equal-scale plot fits inside the SVG plot area for wide and tall domains", () => {
    // Plot area from the component margins: left 10, right 92, top 10, bottom 24.
    const left = 10, right = SVG_W - 92, top = 10, bottom = SVG_H - 24;
    const cases: Array<[string, ReturnType<typeof computeRanges>]> = [
      ["QC wide", computeRanges("QC", QC_REF, [sample(0, -3, 20), sample(1, 12, 30)])],
      ["QC tall", computeRanges("QC", QC_REF, [sample(0, -30, 1), sample(1, 40, 2)])],
      ["QC empty", computeRanges("QC", QC_REF, [])],
      ["RTG", computeRanges("RTG", RTG_REF, [])],
      ["RTG tall", computeRanges("RTG", RTG_REF, [sample(0, 60, 1)])],
      ["RTG wide", computeRanges("RTG", RTG_REF, [sample(0, 1, 80)])],
    ];
    for (const [name, ranges] of cases) {
      expect(ranges, name).not.toBeNull();
      const r = ranges!;
      const plot = makePlot(r);
      const xs = [plot.x(r.xMin), plot.x(r.xMax)];
      const ys = [plot.y(r.hMin), plot.y(r.hMax)];
      for (const x of xs) {
        expect(x, `${name} x`).toBeGreaterThanOrEqual(left - 1e-6);
        expect(x, `${name} x`).toBeLessThanOrEqual(right + 1e-6);
      }
      for (const y of ys) {
        expect(y, `${name} y`).toBeGreaterThanOrEqual(top - 1e-6);
        expect(y, `${name} y`).toBeLessThanOrEqual(bottom + 1e-6);
      }
      // The limiting axis fills the plot area exactly (equal scale = the smaller candidate).
      const fillsW = Math.abs(xs[1] - xs[0] - (right - left)) < 1e-6;
      const fillsH = Math.abs(ys[0] - ys[1] - (bottom - top)) < 1e-6;
      expect(fillsW || fillsH, `${name} fills one axis`).toBe(true);
      // Monotonic: trolley right, height up; equal metres per pixel on both axes.
      expect(plot.x(r.xMin + 1)).toBeGreaterThan(plot.x(r.xMin));
      expect(plot.y(r.hMin + 1)).toBeLessThan(plot.y(r.hMin));
      expect(plot.x(r.xMin + 1) - plot.x(r.xMin)).toBeCloseTo(plot.y(r.hMin) - plot.y(r.hMin + 1), 6);
    }
  });
});

describe("truck deck and laden heights", () => {
  it.each([["QC", QC_REF], ["RTG", RTG_REF]] as const)("%s draws chassis up to the deck and the box from deck to laden top", (kind, ref) => {
    const ranges = computeRanges(kind, ref, [])!;
    const plot = makePlot(ranges);
    const svg = truckShapes(kind, ref, plot);
    const doc = new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg">' + svg + "</svg>", "image/svg+xml");
    const chassis = doc.querySelector("[data-role='tt-chassis']")!;
    const box = doc.querySelector("[data-role='tt-box']")!;
    expect(chassis).not.toBeNull();
    expect(box).not.toBeNull();
    const extent = (el: Element) => {
      const top = Number(el.getAttribute("y"));
      return [top, top + Number(el.getAttribute("height"))];
    };
    const [chassisTop, chassisBottom] = extent(chassis);
    const [boxTop, boxBottom] = extent(box);
    expect(Math.abs(chassisBottom - plot.y(0))).toBeLessThanOrEqual(0.11);
    expect(Math.abs(chassisTop - plot.y(1.51))).toBeLessThanOrEqual(0.11);
    expect(Math.abs(boxBottom - plot.y(1.51))).toBeLessThanOrEqual(0.11);
    expect(Math.abs(boxTop - plot.y(4.1))).toBeLessThanOrEqual(0.11);

    const guides = guidesFor(kind, ref, "above");
    expect(guides.find((g) => g.key === "tt_chassis_deck_m")?.value).toBe(1.51);
    expect(guides.find((g) => g.key === "tt_laden_top_m")?.value).toBe(4.1);
    expect(guides.find((g) => g.key === "tt_chassis_deck_m")?.label).toBe("TT deck 1.5 m");
  });

  it("uses the API baseline and omits shapes whose heights are missing", () => {
    const ref: SpreaderReference = { ...RTG_REF, yard_ground_m: 0.5, tt_chassis_deck_m: 1.8, tt_laden_top_m: 4.39 };
    const plot = makePlot(computeRanges("RTG", RTG_REF, [])!);
    const doc = new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg">' + truckShapes("RTG", ref, plot) + "</svg>", "image/svg+xml");
    const chassis = doc.querySelector("[data-role='tt-chassis']")!;
    const box = doc.querySelector("[data-role='tt-box']")!;
    expect(Math.abs(Number(chassis.getAttribute("y")) + Number(chassis.getAttribute("height")) - plot.y(0.5))).toBeLessThanOrEqual(0.11);
    expect(Math.abs(Number(box.getAttribute("y")) - plot.y(4.39))).toBeLessThanOrEqual(0.11);

    const noTop: SpreaderReference = { ...RTG_REF };
    delete noTop.tt_laden_top_m;
    expect(truckShapes("RTG", noTop, plot)).toContain('data-role="tt-chassis"');
    expect(truckShapes("RTG", noTop, plot)).not.toContain('data-role="tt-box"');
    const noDeck: SpreaderReference = { ...RTG_REF };
    delete noDeck.tt_chassis_deck_m;
    expect(truckShapes("RTG", noDeck, plot)).toBe("");
  });
});

describe("truck guide wording", () => {
  it("labels the RTG deck and the top of the box on the truck", () => {
    const guides = guidesFor("RTG", RTG_REF, "above");
    expect(guides.find((g) => g.key === "tt_chassis_deck_m")?.label).toBe("TT deck 1.5 m");
    expect(guides.find((g) => g.key === "tt_laden_top_m")?.label).toBe("TT box top 4.1 m");
  });

  it.each(["above", "below"] as const)("QC %s-deck tooltip names the top of the container on the truck", (mode) => {
    const guides = guidesFor("QC", QC_REF, mode);
    expect(guides.find((g) => g.key === "tt_chassis_deck_m")?.label).toBe("TT deck 1.5 m");
    expect(guides.find((g) => g.key === "tt_laden_top_m")?.title).toBe("Top of the container on the truck 4.1 m");
  });
});

describe("QA #227 m-4 truck drawing limits", () => {
  const rects = (svg: string) => {
    const doc = new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg">' + svg + "</svg>", "image/svg+xml");
    return Array.from(doc.querySelectorAll("rect"));
  };

  it.each([["QC", QC_REF], ["RTG", RTG_REF]] as const)("%s keeps the whole truck inside the left and right plot edges", (kind, ref) => {
    const plot = makePlot({ xMin: 0, xMax: 10, hMin: 0, hMax: 10 });
    const cases = [
      { lane: -5, x: plot.x0 },
      { lane: 0, x: plot.x0 },
      { lane: 5, x: plot.x(5) - 12 },
      { lane: 10, x: plot.x0 + plot.plotW - 24 },
      { lane: 15, x: plot.x0 + plot.plotW - 24 },
    ];
    for (const { lane, x } of cases) {
      const drawn = rects(truckShapes(kind, { ...ref, trolley_home_m: lane }, plot));
      expect(drawn.map((el) => el.getAttribute("data-role"))).toEqual(["tt-chassis", "tt-box"]);
      for (const el of drawn) {
        const left = Number(el.getAttribute("x"));
        const width = Number(el.getAttribute("width"));
        expect(Math.abs(left - x)).toBeLessThanOrEqual(0.11);
        expect(left).toBeGreaterThanOrEqual(plot.x0 - 0.11);
        expect(left + width).toBeLessThanOrEqual(plot.x0 + plot.plotW + 0.11);
      }
    }
  });

  it.each([
    ["QC", "quay_datum_m", QC_REF],
    ["RTG", "yard_ground_m", RTG_REF],
  ] as const)("%s omits a chassis whose ground is at or above the deck", (kind, ground, ref) => {
    const plot = makePlot({ xMin: -5, xMax: 5, hMin: 0, hMax: 10 });
    for (const base of [1.51, 2.0, 3.5]) {
      const drawn = rects(truckShapes(kind, { ...ref, [ground]: base }, plot));
      expect(drawn.map((el) => el.getAttribute("data-role"))).toEqual(["tt-box"]);
    }
    const drawn = rects(truckShapes(kind, { ...ref, [ground]: 0.5 }, plot));
    expect(drawn.map((el) => el.getAttribute("data-role"))).toEqual(["tt-chassis", "tt-box"]);
    expect(Number(drawn[0].getAttribute("height"))).toBeGreaterThan(0);
    expect(Math.abs(Number(drawn[0].getAttribute("y")) - plot.y(1.51))).toBeLessThanOrEqual(0.11);
  });
});
