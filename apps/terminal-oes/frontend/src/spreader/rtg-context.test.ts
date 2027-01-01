import { describe, expect, it } from "vitest";
import { payload, sample, RTG_REF, QC_REF } from "./spreader-logic.test";
import { rtgContextOf, isEvenBay, rowPitch } from "./rtgContext";
import type { SpreaderPayload } from "./types";

// Fixture built from the contract example, BE-rtg-spreader-context-contract-2026-12-27 §2.7.
export function rtgContext(overrides: Record<string, unknown> = {}) {
  return {
    kind: "rtg",
    block: "BLOCK01",
    bay_label: "5",
    bay_label_source: "active_leg",
    bay_span_labels: ["5"],
    max_rows: 4,
    max_tier: 3,
    rows: [
      { label: "1", offset_m: 4.0 },
      { label: "2", offset_m: 6.8 },
      { label: "3", offset_m: 9.6 },
      { label: "4", offset_m: 12.4 },
    ],
    tiers: [
      { tier: 1, top_m: 2.59 },
      { tier: 2, top_m: 5.18 },
      { tier: 3, top_m: 7.77 },
    ],
    h_clear_m: 8.77,
    h_top_m: 10.27,
    truck_lane: { offset_m: 0.0, side: "left", label: "truck lane" },
    target_slot: {
      code: "BLOCK01.5.1.01",
      bay_label: "5",
      row_label: "1",
      tier: 1,
      row_offset_m: 4.0,
      top_m: 2.59,
      role: "set_down",
    },
    truck: { present: true, che: "TT04", laden: true, wait_state: null },
    missing: [],
    ...overrides,
  };
}

export function rtgPayload(context: unknown, extra: Partial<SpreaderPayload> = {}): SpreaderPayload {
  const p = payload({
    equipment_id: 6, code: "RTG01", kind: "RTG", reference: RTG_REF,
    samples: [sample(8000, 8.77, 0), sample(10000, 2.59, 4)],
    chips: { ...payload().chips, block: "BLOCK01", bay: "5" },
    ...extra,
  });
  return context === undefined ? p : { ...p, context };
}

describe("rtgContextOf", () => {
  it("reads the contract example", () => {
    const c = rtgContextOf(rtgPayload(rtgContext()))!;
    expect(c.rows.map((r) => r.label)).toEqual(["1", "2", "3", "4"]);
    expect(c.tiers.map((t) => t.top_m)).toEqual([2.59, 5.18, 7.77]);
    expect(c.target_slot?.row_label).toBe("1");
    expect(c.truck).toEqual({ present: true, che: "TT04", laden: true, wait_state: null });
    expect(isEvenBay(c)).toBe(false);
    expect(rowPitch(c)).toBeCloseTo(2.8);
  });

  it("returns null for absent, null, QC and malformed context", () => {
    expect(rtgContextOf(rtgPayload(undefined))).toBeNull();
    expect(rtgContextOf(rtgPayload(null))).toBeNull();
    expect(rtgContextOf({ ...payload({ reference: QC_REF }), context: rtgContext() })).toBeNull();
    expect(rtgContextOf(rtgPayload({ ...rtgContext(), kind: "qc" }))).toBeNull();
    expect(rtgContextOf(rtgPayload({ ...rtgContext(), rows: [] }))).toBeNull();
    expect(rtgContextOf(rtgPayload({ ...rtgContext(), rows: [{ label: "A", offset_m: "x" }] }))).toBeNull();
    expect(rtgContextOf(rtgPayload("nope"))).toBeNull();
  });

  it("keeps lane-side order as served (reversed block)", () => {
    const c = rtgContextOf(rtgPayload(rtgContext({
      rows: [{ label: "4", offset_m: 4.0 }, { label: "3", offset_m: 6.8 }, { label: "2", offset_m: 9.6 }, { label: "1", offset_m: 12.4 }],
    })))!;
    expect(c.rows.map((r) => r.label)).toEqual(["4", "3", "2", "1"]);
  });

  it("detects an even 40 ft bay from bay_span_labels", () => {
    const c = rtgContextOf(rtgPayload(rtgContext({ bay_label: "6", bay_span_labels: ["5", "7"] })))!;
    expect(isEvenBay(c)).toBe(true);
  });
});
