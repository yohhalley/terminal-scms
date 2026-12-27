import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsKpiView } from "./AnalyticsKpiView";
import type { KpisResponse, QcMove, RtgMove, RtgOeeSummary } from "./types";

afterEach(() => {
  cleanup();
});

// "In progress" badge (follow-up to PR #207, TL review n-1 and SME follow-up 2).
// Rule settled by the Tech Lead: show "In progress" only when the move is not excluded
// and t_actual_s is null, on both the RTG and QC move tables. Completed moves with a
// null p (fast profile) stay "Scored" as before.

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

function qcMove(overrides: Partial<QcMove> = {}): QcMove {
  return {
    order_id: 10,
    leg_id: 1,
    container_visit_id: 501,
    che_id: 1,
    crane: "QC01",
    move_type: "discharge",
    excluded: false,
    excluded_reason: null,
    t_ideal_s: 60,
    t_actual_s: 90,
    p: 0.6667,
    above_standard: false,
    above_standard_flag: null,
    ideal_source: "fallback",
    fallback_warning: true,
    fallback_warning_text: "60 s fallback used",
    assumption_flags: [],
    wait_s: 20.0,
    wait_cause_che: "TT01",
    wait_cause_kind: "tt_not_arrived",
    wait_phase: "quay_handoff",
    segments: [],
    deltas: null,
    crane_controlled_s: 70,
    ...overrides,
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
    by_crane: [],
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
    assumption_flags: [],
    wait_s: 0.0,
    wait_cause_che: null,
    wait_cause_kind: null,
    wait_phase: null,
    segments: [],
    deltas: null,
    crane_controlled_s: 60.0,
    destination_position_code: "BLOCK01.5.1.01",
    slot: { block: "BLOCK01", bay_label: "5", row: 1, tier: 1 },
    geometry_source: "released_leg_slot_code",
    positioning_s: 30.0,
    ...overrides,
  };
}

function renderView(kpis: KpisResponse) {
  render(<AnalyticsKpiView kpis={kpis} loading={false} error={null} onInspectContainerInKg={vi.fn()} />);
}

function qcRows(): HTMLElement[] {
  const section = screen.getByRole("region", { name: "QC moves breakdown" });
  return Array.from(section.querySelectorAll("tbody > tr")).filter(
    (tr) => tr.querySelector('[data-testid="qc-move-status"]') !== null,
  ) as HTMLElement[];
}

function status(row: HTMLElement, testId: string): { text: string; cls: string } {
  const el = within(row).getByTestId(testId);
  return { text: el.textContent ?? "", cls: el.className };
}

const excludedRtg: Partial<RtgMove> = {
  excluded: true,
  excluded_reason: "step_skipped",
  t_ideal_s: null,
  t_actual_s: null,
  p: null,
  ideal_source: null,
  crane_controlled_s: null,
};

describe("In progress badge — RTG moves", () => {
  it("badges a non-excluded RTG move with null t_actual_s exactly 'In progress', and keeps scored and excluded rows", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ moves: 2, excluded_count: 1 });
    payload.rtg_moves = [
      rtgMove({ order_id: 1, leg_id: 3 }),
      rtgMove({ order_id: 5, leg_id: 15, t_actual_s: null, p: null, crane_controlled_s: null }),
      rtgMove({ order_id: 6, leg_id: 18, ...excludedRtg }),
    ];
    renderView(payload);

    const rows = screen.getAllByTestId("rtg-move-row");
    expect(rows).toHaveLength(3);
    expect(status(rows[0], "rtg-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    expect(status(rows[1], "rtg-move-status")).toEqual({ text: "In progress", cls: "an-badge blue" });
    expect(status(rows[2], "rtg-move-status")).toEqual({ text: "Excluded: step_skipped", cls: "an-badge muted" });
    expect(within(rows[1]).queryByText("Scored")).toBeNull();
    expect(within(rows[2]).queryByText("In progress")).toBeNull();
    expect(screen.getAllByText("In progress")).toHaveLength(1);
  });

  it("badges an RTG move whose t_actual_s key is missing as 'In progress'", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    const move = rtgMove({ p: null });
    delete (move as { t_actual_s?: number | null }).t_actual_s;
    payload.rtg_moves = [move];
    renderView(payload);
    expect(status(screen.getByTestId("rtg-move-row"), "rtg-move-status").text).toBe("In progress");
  });

  it("keeps 'Scored' on a completed fast-profile RTG move (t_actual_s present, p null)", () => {
    const payload = basePayload();
    payload.meta.timing_profile = "fast";
    payload.meta.representative = false;
    payload.rtg_oee = rtgOee({ performance: null, value: null, reason: "fast_profile_not_representative" });
    payload.rtg_moves = [rtgMove({ t_actual_s: 60.0, p: null })];
    renderView(payload);
    const row = screen.getByTestId("rtg-move-row");
    expect(within(row).getByTestId("rtg-move-p").textContent).toBe("—");
    expect(status(row, "rtg-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    expect(screen.queryByText("In progress")).toBeNull();
  });

  it("keeps 'Scored' on a completed RTG move with t_actual_s 0 and null p", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove({ t_actual_s: 0, p: null })];
    renderView(payload);
    expect(status(screen.getByTestId("rtg-move-row"), "rtg-move-status").text).toBe("Scored");
  });
});

describe("In progress badge — QC moves", () => {
  it("badges a non-excluded QC move with null t_actual_s exactly 'In progress', and keeps scored and excluded rows", () => {
    const payload = basePayload();
    payload.qc_moves = [
      qcMove({ order_id: 10, leg_id: 1 }),
      qcMove({ order_id: 12, leg_id: 4, t_actual_s: null, p: null, crane_controlled_s: null }),
      qcMove({
        order_id: 13,
        leg_id: 5,
        excluded: true,
        excluded_reason: "order_cancelled",
        t_ideal_s: null,
        t_actual_s: null,
        p: null,
        crane_controlled_s: null,
      }),
    ];
    renderView(payload);

    const rows = qcRows();
    expect(rows).toHaveLength(3);
    expect(status(rows[0], "qc-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    expect(status(rows[1], "qc-move-status")).toEqual({ text: "In progress", cls: "an-badge blue" });
    expect(status(rows[2], "qc-move-status")).toEqual({ text: "Excluded: order_cancelled", cls: "an-badge muted" });
    expect(within(rows[1]).queryByText("Scored")).toBeNull();
    expect(within(rows[2]).queryByText("In progress")).toBeNull();
  });

  it("keeps 'Scored' on a completed fast-profile QC move (t_actual_s present, p null)", () => {
    const payload = basePayload();
    payload.meta.timing_profile = "fast";
    payload.meta.representative = false;
    payload.qc_oee.performance = null;
    payload.qc_oee.value = null;
    payload.qc_oee.reason = "fast_profile_not_representative";
    payload.qc_moves = [qcMove({ t_actual_s: 75.0, p: null })];
    renderView(payload);
    const rows = qcRows();
    expect(rows).toHaveLength(1);
    expect(status(rows[0], "qc-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    expect(screen.queryByText("In progress")).toBeNull();
  });

  it("badges a QC move whose t_actual_s key is missing as 'In progress', the same as RTG", () => {
    const payload = basePayload();
    const move = qcMove({ p: null });
    delete (move as { t_actual_s?: number | null }).t_actual_s;
    payload.qc_moves = [move];
    renderView(payload);
    expect(status(qcRows()[0], "qc-move-status")).toEqual({ text: "In progress", cls: "an-badge blue" });
  });

  it("keeps 'Scored' on a completed QC move with t_actual_s 0 and null p", () => {
    const payload = basePayload();
    payload.qc_moves = [qcMove({ t_actual_s: 0, p: null })];
    renderView(payload);
    expect(status(qcRows()[0], "qc-move-status").text).toBe("Scored");
  });

  it("missing ideal: keeps 'Scored' on completed RTG and QC moves with t_ideal_s null, t_actual_s present and p null", () => {
    const payload = basePayload();
    payload.qc_moves = [qcMove({ t_ideal_s: null, t_actual_s: 90.0, p: null })];
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove({ t_ideal_s: null, t_actual_s: 60.0, p: null })];
    renderView(payload);
    const qc = qcRows();
    expect(qc).toHaveLength(1);
    expect(status(qc[0], "qc-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    const rtg = screen.getAllByTestId("rtg-move-row");
    expect(rtg).toHaveLength(1);
    expect(status(rtg[0], "rtg-move-status")).toEqual({ text: "Scored", cls: "an-badge green" });
    expect(screen.queryByText("In progress")).toBeNull();
  });

  it("applies the same rule to RTG and QC rows in one payload", () => {
    const payload = basePayload();
    payload.qc_moves = [
      qcMove({ order_id: 12, leg_id: 4, t_actual_s: null, p: null }),
      qcMove({ order_id: 14, leg_id: 7, t_actual_s: 75.0, p: null }),
    ];
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [
      rtgMove({ order_id: 5, leg_id: 15, t_actual_s: null, p: null }),
      rtgMove({ order_id: 2, leg_id: 6, t_actual_s: 60.0, p: null }),
    ];
    renderView(payload);
    expect(qcRows().map((r) => status(r, "qc-move-status").text)).toEqual(["In progress", "Scored"]);
    expect(screen.getAllByTestId("rtg-move-row").map((r) => status(r, "rtg-move-status").text)).toEqual([
      "In progress",
      "Scored",
    ]);
  });
});
