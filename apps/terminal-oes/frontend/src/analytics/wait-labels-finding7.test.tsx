import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsConsoleApp } from "./AnalyticsConsoleApp";
import type {
  AnalyticsConfig,
  KgContainerDelaysResponse,
  KgSummaryResponse,
  KpisResponse,
  VisitsResponse,
} from "./types";

// D-151 / walkthrough finding 7: the KPI wait is time the QC waits for a truck,
// while the Knowledge Graph delays are time the truck waits for a crane. The
// labels should say so: "QC waiting for truck" and "truck waiting for crane".

afterEach(() => {
  cleanup();
});

const CONFIG: AnalyticsConfig = {
  initialTab: "kpis",
  urls: {
    visits: "/analytics/api/visits.json",
    kpis: "/analytics/api/kpis.json",
    timelineBase: "/analytics/api/visits/",
    kgSummary: "/analytics/api/graph/summary.json",
    kgSubgraph: "/analytics/api/graph/subgraph.json",
    kgContainersBase: "/analytics/api/graph/containers/",
  },
  pollMs: 0,
};

const VISITS: VisitsResponse = {
  reset_epoch: "epoch-2026-12-27",
  epochs: ["epoch-2026-12-27"],
  visits: [{ carrier_visit_id: 1, label: "V001", site_code: "SITE-A", last_status: "In Operation" }],
};

function kpis(waitS: number | null = 0): KpisResponse {
  return {
    meta: {
      reset_epoch: "epoch-2026-12-27",
      carrier_visit_id: 1,
      timing_profile: "realistic",
      representative: true,
      profile_label: "Realistic profile",
      computed_at_sim_ms: 300000,
      period: { start_sim_ms: 0, end_sim_ms: 300000 },
    },
    qc_oee: {
      value: 0.935,
      performance: 0.935,
      reason: null,
      sum_ideal_s: 180,
      sum_actual_s: 193,
      effective_mean_ideal_cycle_s: 60,
      ideal_label: "Ideal (per move)",
      definition: "P = sum(T_ideal) / sum(T_actual)",
      availability: "not_yet_measured",
      quality: "not_yet_measured",
      actual_basis: "includes_truck_waits",
      wait_s: waitS,
      wait_reason: waitS === null ? "wait_phases_not_recorded" : null,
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
      cycle_s: 64.2,
      implied_moves_per_h: 56.1,
      moves: 4,
    },
    qc_moves: [],
    tt_oee: {
      gross: 1,
      u: 1,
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

const KG_SUMMARY: KgSummaryResponse = {
  reset_epoch: "epoch-2026-12-27",
  node_count: 125,
  edge_count: 176,
  counts: {},
  real_delay_count: 6,
  excluded_delay_count: 0,
  total_real_delay_ms: 135000,
  top_causes: [
    { category: "wait_at_qc", cause: "wait_at_qc", wait_cause_che_id: 1, wait_cause_che_name: "QC01", count: 3, total_duration_ms: 110200 },
  ],
};

const KG_DELAYS: KgContainerDelaysResponse = {
  reset_epoch: "epoch-2026-12-27",
  container: { key: "cv:1:20", label: "Container", container_visit_id: 20 },
  delays: [
    {
      key: "delay:1:1",
      label: "Delay",
      category: "wait_at_qc",
      cause: "wait_at_qc",
      duration_ms: 37000,
      owner_che_name: "TT04",
      wait_cause_che_name: "QC01",
      excluded: false,
    },
  ],
  real_delay_count: 1,
  excluded_count: 0,
  total_delay_ms: 37000,
};

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

function mockFetch(kpiPayload: KpisResponse) {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/visits.json")) return json(VISITS);
    if (url.includes("/kpis.json")) return json(kpiPayload);
    if (url.includes("/graph/summary.json")) return json(KG_SUMMARY);
    if (url.includes("/graph/subgraph.json")) return json({ reset_epoch: "epoch-2026-12-27", nodes: [], edges: [], truncated: false, max_nodes: 100, max_edges: 200 });
    if (url.includes("/delays")) return json(KG_DELAYS);
    if (url.includes("/custody")) {
      return json({ reset_epoch: "epoch-2026-12-27", container: KG_DELAYS.container, visit: null, vessel: null, current_che: null, moves: [] });
    }
    return new Response("not found", { status: 404 });
  });
}

describe("Walkthrough finding 7 — wait labels", () => {
  it("labels the KPI wait beside P as QC waiting for truck", async () => {
    render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    const wait = await screen.findByTestId("qc-wait-beside-p");
    expect(wait.textContent).toBe("0.0 s");
    const card = screen.getByRole("region", { name: "QC OEE Performance" });
    expect(within(card).getByText(/QC waiting for truck/i)).toBeTruthy();
    expect(within(card).queryByText("Total wait (in T_actual)")).toBeNull();
  });

  it("keeps the QC waiting for truck label when wait phases are not recorded", async () => {
    render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={mockFetch(kpis(null)) as unknown as typeof fetch} />);
    const card = await screen.findByRole("region", { name: "QC OEE Performance" });
    await waitFor(() => expect(within(card).getByTestId("qc-wait-beside-p").textContent).toBe("—"));
    expect(within(card).getByText(/QC waiting for truck/i).textContent).toMatch(/wait phases not recorded/i);
  });

  it("labels Knowledge Graph delays as truck waiting for crane", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    const summaryCard = screen.getByTestId("kg-node-count").closest("section") ?? document.body;
    expect(within(summaryCard as HTMLElement).getByText(/truck waiting for crane/i)).toBeTruthy();

    const topCauses = screen.getByRole("region", { name: "Top delay causes in Knowledge Graph" });
    expect(within(topCauses).getByText(/truck waiting for crane/i)).toBeTruthy();

    const input = screen.getByLabelText(/container/i);
    fireEvent.change(input, { target: { value: "20" } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect container" }));
    const delays = await screen.findByRole("region", { name: "Container delays" });
    await within(delays).findByText("37.0 s");
    expect(within(delays).getByText(/truck waiting for crane/i)).toBeTruthy();
  });
});
