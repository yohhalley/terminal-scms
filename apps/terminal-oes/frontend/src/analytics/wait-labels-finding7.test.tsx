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
// labelled "QC waiting for truck". Knowledge Graph delays are labelled per row by
// cause (TL review m-1): wait_at_qc / wait_at_rtg read "Truck waiting for crane",
// waiting_for_tt reads "Crane waiting for truck", and excluded or other causes get
// no such label. The card-level badges and the summary suffix are removed.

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
    { category: "real_delay", cause: "wait_at_qc", wait_cause_che_id: 1, wait_cause_che_name: "QC01", count: 3, total_duration_ms: 110200 },
    { category: "real_delay", cause: "wait_at_rtg", wait_cause_che_id: 3, wait_cause_che_name: "RTG01", count: 2, total_duration_ms: 40000 },
    { category: "real_delay", cause: "waiting_for_tt", wait_cause_che_id: 5, wait_cause_che_name: "TT02", count: 1, total_duration_ms: 8000 },
    { category: "real_delay", cause: "operational_wait", wait_cause_che_id: null, wait_cause_che_name: "RTG02", count: 1, total_duration_ms: 1000 },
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
    {
      key: "delay:1:2",
      label: "Delay",
      category: "real_delay",
      cause: "wait_at_rtg",
      wait_cause_kind: "waiting_for_rtg",
      duration_ms: 12000,
      owner_che_name: "TT05",
      wait_cause_che_name: "RTG01",
      excluded: false,
    },
    {
      key: "delay:1:3",
      label: "Delay",
      category: "real_delay",
      cause: "waiting_for_tt",
      wait_cause_kind: "waiting_for_tt",
      duration_ms: 8000,
      owner_che_name: "QC01",
      wait_cause_che_name: "TT02",
      excluded: false,
    },
  ],
  real_delay_count: 3,
  excluded_count: 0,
  total_delay_ms: 37000,
};

const KG_DELAYS_WITH_EXCLUDED: KgContainerDelaysResponse = {
  ...KG_DELAYS,
  delays: [
    ...KG_DELAYS.delays,
    {
      key: "delay:skip:1",
      label: "Delay",
      category: "synthetic_skip",
      cause: "synthetic_skip",
      wait_cause_kind: "synthetic_skip",
      duration_ms: 0,
      owner_che_name: "TT04",
      wait_cause_che_name: "QC01",
      excluded: true,
      excluded_reason: "step_skipped",
    },
    {
      // Excluded simulator failure. Its cause is the failure event, so it gets no wait label.
      key: "delay:fail:1",
      label: "Delay",
      category: "simulator_failure",
      cause: "leg_failed",
      wait_cause_kind: "simulator_failure",
      duration_ms: 0,
      owner_che_name: "RTG01",
      excluded: true,
      excluded_reason: "leg_failed",
    },
    {
      // Adversarial: an excluded row whose cause text equals a real wait cause must still get no wait label.
      key: "delay:fail:2",
      label: "Delay",
      category: "simulator_failure",
      cause: "waiting_for_tt",
      wait_cause_kind: "simulator_failure",
      duration_ms: 0,
      owner_che_name: "QC02",
      excluded: true,
      excluded_reason: "handoff_exception",
    },
  ],
  excluded_count: 5,
};
KG_DELAYS_WITH_EXCLUDED.delays.push(
  {
    // Defensive: flagged excluded even though its category is real_delay.
    key: "delay:excl:4",
    label: "Delay",
    category: "real_delay",
    cause: "wait_at_qc",
    wait_cause_kind: "waiting_for_qc",
    duration_ms: 0,
    owner_che_name: "TT06",
    excluded: true,
  },
  {
    // Defensive: a synthetic skip category without the excluded flag.
    key: "delay:excl:5",
    label: "Delay",
    category: "synthetic_skip",
    cause: "wait_at_rtg",
    duration_ms: 0,
    owner_che_name: "TT07",
    excluded: false,
  },
);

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
    if (url.includes("/delays")) return json(url.includes("include_excluded=true") ? KG_DELAYS_WITH_EXCLUDED : KG_DELAYS);
    if (url.includes("/custody")) {
      return json({ reset_epoch: "epoch-2026-12-27", container: KG_DELAYS.container, visit: null, vessel: null, current_che: null, moves: [] });
    }
    return new Response("not found", { status: 404 });
  });
}

async function inspectContainer() {
  const input = screen.getByLabelText(/container/i);
  fireEvent.change(input, { target: { value: "20" } });
  fireEvent.click(screen.getByRole("button", { name: "Inspect container" }));
  const delays = await screen.findByRole("region", { name: "Container delays" });
  await within(delays).findByText("37.0 s");
}

function rowFor(region: HTMLElement, text: string): HTMLElement {
  const cell = within(region).getByText(text);
  const row = cell.closest("tr");
  if (!row) throw new Error("no row for " + text);
  return row;
}

describe("Walkthrough finding 7 — wait labels", () => {
  it("labels the KPI wait beside P as exactly 'QC waiting for truck (in T_actual)'", async () => {
    render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    const wait = await screen.findByTestId("qc-wait-beside-p");
    expect(wait.textContent).toBe("0.0 s");
    expect(wait.nextElementSibling?.textContent).toBe("QC waiting for truck (in T_actual)");
    const card = screen.getByRole("region", { name: "QC OEE Performance" });
    expect(within(card).queryByText(/Total wait/i)).toBeNull();
    expect(within(card).queryByText(/^Wait time$/i)).toBeNull();
  });

  it("keeps the QC waiting for truck label when wait phases are not recorded", async () => {
    render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={mockFetch(kpis(null)) as unknown as typeof fetch} />);
    const card = await screen.findByRole("region", { name: "QC OEE Performance" });
    const wait = within(card).getByTestId("qc-wait-beside-p");
    await waitFor(() => expect(wait.textContent).toBe("—"));
    expect(wait.nextElementSibling?.textContent).toBe("QC waiting for truck: wait phases not recorded");
    expect(within(card).queryByText(/Total wait/i)).toBeNull();
    expect(within(card).queryByText(/^Wait time$/i)).toBeNull();
  });

  it("uses the QC waiting for truck fallback label, not 'Wait time', when wait_s is null for another reason", async () => {
    const payload = kpis(null);
    payload.qc_oee.wait_reason = null;
    render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={mockFetch(payload) as unknown as typeof fetch} />);
    const card = await screen.findByRole("region", { name: "QC OEE Performance" });
    const wait = within(card).getByTestId("qc-wait-beside-p");
    await waitFor(() => expect(wait.textContent).toBe("—"));
    expect(wait.nextElementSibling?.textContent).toBe("QC waiting for truck");
    expect(within(card).queryByText(/^Wait time$/i)).toBeNull();
    expect(within(card).queryByText(/Total wait/i)).toBeNull();
  });

  it("drops the card-level KG wait labels and the summary suffix", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    const summaryCard = screen.getByRole("region", { name: "Knowledge graph summary" });
    expect(within(summaryCard).getByText("6 real / 0 excl. delays")).toBeTruthy();
    expect(within(summaryCard).queryByText(/waiting for (crane|truck)/i)).toBeNull();

    const topCauses = screen.getByRole("region", { name: "Top delay causes in Knowledge Graph" });
    const topHead = topCauses.querySelector(".an-card-head") as HTMLElement;
    expect(within(topHead).queryByText(/waiting for (crane|truck)/i)).toBeNull();

    await inspectContainer();
    const delays = screen.getByRole("region", { name: "Container delays" });
    const delaysHead = delays.querySelector(".an-card-head") as HTMLElement;
    expect(within(delaysHead).queryByText(/waiting for (crane|truck)/i)).toBeNull();
  });

  it("labels each truck-wait cause (wait_at_qc, wait_at_rtg) 'Truck waiting for crane' on its own row", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    const topCauses = screen.getByRole("region", { name: "Top delay causes in Knowledge Graph" });
    expect(within(rowFor(topCauses, "QC01")).getByText("Truck waiting for crane")).toBeTruthy();
    expect(within(rowFor(topCauses, "RTG01")).getByText("Truck waiting for crane")).toBeTruthy();

    await inspectContainer();
    const delays = screen.getByRole("region", { name: "Container delays" });
    expect(within(rowFor(delays, "37.0 s")).getByText("Truck waiting for crane")).toBeTruthy();
    expect(within(rowFor(delays, "12.0 s")).getByText("Truck waiting for crane")).toBeTruthy();
  });

  it("labels a crane-wait delay (waiting_for_tt) 'Crane waiting for truck', not 'Truck waiting for crane'", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    const topCauses = screen.getByRole("region", { name: "Top delay causes in Knowledge Graph" });
    const craneRow = rowFor(topCauses, "TT02");
    expect(within(craneRow).getByText("Crane waiting for truck")).toBeTruthy();
    expect(within(craneRow).queryByText("Truck waiting for crane")).toBeNull();

    await inspectContainer();
    const delays = screen.getByRole("region", { name: "Container delays" });
    const craneDelay = rowFor(delays, "8.0 s");
    expect(within(craneDelay).getByText("Waiting for TT")).toBeTruthy();
    expect(within(craneDelay).getByText("Crane waiting for truck")).toBeTruthy();
    expect(within(craneDelay).queryByText("Truck waiting for crane")).toBeNull();
  });

  it("gives excluded delays (synthetic skip and simulator failure) no truck/crane wait label", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    fireEvent.click(screen.getByLabelText("Include excluded delays"));
    await inspectContainer();
    const delays = screen.getByRole("region", { name: "Container delays" });
    await within(delays).findByText("Synthetic skip");
    const skip = rowFor(delays, "Synthetic skip");
    expect(within(skip).getByText("Excluded")).toBeTruthy();
    expect(within(skip).queryByText(/^(Truck waiting for crane|Crane waiting for truck)$/)).toBeNull();

    // Simulator failures render their wait_cause_kind ("simulator_failure") in the Cause column.
    const failures = within(delays).getAllByText("simulator_failure").map((c) => c.closest("tr") as HTMLElement);
    expect(failures).toHaveLength(2);
    expect(within(failures[0]).getByText("RTG01")).toBeTruthy();
    expect(within(failures[1]).getByText("QC02")).toBeTruthy();
    for (const owner of ["TT06", "TT07"]) {
      const row = rowFor(delays, owner);
      expect(within(row).queryByText(/^(Truck waiting for crane|Crane waiting for truck)$/)).toBeNull();
    }
    for (const failure of failures) {
      expect(within(failure).getByText("Excluded")).toBeTruthy();
      expect(within(failure).queryByText(/^(Truck waiting for crane|Crane waiting for truck)$/)).toBeNull();
    }
  });

  it("gives an unknown delay cause no truck/crane wait label", async () => {
    render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: "kg" }} fetchImpl={mockFetch(kpis(0)) as unknown as typeof fetch} />);
    await screen.findByTestId("kg-node-count");
    const topCauses = screen.getByRole("region", { name: "Top delay causes in Knowledge Graph" });
    expect(within(rowFor(topCauses, "RTG02")).queryByText(/^(Truck waiting for crane|Crane waiting for truck)$/)).toBeNull();
  });
});
