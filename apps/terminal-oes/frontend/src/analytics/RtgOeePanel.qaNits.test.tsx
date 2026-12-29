import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsKpiView } from "./AnalyticsKpiView";
import type { KpisResponse, RtgMove, RtgOeeSummary } from "./types";

afterEach(() => {
  cleanup();
});

// QA pre-merge review of PR #207 at eb6f5ef, nits n-1 to n-3:
// n-1 "Above std" badge not pinned (mutation M12 survived);
// n-2 zero wait must not name a cause on the roll-up (M07 survived);
// n-3 excluded count (M18) and missing slot code (M28) not pinned.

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

describe("QA #207 n-1 — RTG 'Above std' badge", () => {
  it("shows exactly 'Above std' on an above-standard move and on no normal move", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ performance: 4.44, value: 4.44, above_standard_count: 1 });
    payload.rtg_moves = [
      rtgMove({ order_id: 1, leg_id: 3, above_standard: false }),
      rtgMove({
        order_id: 2,
        leg_id: 6,
        t_ideal_s: 22.2,
        t_actual_s: 5.0,
        p: 4.44,
        above_standard: true,
        above_standard_flag: "faster than standard — check geometry/inputs",
      }),
      rtgMove({ order_id: 3, leg_id: 9, above_standard: false }),
    ];
    renderView(payload);

    const rows = screen.getAllByTestId("rtg-move-row");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).queryByText("Above std")).toBeNull();
    expect(within(rows[2]).queryByText("Above std")).toBeNull();

    const badge = within(rows[1]).getByText("Above std");
    expect(badge.textContent).toBe("Above std");
    expect(badge.className).toBe("an-badge blue");
    expect(badge.getAttribute("title")).toBe("faster than standard — check geometry/inputs");
    expect(within(rows[1]).getByTestId("rtg-move-p").textContent).toBe("444.0%");

    const panel = screen.getByTestId("rtg-oee-panel");
    expect(within(panel).getAllByText("Above std")).toHaveLength(1);
  });

  it("does not show 'Above std' when above_standard is missing from the move", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    const move = rtgMove();
    delete (move as { above_standard?: boolean | null }).above_standard;
    payload.rtg_moves = [move];
    renderView(payload);
    expect(within(screen.getByTestId("rtg-move-row")).queryByText("Above std")).toBeNull();
  });
});

describe("QA #207 n-2 — zero roll-up wait names no cause", () => {
  it("shows no 'Caused by' line on the roll-up when wait_s is 0.0", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ wait_s: 0.0, wait_by_cause: [] });
    payload.rtg_moves = [rtgMove({ wait_s: 0.0 })];
    renderView(payload);

    expect(screen.getByTestId("rtg-wait-beside-p").textContent).toBe("0.0 s");
    expect(screen.getByTestId("rtg-wait-label").textContent).toBe("RTG waiting for truck (in T_actual)");
    expect(screen.queryByTestId("rtg-wait-causing")).toBeNull();
    const rollupWait = screen.getByTestId("rtg-wait-beside-p").parentElement as HTMLElement;
    expect(rollupWait.textContent).not.toContain("Caused by");
    expect(rollupWait.textContent).not.toContain("Unattributed");
  });

  it("still names the causing machine on the roll-up when wait_s is above 0", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({
      wait_s: 20.0,
      wait_by_cause: [{ wait_cause_che: "TT01", wait_cause_kind: "tt_not_arrived", wait_s: 20.0, moves: 1 }],
    });
    payload.rtg_moves = [rtgMove({ wait_s: 20.0, wait_cause_che: "TT01", wait_cause_kind: "tt_not_arrived" })];
    renderView(payload);
    expect(screen.getByTestId("rtg-wait-causing").textContent).toBe("Caused by: TT01");
  });
});

describe("QA #207 n-3 — excluded count and missing slot code", () => {
  it("shows the roll-up excluded count exactly as sent", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ moves: 2, excluded_count: 1 });
    payload.rtg_moves = [
      rtgMove(),
      rtgMove({ order_id: 5, leg_id: 15, t_actual_s: null, p: null, crane_controlled_s: null }),
      rtgMove({
        order_id: 6,
        leg_id: 18,
        excluded: true,
        excluded_reason: "step_skipped",
        t_ideal_s: null,
        t_actual_s: null,
        p: null,
        ideal_source: null,
        crane_controlled_s: null,
      }),
    ];
    renderView(payload);

    const label = screen.getByText("RTG moves");
    expect(label.tagName).toBe("DT");
    expect(label.nextElementSibling?.textContent).toBe("2 (1 excl.)");
  });

  it("shows a dash, not the crane name, when a move has no destination slot code", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee({ fallback_count: 1, fallback_warning: true });
    payload.rtg_moves = [
      rtgMove({ order_id: 1, leg_id: 3 }),
      rtgMove({
        order_id: 2,
        leg_id: 6,
        crane: "RTG01",
        move_type: "unknown",
        t_ideal_s: 60,
        ideal_source: "fallback",
        fallback_warning: true,
        destination_position_code: null,
        slot: null,
        geometry_source: null,
      }),
    ];
    renderView(payload);

    const rows = screen.getAllByTestId("rtg-move-row");
    expect(rows).toHaveLength(2);
    const slotCell = rows[1].querySelectorAll("td")[3];
    expect(slotCell.textContent).toBe("—");
    expect(slotCell.textContent).not.toContain("RTG01");
    expect(within(rows[1]).queryByTestId("rtg-move-slot")).toBeNull();
    // Crane column itself still names the RTG.
    expect(rows[1].querySelectorAll("td")[2].textContent).toBe("RTG01");
    // The move with a code keeps it.
    expect(within(rows[0]).getByTestId("rtg-move-slot").textContent).toBe("BLOCK01.5.1.01");
  });

  it("shows a dash when the destination slot code is an empty string", () => {
    const payload = basePayload();
    payload.rtg_oee = rtgOee();
    payload.rtg_moves = [rtgMove({ destination_position_code: "", slot: null })];
    renderView(payload);
    const slotCell = screen.getByTestId("rtg-move-row").querySelectorAll("td")[3];
    expect(slotCell.textContent).toBe("—");
  });
});
