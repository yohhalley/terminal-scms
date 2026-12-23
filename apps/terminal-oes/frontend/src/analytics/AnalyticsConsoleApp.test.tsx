import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsConsoleApp } from "./AnalyticsConsoleApp";
import { EtagJsonClient } from "./api";
import { formatWaitCauseChe, formatWaitCauseKind } from "./format";
import type {
  AnalyticsConfig,
  KgContainerCustodyResponse,
  KgContainerDelaysResponse,
  KgSubgraphResponse,
  KgSummaryResponse,
  KpisResponse,
  TimelineResponse,
  VisitsResponse,
} from "./types";

afterEach(() => {
  cleanup();
});

const DEFAULT_CONFIG: AnalyticsConfig = {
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

const VISITS_PAYLOAD: VisitsResponse = {
  reset_epoch: "epoch-2026-12-23",
  epochs: ["epoch-2026-12-23", "epoch-2026-12-22"],
  visits: [
    { carrier_visit_id: 42, label: "MV HORIZON V042", site_code: "SITE-A", last_status: "Working" },
  ],
};

function makeKpisPayload(overrides: Partial<KpisResponse> = {}): KpisResponse {
  return {
    meta: {
      reset_epoch: "epoch-2026-12-23",
      carrier_visit_id: 42,
      timing_profile: "realistic",
      representative: true,
      profile_label: "Realistic profile",
      computed_at_sim_ms: 420000,
      period: { start_sim_ms: 0, end_sim_ms: 420000 },
    },
    qc_oee: {
      value: 0.78,
      performance: 0.78,
      reason: null,
      sum_ideal_s: 195,
      sum_actual_s: 250,
      effective_mean_ideal_cycle_s: 65,
      ideal_label: "Dynamic ideal (telemetry)",
      definition: "P = sum(T_ideal) / sum(T_actual); T_actual includes truck waits (D-140 1B).",
      availability: "not_yet_measured",
      quality: "not_yet_measured",
      actual_basis: "includes_truck_waits",
      wait_s: 42.5,
      wait_reason: null,
      wait_by_cause: [
        { wait_cause_che: "TT01", wait_cause_kind: "tt_not_arrived", wait_s: 20.0, moves: 2 },
        { wait_cause_che: "TT02", wait_cause_kind: "tt_not_ready", wait_s: 10.5, moves: 1 },
        { wait_cause_che: "RTG01", wait_cause_kind: "landing_blocked", wait_s: 7.0, moves: 1 },
        { wait_cause_che: null, wait_cause_kind: "unknown", wait_s: 5.0, moves: 1 },
      ],
      wait_attribution_source: "events",
      speed_basis: "telemetry_reference_speeds",
      formula_version: "d139-v1",
      fallback_ideal_s: 60,
      fallback_policy: "warn_on_fallback",
      fallback_count: 1,
      fallback_warning: true,
      fallback_warning_text: "1 move used 60 s fallback ideal (computed ideal not available).",
      above_standard_count: 0,
      above_standard_warning: null,
      excluded_count: 0,
      cycle_s: 83.3,
      implied_moves_per_h: 43.2,
      moves: 3,
    },
    qc_moves: [
      {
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
        assumption_flags: ["spreader_start_assumed"],
        wait_s: 20.0,
        wait_cause_che: "TT01",
        wait_cause_kind: "tt_not_arrived",
        wait_phase: "quay_handoff",
        segments: [],
        deltas: null,
        crane_controlled_s: 70,
      },
      {
        order_id: 11,
        leg_id: 2,
        container_visit_id: 502,
        che_id: 1,
        crane: "QC01",
        move_type: "discharge",
        excluded: false,
        excluded_reason: null,
        t_ideal_s: 68,
        t_actual_s: 80,
        p: 0.85,
        above_standard: false,
        above_standard_flag: null,
        ideal_source: "formula",
        fallback_warning: false,
        fallback_warning_text: null,
        assumption_flags: [],
        wait_s: 5.0,
        wait_cause_che: null,
        wait_cause_kind: "unknown",
        wait_phase: null,
        segments: [{ name: "hoist_up", duration_s: 12.5, distance_m: 15, speed_mps: 1.2 }],
        deltas: null,
        crane_controlled_s: 75,
      },
    ],
    tt_oee: {
      gross: null,
      u: 0.72,
      pc: null,
      pc_reason: "tt_ideal_cycle_not_defined",
      availability: "not_yet_measured",
      quality: "not_yet_measured",
      net_cycle_label: "TT Net Cycle Time",
      excluded_count: 0,
      reason: null,
    },
    tt_buckets: [
      { code: "B0", label: "Excluded", seconds: 0, measured: true },
      { code: "B1", label: "Unplanned down", seconds: 0, measured: false },
      { code: "B2", label: "Planned down", seconds: 0, measured: false },
      { code: "B3", label: "Idle", seconds: 70, measured: true },
      { code: "B4", label: "Drive empty", seconds: 45, measured: true },
      { code: "B5", label: "Wait under QC", seconds: 35, measured: true },
      { code: "B6", label: "Drive laden", seconds: 60, measured: true },
      { code: "B7", label: "Wait under RTG", seconds: 40, measured: true },
    ],
    tail_idle_s: 15,
    tt_jobs: [
      {
        tt: "TT01",
        che_id: 2,
        order_id: 10,
        leg_id: 2,
        idle_before_s: 10,
        b4_s: 20,
        b5_s: 15,
        b6_s: 30,
        b7_s: 12,
        net_cycle_s: 77,
        gross_cycle_s: 87,
        excluded: false,
        excluded_reason: null,
      },
    ],
    companions: {
      dwell_so_far_s: 185,
      dwell_so_far_count: 2,
      scripted_truck_turn_time_s: null,
      scripted_truck_turn_time_label: "scripted truck",
      telemetry: null,
      tt_fuel_rates_realistic: { driving: 3.5, stationary: 1.8 },
    },
    ...overrides,
  };
}

const TIMELINE_PAYLOAD: TimelineResponse = {
  reset_epoch: "epoch-2026-12-23",
  carrier_visit_id: 42,
  entries: [
    {
      kind: "che_state",
      occurred_at: "2026-12-23T12:00:00Z",
      sim_time_ms: 10000,
      end_sim_time_ms: 45000,
      entity_type: "che",
      entity_id: 1,
      name: "working",
      che_id: 1,
      order_id: 10,
      leg_id: 1,
      session_id: "sess-1",
    },
  ],
};

const KG_SUMMARY_PAYLOAD: KgSummaryResponse = {
  reset_epoch: "epoch-2026-12-23",
  node_count: 5,
  edge_count: 4,
  counts: { Vessel: 1, Visit: 1, Container: 1, CHE: 1, Delay: 1 },
  real_delay_count: 1,
  excluded_delay_count: 0,
  total_real_delay_ms: 20000,
  top_causes: [
    {
      category: "handoff",
      cause: "tt_not_arrived",
      wait_cause_che_id: 2,
      wait_cause_che_name: "TT01",
      count: 1,
      total_duration_ms: 20000,
    },
  ],
};

const KG_SUBGRAPH_PAYLOAD: KgSubgraphResponse = {
  reset_epoch: "epoch-2026-12-23",
  nodes: [
    { key: "ep:Vessel:1", label: "Vessel", vessel_name: "MV HORIZON" },
    { key: "ep:Visit:42", label: "Visit", carrier_visit_id: 42, visit_code: "V042" },
    { key: "ep:Container:501", label: "Container", container_visit_id: 501, container_number: "TEST0000501" },
    { key: "ep:CHE:2", label: "CHE", che_id: 2, che_name: "TT01" },
    { key: "ep:Delay:99", label: "Delay", cause: "tt_not_arrived", duration_ms: 20000, excluded: false },
  ],
  edges: [
    { source: "ep:Visit:42", target: "ep:Vessel:1", type: "OF_VESSEL" },
    { source: "ep:Container:501", target: "ep:Visit:42", type: "ARRIVES_ON" },
    { source: "ep:Container:501", target: "ep:CHE:2", type: "AT_CHE" },
    { source: "ep:Container:501", target: "ep:Delay:99", type: "HAS_DELAY" },
  ],
  truncated: false,
  max_nodes: 2000,
  max_edges: 5000,
};

const KG_CUSTODY_PAYLOAD: KgContainerCustodyResponse = {
  reset_epoch: "epoch-2026-12-23",
  container: { key: "ep:Container:501", label: "Container", container_visit_id: 501, container_number: "TEST0000501" },
  visit: { key: "ep:Visit:42", label: "Visit", visit_code: "V042" },
  vessel: { key: "ep:Vessel:1", label: "Vessel", vessel_name: "MV HORIZON" },
  current_che: { key: "ep:CHE:2", label: "CHE", che_name: "TT01" },
  moves: [
    {
      key: "ep:Move:1",
      label: "Move",
      leg_id: 1,
      sim_time_ms: 15000,
      process_type: "VesselDischarge",
      process_step: "QC_TO_TT",
      from_che_name: "QC01",
      to_che_name: "TT01",
    },
  ],
};

const KG_DELAYS_PAYLOAD: KgContainerDelaysResponse = {
  reset_epoch: "epoch-2026-12-23",
  container: { key: "ep:Container:501", label: "Container", container_visit_id: 501, container_number: "TEST0000501" },
  delays: [
    {
      key: "ep:Delay:99",
      label: "Delay",
      category: "handoff",
      cause: "tt_not_arrived",
      wait_cause_kind: "tt_not_arrived",
      wait_cause_che_name: "TT01",
      process_step: "QC_TO_TT",
      duration_ms: 20000,
      excluded: false,
    },
  ],
  real_delay_count: 1,
  excluded_count: 0,
  total_delay_ms: 20000,
};

function jsonResponse(body: unknown, status = 200, etag?: string): Response {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (etag) headers.ETag = etag;
  return new Response(JSON.stringify(body), { status, headers });
}

function makeMockFetch(overrides: Record<string, () => Response | Promise<Response>> = {}) {
  return vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    for (const [pattern, handler] of Object.entries(overrides)) {
      if (url.includes(pattern)) return handler();
    }
    if (url.includes("/analytics/api/visits.json")) return jsonResponse(VISITS_PAYLOAD, 200, '"v1"');
    if (url.includes("/analytics/api/kpis.json")) return jsonResponse(makeKpisPayload(), 200, '"k1"');
    if (url.includes("/timeline.json")) return jsonResponse(TIMELINE_PAYLOAD, 200, '"t1"');
    if (url.includes("/analytics/api/graph/summary.json")) return jsonResponse(KG_SUMMARY_PAYLOAD, 200, '"s1"');
    if (url.includes("/analytics/api/graph/subgraph.json")) return jsonResponse(KG_SUBGRAPH_PAYLOAD, 200, '"g1"');
    if (url.includes("/custody.json")) return jsonResponse(KG_CUSTODY_PAYLOAD, 200, '"c1"');
    if (url.includes("/delays.json")) return jsonResponse(KG_DELAYS_PAYLOAD, 200, '"d1"');
    return jsonResponse({ error: "Not found" }, 404);
  });
}

describe("format helpers (D-140 1B)", () => {
  it("formats wait_cause_che as string or Unattributed (never 'unknown')", () => {
    expect(formatWaitCauseChe("TT01")).toBe("TT01");
    expect(formatWaitCauseChe(null)).toBe("Unattributed");
    expect(formatWaitCauseChe("")).toBe("Unattributed");
    expect(formatWaitCauseChe("unknown")).toBe("Unattributed");
  });

  it("formats all 4 wait_cause_kind enum values", () => {
    expect(formatWaitCauseKind("tt_not_arrived")).toBe("TT not arrived");
    expect(formatWaitCauseKind("tt_not_ready")).toBe("TT not ready");
    expect(formatWaitCauseKind("landing_blocked")).toBe("Landing blocked");
    expect(formatWaitCauseKind("unknown")).toBe("Unknown");
  });
});

describe("AnalyticsConsoleApp — Ops KPIs & D-140 compliance", () => {
  it("renders QC OEE P with wait beside P, all 4 wait_cause_kind values, 3A fallback warning, and K8 definition", async () => {
    const fetchMock = makeMockFetch();
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    expect((await screen.findByTestId("qc-oee-p")).textContent).toContain("78.0%");
    expect(screen.getByTestId("qc-wait-beside-p").textContent).toContain("42.5 s");
    expect(screen.getByTestId("tt-oee-u").textContent).toContain("72.0%");

    // D-140 3A: Headline fallback warning visible when fallback_count > 0
    const fallbackBanner = screen.getByTestId("fallback-warning-banner");
    expect(fallbackBanner.getAttribute("role")).toBe("alert");
    expect(fallbackBanner.textContent).toContain("60 s fallback ideal");

    // Row-level fallback badge + text
    expect(screen.getByText("60 s fallback")).toBeTruthy();
    expect(screen.getByText("Computed ideal not available")).toBeTruthy();

    // D-140 1B: Wait attribution breakdown renders all 4 wait_cause_kind labels + null wait_cause_che as Unattributed
    const waitSection = screen.getByLabelText("Wait attribution breakdown");
    expect(within(waitSection).getByText("TT01")).toBeTruthy();
    expect(within(waitSection).getByText("TT not arrived")).toBeTruthy();
    expect(within(waitSection).getByText("TT02")).toBeTruthy();
    expect(within(waitSection).getByText("TT not ready")).toBeTruthy();
    expect(within(waitSection).getByText("RTG01")).toBeTruthy();
    expect(within(waitSection).getByText("Landing blocked")).toBeTruthy();
    expect(within(waitSection).getByText("Unattributed")).toBeTruthy();
    expect(within(waitSection).getByText("Unknown")).toBeTruthy();

    // K8 definition explicitly states waits are included
    expect(screen.getByText(/T_actual includes truck waits/i)).toBeTruthy();
    // 4A realistic fuel rates
    expect(screen.getAllByText(/3\.5 L\/h/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/1\.8 L\/h/).length).toBeGreaterThan(0);
  });

  it("hides D-140 3A fallback warning when fallback_count is 0", async () => {
    const noFallback = makeKpisPayload({
      qc_oee: {
        ...makeKpisPayload().qc_oee,
        fallback_count: 0,
        fallback_warning: false,
        fallback_warning_text: null,
      },
      qc_moves: [makeKpisPayload().qc_moves[1]],
    });
    const fetchMock = makeMockFetch({
      "/analytics/api/kpis.json": () => jsonResponse(noFallback),
    });
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    expect((await screen.findByTestId("qc-oee-p")).textContent).toContain("78.0%");
    expect(screen.queryByTestId("fallback-warning-banner")).toBeNull();
  });

  it("shows explicit D-140 4A warning when timing_profile is fast / not representative", async () => {
    const fastPayload = makeKpisPayload({
      meta: {
        ...makeKpisPayload().meta,
        timing_profile: "fast",
        representative: false,
        profile_label: "Fast profile (not representative)",
      },
      qc_oee: {
        ...makeKpisPayload().qc_oee,
        performance: null,
        value: null,
        reason: "fast_profile_not_representative",
      },
    });
    const fetchMock = makeMockFetch({
      "/analytics/api/kpis.json": () => jsonResponse(fastPayload),
    });
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    const banner = await screen.findByTestId("fast-profile-warning");
    expect(banner.getAttribute("role")).toBe("alert");
    expect(banner.textContent).toMatch(/not representative/i);
    expect(screen.getAllByText(/not representative in fast mode/i).length).toBeGreaterThan(0);
  });

  it("renders degraded banner when Historian returns 503 and recovers cleanly on retry", async () => {
    let fail = true;
    const fetchMock = makeMockFetch({
      "/analytics/api/visits.json": () =>
        fail
          ? jsonResponse({ error: "Historian is not available.", reason: "historian_unavailable" }, 503)
          : jsonResponse(VISITS_PAYLOAD, 200, '"v2"'),
    });
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    const banner = await screen.findByTestId("historian-unavailable-banner");
    expect(banner.textContent).toContain("Historian unavailable");

    // Manual refresh passes AbortSignal and recovers once Historian is back
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect((await screen.findByTestId("qc-oee-p")).textContent).toContain("78.0%");
    expect(screen.queryByTestId("historian-unavailable-banner")).toBeNull();

    // Verify AbortSignal was passed on fetch calls including manual refresh
    for (const call of fetchMock.mock.calls) {
      const init = call[1] as RequestInit | undefined;
      expect(init?.signal).toBeInstanceOf(AbortSignal);
    }
  });

  it("clears cached ETag on error and clears stale error on 304 Not Modified", async () => {
    let step = 0;
    const fetchImpl = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      step += 1;
      const headers = (init?.headers ?? {}) as Record<string, string>;
      if (step === 1) {
        return jsonResponse({ ok: 1 }, 200, '"etag-1"');
      }
      if (step === 2) {
        expect(headers["If-None-Match"]).toBe('"etag-1"');
        return new Response(null, { status: 304, headers: { ETag: '"etag-1"' } });
      }
      if (step === 3) {
        return jsonResponse({ error: "down", reason: "historian_unavailable" }, 503);
      }
      // After error, If-None-Match must NOT be sent
      expect(headers["If-None-Match"]).toBeUndefined();
      return jsonResponse({ ok: 2 }, 200, '"etag-2"');
    });

    const client = new EtagJsonClient(fetchImpl as unknown as typeof fetch);
    const r1 = await client.get<{ ok: number }>("/test.json");
    expect(r1).toEqual({ kind: "ok", data: { ok: 1 } });
    const r2 = await client.get<{ ok: number }>("/test.json");
    expect(r2).toEqual({ kind: "not_modified" });
    const r3 = await client.get<{ ok: number }>("/test.json");
    expect(r3.kind).toBe("error");
    const r4 = await client.get<{ ok: number }>("/test.json");
    expect(r4).toEqual({ kind: "ok", data: { ok: 2 } });
  });
});

describe("AnalyticsConsoleApp — Knowledge Graph & Visit Timeline", () => {
  it("jumps from Analytics QC Move container button straight to KG custody & delays", async () => {
    const fetchMock = makeMockFetch();
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    const containerBtn = await screen.findByRole("button", { name: "Container #501" });
    fireEvent.click(containerBtn);

    expect((await screen.findByTestId("kg-node-count")).textContent).toContain("5");
    expect(screen.getByTestId("kg-edge-count").textContent).toContain("4");
    const detail = await screen.findByTestId("kg-container-detail");
    expect(within(detail).getByText("Container #501 Custody Chain")).toBeTruthy();
    expect(within(detail).getByText(/VesselDischarge · QC_TO_TT/)).toBeTruthy();
    expect(within(detail).getByText("Container #501 Delays")).toBeTruthy();
    expect(within(detail).getByText("TT not arrived")).toBeTruthy();
  });

  it("renders degraded KG banner when Neo4j returns 503", async () => {
    const fetchMock = makeMockFetch({
      "/analytics/api/graph/summary.json": () =>
        jsonResponse({ error: "Knowledge graph is not available.", reason: "kg_unavailable" }, 503),
    });
    render(
      <AnalyticsConsoleApp
        config={{ ...DEFAULT_CONFIG, initialTab: "kg" }}
        fetchImpl={fetchMock as unknown as typeof fetch}
      />,
    );

    const banner = await screen.findByTestId("kg-unavailable-banner");
    expect(banner.getAttribute("role")).toBe("alert");
    expect(banner.textContent).toMatch(/Knowledge Graph \(Neo4j\) unavailable/i);
  });

  it("renders Visit Timeline tab entries", async () => {
    const fetchMock = makeMockFetch();
    render(<AnalyticsConsoleApp config={DEFAULT_CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} />);

    await screen.findByTestId("qc-oee-p");
    fireEvent.click(screen.getByRole("tab", { name: "Visit Timeline" }));

    await waitFor(() => {
      expect(screen.getByText(/Visit #42 Timeline/)).toBeTruthy();
    });
    expect(screen.getAllByText("che_state").length).toBeGreaterThan(0);
    expect(screen.getByText("working")).toBeTruthy();
  });
});
