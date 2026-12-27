import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsKpiView } from "./AnalyticsKpiView";
import type { KpisResponse, RtgMove, RtgOeeSummary } from "./types";

afterEach(() => {
  cleanup();
});

/** Payload as served by main before the RTG backend slice: no rtg_oee / rtg_moves keys. */
function basePayload(): KpisResponse {
  return {
    meta: {
      reset_epoch: "epoch-test",
      carrier_visit_id: 7,
      timing_profile: "realistic",
      representative: true,
      profile_label: "Realistic profile",
      computed_at_sim_ms: 300000,
      period: { start_sim_ms: 0, end_sim_ms: 300000 },
    },
    qc_oee: {
      value: 0.8,
      performance: 0.8,
      reason: null,
      sum_ideal_s: 80,
      sum_actual_s: 100,
      effective_mean_ideal_cycle_s: 80,
      ideal_label: "Ideal (per move)",
      definition: "P = sum(T_ideal) / sum(T_actual)",
      availability: "not_yet_measured",
      quality: "not_yet_measured",
      actual_basis: "includes_truck_waits",
      wait_s: 0,
      wait_reason: null,
      wait_by_cause: [],
      wait_attribution_source: "events",
      speed_basis: "telemetry_reference",
      formula_version: "d139-v0.2-d140",
      fallback_ideal_s: 60,
      fallback_policy: "flat_60s_with_warning",
      fallback_count: 0,
      fallback_warning: false,
      fallback_warning_text: null,
      above_standard_count: 0,
      above_standard_warning: null,
      excluded_count: 0,
      cycle_s: 100,
      implied_moves_per_h: 36,
      moves: 1,
    },
    qc_moves: [],
    tt_oee: {
      gross: 0.5,
      u: 0.6,
      pc: null,
      pc_reason: "tt_ideal_cycle_not_defined",
      availability: "not_yet_measured",
      quality: "not_yet_measured",
      net_cycle_label: "TT Net Cycle Time",
      excluded_count: 0,
      reason: null,
    },
    tt_buckets: [],
    tail_idle_s: null,
    tt_jobs: [],
    companions: {
      dwell_so_far_s: null,
      dwell_so_far_count: 0,
      scripted_truck_turn_time_s: null,
      scripted_truck_turn_time_label: "scripted",
      telemetry: null,
      tt_fuel_rates_realistic: {},
    },
  };
}

function rtgOee(overrides: Partial<RtgOeeSummary> = {}): RtgOeeSummary {
  return {
    value: 0.3883,
    performance: 0.3883,
    reason: null,
    sum_ideal_s: 93.2,
    sum_actual_s: 240.0,
    effective_mean_ideal_cycle_s: 23.3,
    ideal_label: "Ideal (per move)",
    definition: "Performance = ideal cycle time for each move ÷ actual cycle time, including waits for trucks.",
    availability: "not_yet_measured",
    quality: "not_yet_measured",
    actual_basis: "includes_truck_waits",
    wait_s: 0.0,
    wait_reason: null,
    wait_by_cause: [],
    wait_attribution_source: "events",
    speed_basis: "telemetry_reference",
    formula_version: "d139-v0.2-d140",
    fallback_ideal_s: 60,
    fallback_policy: "flat_60s_with_warning",
    fallback_count: 0,
    fallback_warning: false,
    fallback_warning_text: null,
    above_standard_count: 0,
    above_standard_warning: null,
    excluded_count: 0,
    cycle_s: 60.0,
    implied_moves_per_h: 60.0,
    moves: 5,
    by_crane: [
      { crane: "RTG01", che_id: 6, performance: 0.3883, sum_ideal_s: 46.6, sum_actual_s: 120.0, moves: 3, fallback_count: 0, wait_s: 0.0 },
      { crane: "RTG02", che_id: 7, performance: 0.37, sum_ideal_s: 44.4, sum_actual_s: 120.0, moves: 2, fallback_count: 0, wait_s: 0.0 },
    ],
    ...overrides,
  };
}

function rtgMove(overrides: Partial<RtgMove> = {}): RtgMove {
  return {
    order_id: 1,
    leg_id: 3,
    container_visit_id: 20,
    che_id: 6,
    crane: "RTG01",
    move_type: "discharge",
    excluded: false,
    excluded_reason: null,
    t_ideal_s: 22.2,
    t_actual_s: 60.0,
    p: 0.37,
    above_standard: false,
    above_standard_flag: null,
    ideal_source: "computed",
    fallback_warning: false,
    fallback_warning_text: null,
    assumption_flags: ["obstacle_estimated", "spreader_start_assumed", "bay_change_unknown"],
    wait_s: 0.0,
    wait_cause_che: null,
    wait_cause_kind: null,
    wait_phase: null,
    segments: [
      { name: "gantry", seconds: 0.0 },
      { name: "approach", seconds: 2.3 },
    ],
    deltas: null,
    crane_controlled_s: 60.0,
    destination_position_code: "BLOCK01.5.1.01",
    slot: { block: "BLOCK01", bay_label: "5", row: 1, tier: 1 },
    geometry_source: "released_leg_slot_code",
    positioning_s: 30.0,
    ...overrides,
  };
}

function renderView(kpis: KpisResponse, onInspect = vi.fn()) {
  render(
    <AnalyticsKpiView kpis={kpis} loading={false} error={null} onInspectContainerInKg={onInspect} />,
  );
  return onInspect;
}

describe("RTG OEE panel — roll-up, by_crane and move list", () => {
  it("shows the RTG roll-up, per-RTG breakdown and moves with the slot code", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [
      rtgMove(),
      rtgMove({ order_id: 3, leg_id: 9, container_visit_id: 60, destination_position_code: "BLOCK01.5.2.01", slot: { block: "BLOCK01", bay_label: "5", row: 2, tier: 1 }, t_ideal_s: 24.4, p: 0.4067 }),
      rtgMove({ order_id: 2, leg_id: 6, container_visit_id: 40, crane: "RTG02", che_id: 7, destination_position_code: "BLOCK02.7.4.01", slot: { block: "BLOCK02", bay_label: "7", row: 4, tier: 1 } }),
    ];
    renderView(payload);

    expect(screen.getByTestId("rtg-oee-panel")).toBeTruthy();
    expect(screen.getByTestId("rtg-oee-p").textContent).toBe("38.8%");

    const byCrane = screen.getAllByTestId("rtg-by-crane-row");
    expect(byCrane).toHaveLength(2);
    expect(within(byCrane[0]).getByText("RTG01")).toBeTruthy();
    expect(within(byCrane[0]).getByText("3")).toBeTruthy();
    expect(within(byCrane[1]).getByText("RTG02")).toBeTruthy();
    expect(within(byCrane[1]).getByText("37.0%")).toBeTruthy();

    const rows = screen.getAllByTestId("rtg-move-row");
    expect(rows).toHaveLength(3);
    const slots = screen.getAllByTestId("rtg-move-slot").map((el) => el.textContent);
    expect(slots).toEqual(["BLOCK01.5.1.01", "BLOCK01.5.2.01", "BLOCK02.7.4.01"]);
    expect(within(rows[2]).getByText("Bay 7 · row 4 · tier 1")).toBeTruthy();
    // QC section is untouched.
    expect(screen.getByTestId("qc-oee-p").textContent).toBe("80.0%");
  });

  it("expands RTG ideal segments that use the contract's 'seconds' field", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove()];
    renderView(payload);
    fireEvent.click(screen.getByRole("button", { name: "Segments (2)" }));
    expect(screen.getByText("approach")).toBeTruthy();
    expect(screen.getByText(/2\.3 s/)).toBeTruthy();
  });

  it("links an RTG move container to the Knowledge Graph like QC moves", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove()];
    const onInspect = renderView(payload);
    const row = screen.getByTestId("rtg-move-row");
    fireEvent.click(within(row).getByRole("button", { name: "Container #20" }));
    expect(onInspect).toHaveBeenCalledWith(20);
  });
});

describe("RTG OEE panel — wait for a truck and positioning beside P", () => {
  it("shows roll-up wait_s beside P labelled RTG waiting for truck, with the causing machine", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({
      wait_s: 25.5,
      wait_by_cause: [
        { wait_cause_che: "TT02", wait_cause_kind: "tt_not_arrived", wait_s: 18.0, moves: 2 },
        { wait_cause_che: null, wait_cause_kind: "unknown", wait_s: 7.5, moves: 1 },
      ],
    });
    payload.rtg_moves = [rtgMove()];
    renderView(payload);

    expect(screen.getByTestId("rtg-wait-beside-p").textContent).toBe("25.5 s");
    expect(screen.getByTestId("rtg-wait-label").textContent).toContain("RTG waiting for truck")
    expect(screen.getByTestId("rtg-wait-label").textContent).not.toContain("for a truck");
    expect(screen.getByTestId("rtg-wait-causing").textContent).toBe("Caused by: TT02");
    const causes = screen.getByTestId("rtg-wait-causes");
    expect(causes.textContent).toContain("TT02 · TT not arrived · 18.0 s (2 move(s))");
    expect(causes.textContent).toContain("Unattributed · Unknown · 7.5 s (1 move(s))");
  });

  it("shows per-move wait_s with its causing machine and positioning_s beside P", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ wait_s: 12 });
    payload.rtg_moves = [
      rtgMove({ wait_s: 12.0, wait_cause_che: "TT03", wait_cause_kind: "tt_not_ready", wait_phase: "before_pick", positioning_s: 30.0 }),
    ];
    renderView(payload);

    const row = screen.getByTestId("rtg-move-row");
    expect(within(row).getByTestId("rtg-move-p").textContent).toBe("37.0%");
    expect(within(row).getByTestId("rtg-move-wait").textContent).toContain("RTG waiting for truck: 12.0 s");
    expect(within(row).getByTestId("rtg-move-wait-cause").textContent).toBe("Caused by: TT03 · TT not ready");
    expect(within(row).getByTestId("rtg-move-positioning").textContent).toBe("Positioning (gantry to bay and empty trolley return): 30.0 s");
  });

  it("shows a zero wait without inventing a causing machine, and marks unattributed waits", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ wait_s: 4, wait_by_cause: [] });
    payload.rtg_moves = [
      rtgMove(),
      rtgMove({ order_id: 2, leg_id: 6, wait_s: 4.0, wait_cause_che: null, wait_cause_kind: "unknown" }),
    ];
    renderView(payload);

    expect(screen.getByTestId("rtg-wait-causing").textContent).toBe("Caused by: Unattributed");
    const rows = screen.getAllByTestId("rtg-move-row");
    expect(within(rows[0]).queryByTestId("rtg-move-wait-cause")).toBeNull();
    expect(within(rows[1]).getByTestId("rtg-move-wait-cause").textContent).toBe("Caused by: Unattributed · Unknown");
  });

  it("renders null wait_s and positioning_s as — and reports wait phases not recorded", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ wait_s: null, wait_reason: "wait_phases_not_recorded" });
    payload.rtg_moves = [rtgMove({ wait_s: null, positioning_s: null })];
    renderView(payload);

    expect(screen.getByTestId("rtg-wait-beside-p").textContent).toBe("—");
    expect(screen.getByTestId("rtg-wait-label").textContent).toContain("wait phases not recorded");
    expect(screen.queryByTestId("rtg-wait-causing")).toBeNull();
    const row = screen.getByTestId("rtg-move-row");
    expect(within(row).getByTestId("rtg-move-wait").textContent).toContain("RTG waiting for truck: —");
    expect(within(row).getByTestId("rtg-move-positioning").textContent).toBe("Positioning (gantry to bay and empty trolley return): —");
  });

  it("renders payload P as-is and does not derive it from ideal, actual or positioning", () => {
    const payload = basePayload();
    // Deliberately inconsistent with 22.2 / 60 so any client-side recomputation would show.
    payload.rtg_oee = rtgOee({ performance: 0.5, value: 0.5 });
    payload.rtg_moves = [rtgMove({ p: 0.9, positioning_s: 30 })];
    renderView(payload);
    expect(screen.getByTestId("rtg-oee-p").textContent).toBe("50.0%");
    expect(screen.getByTestId("rtg-move-p").textContent).toBe("90.0%");
  });
});

describe("RTG OEE panel — Availability / Quality and fallback warning", () => {
  it("shows Availability and Quality as not yet measured", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [];
    renderView(payload);
    expect(screen.getByTestId("rtg-aq").textContent?.toLowerCase()).toBe("not yet measured / not yet measured");
  });

  it("shows the D-140 3A fallback warning with the backend text when fallback_warning is set", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({
      fallback_count: 2,
      fallback_warning: true,
      fallback_warning_text:
        "Computed ideal not available for 2 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
    });
    payload.rtg_moves = [
      rtgMove({
        t_ideal_s: 60,
        ideal_source: "fallback",
        fallback_warning: true,
        fallback_warning_text: "Computed ideal not available for 1 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
        segments: [],
        destination_position_code: null,
        slot: null,
        geometry_source: null,
      }),
    ];
    renderView(payload);

    const banner = screen.getByTestId("rtg-fallback-warning-banner");
    expect(banner.getAttribute("role")).toBe("alert");
    expect(banner.textContent).toContain(
      "Computed ideal not available for 2 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
    );
    const row = screen.getByTestId("rtg-move-row");
    expect(within(row).getByText("60 s fallback")).toBeTruthy();
    expect(within(row).getByText("Computed ideal not available")).toBeTruthy();
    // Missing slot code renders as —.
    expect(within(row).queryByTestId("rtg-move-slot")).toBeNull();
    // QC fallback banner is not triggered by RTG fallback.
    expect(screen.queryByTestId("fallback-warning-banner")).toBeNull();
  });

  it("falls back to the D-140 3A wording when the warning is set without text", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ fallback_count: 1, fallback_warning: true, fallback_warning_text: null });
    payload.rtg_moves = [];
    renderView(payload);
    expect(screen.getByTestId("rtg-fallback-warning-banner").textContent).toContain(
      "Computed ideal not available for 1 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
    );
  });

  it("hides the fallback warning when it is not set", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove()];
    renderView(payload);
    expect(screen.queryByTestId("rtg-fallback-warning-banner")).toBeNull();
  });
});

describe("RTG OEE panel — missing keys, empty and null values", () => {
  it("keeps the page working on a payload without rtg_oee / rtg_moves (backend not landed)", () => {
    const payload = basePayload();
    expect("rtg_oee" in payload).toBe(false);
    renderView(payload);
    expect(screen.getByTestId("qc-oee-p").textContent).toBe("80.0%");
    expect(screen.queryByRole("region", { name: "RTG OEE Performance" })).toBeNull();
    expect(screen.queryByText(/Not in this payload/)).toBeNull();
    expect(screen.queryByTestId("rtg-oee-panel")).toBeNull();
  });

  it("handles null rtg_oee and null rtg_moves", () => {
    const payload = basePayload();
    payload.rtg_oee = null;
    payload.rtg_moves = null;
    renderView(payload);
    expect(screen.getByTestId("qc-oee-p").textContent).toBe("80.0%");
    expect(screen.queryByRole("region", { name: "RTG OEE Performance" })).toBeNull();
    expect(screen.queryByText(/Not in this payload/)).toBeNull();
  });

  it("handles a partial rtg_oee with missing arrays and null numbers", () => {
    const payload = basePayload();
    payload.rtg_oee = { performance: null, reason: "no_data" };
    renderView(payload);
    expect(screen.getByTestId("rtg-oee-panel")).toBeTruthy();
    expect(screen.getByTestId("rtg-oee-p").textContent).toBe("—");
    expect(screen.getByText("No RTG moves yet")).toBeTruthy();
    expect(screen.getByText("No per-RTG breakdown for this visit.")).toBeTruthy();
    expect(screen.getByText("RTG move list not included in this payload.")).toBeTruthy();
    expect(screen.getByTestId("rtg-aq").textContent?.toLowerCase()).toBe("not yet measured / not yet measured");
  });

  it("shows the empty state when rtg_moves is [] and the roll-up has no data", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ performance: null, value: null, reason: "no_data", moves: 0, by_crane: [], cycle_s: null, implied_moves_per_h: null });
    payload.rtg_moves = [];
    renderView(payload);
    expect(screen.getByText("No RTG moves recorded for this visit.")).toBeTruthy();
    expect(screen.getByTestId("rtg-oee-p").textContent).toBe("—");
  });

  it("renders in-progress and excluded RTG moves with null times and P", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ performance: null, value: null, reason: "missing_cycle_times", excluded_count: 1 });
    payload.rtg_moves = [
      rtgMove({ t_actual_s: null, p: null, crane_controlled_s: null }),
      rtgMove({
        order_id: 4,
        leg_id: 12,
        excluded: true,
        excluded_reason: "order_cancelled",
        t_ideal_s: null,
        t_actual_s: null,
        p: null,
        ideal_source: null,
        segments: [],
        crane_controlled_s: null,
      }),
    ];
    renderView(payload);
    expect(screen.getByText("No completed RTG moves with cycle times yet")).toBeTruthy();
    const rows = screen.getAllByTestId("rtg-move-row");
    expect(within(rows[0]).getByTestId("rtg-move-p").textContent).toBe("—");
    expect(rows[1].className).toContain("is-excluded");
    expect(within(rows[1]).getByText("Excluded: order_cancelled")).toBeTruthy();
    expect(within(rows[1]).queryByText("60 s fallback")).toBeNull();
  });

  it("ignores malformed rtg_moves entries and non-array by_crane", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ by_crane: null });
    (payload as unknown as { rtg_moves: unknown }).rtg_moves = [null, "x", rtgMove()];
    renderView(payload);
    expect(screen.getAllByTestId("rtg-move-row")).toHaveLength(1);
    expect(screen.getByText("No per-RTG breakdown for this visit.")).toBeTruthy();
  });
});

describe("RTG OEE panel — D-152 wording", () => {
  it("says positioning is included in both actual and ideal", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove()];
    renderView(payload);
    const panel = screen.getByTestId("rtg-oee-panel");
    expect(panel.textContent).toContain("positioning is included in both actual and ideal.");
    const caption = screen.getByRole("region", { name: "RTG moves breakdown" }).querySelector(".an-card-head .muted");
    expect(caption?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      "RTG waiting for truck and positioning (bay travel and the empty trolley return) are shown beside P for context. RTG T_actual starts at the beginning of positioning, and positioning is included in both actual and ideal.",
    );
    expect(panel.textContent).not.toContain("bay travel (positioning)");
    expect(panel.textContent).not.toContain("(D-152)");
    expect(panel.textContent).not.toContain("neither is subtracted");
  });

  it("still renders the panel when only rtg_moves is present", () => {
    const payload = basePayload();
    payload.rtg_moves = [rtgMove()];
    renderView(payload);
    expect(screen.getByTestId("rtg-oee-panel")).toBeTruthy();
    expect(screen.getByTestId("rtg-oee-rollup-missing")).toBeTruthy();
  });
});

describe("Wait labels after #210 — QC and RTG", () => {
  it("keeps the QC card label exactly 'QC waiting for truck (in T_actual)' next to the RTG 'RTG waiting for truck' label", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ wait_s: 0 });
    payload.rtg_moves = [rtgMove()];
    renderView(payload);
    const qcCard = screen.getByRole("region", { name: "QC OEE Performance" });
    const qcWait = within(qcCard).getByTestId("qc-wait-beside-p");
    expect(qcWait.nextElementSibling?.textContent).toBe("QC waiting for truck (in T_actual)");
    expect(screen.getByTestId("rtg-wait-label").textContent).toBe("RTG waiting for truck (in T_actual)");
    const row = screen.getByTestId("rtg-move-row");
    expect(within(row).getByTestId("rtg-move-wait").textContent).toContain("RTG waiting for truck:");
  });
});
