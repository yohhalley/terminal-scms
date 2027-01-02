import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AnalyticsConsoleApp } from "./AnalyticsConsoleApp";
import { runStartedLabel } from "./format";
import type { AnalyticsConfig, VisitsResponse } from "./types";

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

const CURRENT = "run-alpha";
const MIDDLE = "run-beta";
const OLD = "run-gamma";
const UNDATED = "run-delta";

// epochs is ordered by the latest message; epoch_runs is ordered by the first message.
const EPOCHS = [CURRENT, OLD, MIDDLE, UNDATED];
const RUNS = [
  { reset_epoch: MIDDLE, first_message_at: "2027-01-01T23:40:09Z" },
  { reset_epoch: CURRENT, first_message_at: "2027-01-01T23:10:05Z" },
  { reset_epoch: OLD, first_message_at: "2026-12-31T08:07:03Z" },
  { reset_epoch: UNDATED, first_message_at: null },
];

function visitsPayload(selected: string | null, withTimes = true, empty = false): VisitsResponse {
  const epoch = selected || CURRENT;
  const base: VisitsResponse = {
    reset_epoch: epoch,
    epochs: EPOCHS,
    visits: empty ? [] : [{ carrier_visit_id: 42, label: "MV TEST", site_code: null, last_status: null }],
  };
  if (!withTimes) return base;
  return {
    ...base,
    reset_epoch_first_message_at: RUNS.find((r) => r.reset_epoch === epoch)?.first_message_at ?? null,
    epoch_runs: RUNS,
  } as VisitsResponse;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function setup(
  payload: (selected: string | null) => VisitsResponse = (s) => visitsPayload(s),
  tab: AnalyticsConfig["initialTab"] = "kpis",
) {
  const requests: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    requests.push(url);
    const parsed = new URL(url, "http://localhost");
    const epoch = parsed.searchParams.get("reset_epoch");
    if (parsed.pathname.endsWith("/visits.json")) return json(payload(epoch));
    if (parsed.pathname.endsWith("/graph/summary.json")) {
      return json({
        reset_epoch: epoch || CURRENT,
        node_count: 1, edge_count: 0, counts: { Vessel: 1 },
        real_delay_count: 0, excluded_delay_count: 0, total_real_delay_ms: 0, top_causes: [],
      });
    }
    if (parsed.pathname.endsWith("/graph/subgraph.json")) {
      return json({ reset_epoch: epoch || CURRENT, nodes: [], edges: [], truncated: false, max_nodes: 2000, max_edges: 5000 });
    }
    return json({ error: { reason: "not_found", message: "Not found" } }, 404);
  });
  render(<AnalyticsConsoleApp config={{ ...CONFIG, initialTab: tab }} fetchImpl={fetchMock as unknown as typeof fetch} />);
  return requests;
}

function picker(): HTMLSelectElement {
  return screen.getByRole("combobox", { name: "Run" }) as HTMLSelectElement;
}

function options(): { value: string; text: string; title: string }[] {
  return Array.from(picker().options).map((o) => ({ value: o.value, text: o.textContent || "", title: o.title }));
}

async function loadedPicker() {
  await waitFor(() => {
    const selects = document.querySelectorAll(".an-controls select");
    expect((selects[0] as HTMLSelectElement).options.length).toBe(EPOCHS.length + 1);
  });
  return picker();
}

function simulateLocalOffset(minutes: number) {
  const OriginalDateTimeFormat = Intl.DateTimeFormat;
  const zone = minutes === -480 ? "America/Los_Angeles" : "Europe/Madrid";
  vi.spyOn(Intl, "DateTimeFormat").mockImplementation(function (locales?: Intl.LocalesArgument, options?: Intl.DateTimeFormatOptions) {
    return new OriginalDateTimeFormat(locales, { ...options, timeZone: zone });
  } as unknown as typeof Intl.DateTimeFormat);
  const local = (d: Date) => new Date(d.getTime() + minutes * 60000);
  vi.spyOn(Date.prototype, "getFullYear").mockImplementation(function (this: Date) { return local(this).getUTCFullYear(); });
  vi.spyOn(Date.prototype, "getMonth").mockImplementation(function (this: Date) { return local(this).getUTCMonth(); });
  vi.spyOn(Date.prototype, "getDate").mockImplementation(function (this: Date) { return local(this).getUTCDate(); });
  vi.spyOn(Date.prototype, "getHours").mockImplementation(function (this: Date) { return local(this).getUTCHours(); });
  vi.spyOn(Date.prototype, "getMinutes").mockImplementation(function (this: Date) { return local(this).getUTCMinutes(); });
  vi.spyOn(Date.prototype, "getSeconds").mockImplementation(function (this: Date) { return local(this).getUTCSeconds(); });
}

beforeEach(() => {
  simulateLocalOffset(60);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Analytics run start labels", () => {
  it("labels each run by looking up its own first message when epoch_runs has a different order", async () => {
    setup();
    await loadedPicker();
    expect(options()).toEqual([
      { value: "", text: "Run started 2027-01-02 00:10 CET (current)", title: "Reset epoch: run-alpha" },
      { value: CURRENT, text: "Run started 2027-01-02 00:10 CET (current)", title: "Reset epoch: run-alpha" },
      { value: OLD, text: "Run started 2026-12-31 09:07 CET", title: "Reset epoch: run-gamma" },
      { value: MIDDLE, text: "Run started 2027-01-02 00:40 CET", title: "Reset epoch: run-beta" },
      { value: UNDATED, text: "Run started: unknown", title: "Reset epoch: run-delta" },
    ]);
    expect(picker().title).toBe("Reset epoch: run-alpha");
    const controls = document.querySelector(".an-controls") as HTMLElement;
    expect(controls.textContent).not.toMatch(/epoch/i);
    for (const ep of EPOCHS) expect(controls.textContent).not.toContain(ep);
  });

  it("keeps the current run marked and sends unchanged reset_epoch parameters after selecting another run", async () => {
    const requests = setup();
    const select = await loadedPicker();
    expect(requests).toContain("/analytics/api/visits.json");
    await waitFor(() => expect(requests.some((u) => u.includes("/kpis.json?carrier_visit=42&reset_epoch=run-alpha"))).toBe(true));

    fireEvent.change(select, { target: { value: MIDDLE } });
    await waitFor(() => expect(requests).toContain("/analytics/api/visits.json?reset_epoch=run-beta"));
    await waitFor(() => expect(requests.some((u) => u.includes("/kpis.json?carrier_visit=42&reset_epoch=run-beta"))).toBe(true));
    await waitFor(() => expect(picker().title).toBe("Reset epoch: run-beta"));
    expect(options().filter((o) => o.text.includes("(current)")).map((o) => o.value)).toEqual(["", CURRENT]);
    expect(options()[0].text).toBe("Run started 2027-01-02 00:10 CET (current)");

    fireEvent.click(screen.getByRole("tab", { name: "Visit Timeline" }));
    await waitFor(() => expect(requests.some((u) => u.includes("/timeline") && u.includes("reset_epoch=run-beta"))).toBe(true));

    fireEvent.change(picker(), { target: { value: "" } });
    await waitFor(() => expect(picker().value).toBe(""));
    await waitFor(() => expect(picker().title).toBe("Reset epoch: run-alpha"));
  });

  it("shows the short time-zone label for the run's own date, including daylight saving time", async () => {
    // Use Europe/Madrid's offset at each instant, so summer uses CEST (UTC+2), not the fixed winter offset.
    vi.restoreAllMocks();
    const OriginalDateTimeFormat = Intl.DateTimeFormat;
    vi.spyOn(Intl, "DateTimeFormat").mockImplementation(function (locales?: Intl.LocalesArgument, options?: Intl.DateTimeFormatOptions) {
      return new OriginalDateTimeFormat(locales, { ...options, timeZone: "Europe/Madrid" });
    } as unknown as typeof Intl.DateTimeFormat);
    const madrid = new OriginalDateTimeFormat("en-GB", {
      timeZone: "Europe/Madrid",
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
      hourCycle: "h23",
    });
    const part = (d: Date, type: Intl.DateTimeFormatPartTypes) =>
      Number(madrid.formatToParts(d).find((p) => p.type === type)?.value);
    vi.spyOn(Date.prototype, "getFullYear").mockImplementation(function (this: Date) { return part(this, "year"); });
    vi.spyOn(Date.prototype, "getMonth").mockImplementation(function (this: Date) { return part(this, "month") - 1; });
    vi.spyOn(Date.prototype, "getDate").mockImplementation(function (this: Date) { return part(this, "day"); });
    vi.spyOn(Date.prototype, "getHours").mockImplementation(function (this: Date) { return part(this, "hour"); });
    vi.spyOn(Date.prototype, "getMinutes").mockImplementation(function (this: Date) { return part(this, "minute"); });
    vi.spyOn(Date.prototype, "getSeconds").mockImplementation(function (this: Date) { return part(this, "second"); });
    const winter: VisitsResponse = { reset_epoch: CURRENT, epochs: [CURRENT], visits: [] };
    Object.assign(winter, {
      reset_epoch_first_message_at: "2027-01-02T08:15:00Z",
      epoch_runs: [{ reset_epoch: CURRENT, first_message_at: "2027-01-02T08:15:00Z" }],
    });
    const summer: VisitsResponse = { reset_epoch: CURRENT, epochs: [CURRENT], visits: [] };
    Object.assign(summer, {
      reset_epoch_first_message_at: "2027-07-02T08:15:00Z",
      epoch_runs: [{ reset_epoch: CURRENT, first_message_at: "2027-07-02T08:15:00Z" }],
    });
    expect(runStartedLabel(winter, CURRENT, CURRENT)).toBe("Run started 2027-01-02 09:15 CET (current)");
    expect(runStartedLabel(summer, CURRENT, "other")).toBe("Run started 2027-07-02 10:15 CEST");
    expect(runStartedLabel({ ...winter, reset_epoch_first_message_at: null, epoch_runs: null }, CURRENT, CURRENT))
      .toBe("Run started: unknown (current)");
  });

  it("uses the browser's local time zone", async () => {
    vi.restoreAllMocks();
    simulateLocalOffset(-480);
    setup();
    await loadedPicker();
    expect(options().find((o) => o.value === CURRENT)?.text).toBe("Run started 2027-01-01 15:10 PST (current)");
    expect(options().find((o) => o.value === MIDDLE)?.text).toBe("Run started 2027-01-01 15:40 PST");
  });

  it("falls back to unknown without showing raw epochs when the new fields are missing", async () => {
    setup((s) => visitsPayload(s, false, true));
    await loadedPicker();
    expect(options().map((o) => o.text)).toEqual([
      "Run started: unknown (current)",
      "Run started: unknown (current)",
      "Run started: unknown",
      "Run started: unknown",
      "Run started: unknown",
    ]);
    expect(options().map((o) => o.title)).toEqual([
      "Reset epoch: run-alpha",
      "Reset epoch: run-alpha",
      "Reset epoch: run-gamma",
      "Reset epoch: run-beta",
      "Reset epoch: run-delta",
    ]);
    expect(await screen.findByText("Select a run and carrier visit above to inspect QC/TT OEE and waits.")).toBeTruthy();
    const page = document.querySelector(".an-shell") as HTMLElement;
    expect(page.textContent).not.toMatch(/epoch/i);
    for (const ep of EPOCHS) expect(page.textContent).not.toContain(ep);
  });

  it("falls back to unknown for null, absent and invalid first-message times", async () => {
    setup(() => ({
      reset_epoch: CURRENT,
      epochs: EPOCHS,
      visits: [],
      reset_epoch_first_message_at: null,
      epoch_runs: [
        { reset_epoch: MIDDLE, first_message_at: "not-a-date" },
        { reset_epoch: OLD, first_message_at: "2026-12-31T08:07:03Z" },
        { reset_epoch: CURRENT, first_message_at: null },
      ],
    } as unknown as VisitsResponse));
    await loadedPicker();
    expect(options().map((o) => o.text)).toEqual([
      "Run started: unknown (current)",
      "Run started: unknown (current)",
      "Run started 2026-12-31 09:07 CET",
      "Run started: unknown",
      "Run started: unknown",
    ]);
  });

  it("uses reset_epoch_first_message_at for the corresponding run when epoch_runs is absent", async () => {
    setup((s) => ({
      ...visitsPayload(s, false),
      reset_epoch_first_message_at: s === OLD ? "2026-12-31T08:07:03Z" : "2027-01-01T23:10:05Z",
    } as VisitsResponse));
    await loadedPicker();
    expect(options()[0].text).toBe("Run started 2027-01-02 00:10 CET (current)");
    expect(options().find((o) => o.value === OLD)?.text).toBe("Run started: unknown");

    fireEvent.change(picker(), { target: { value: OLD } });
    await waitFor(() => expect(options().find((o) => o.value === OLD)?.text).toBe("Run started 2026-12-31 09:07 CET"));
    expect(options()[0].text).toBe("Run started: unknown (current)");
  });

  it("shows the run start in the Knowledge Graph summary instead of the epoch", async () => {
    const requests = setup((s) => visitsPayload(s), "kg");
    await loadedPicker();
    const summary = await screen.findByRole("region", { name: "Knowledge graph summary" });
    const badge = await within(summary).findByText("Run started 2027-01-02 00:10 CET (current)");
    expect(badge.getAttribute("title")).toBe("Reset epoch: run-alpha");
    expect(within(document.body).getByText("No real delays projected in this run.")).toBeTruthy();

    fireEvent.change(picker(), { target: { value: OLD } });
    await waitFor(() => expect(requests.some((u) => u.includes("/graph/summary.json") && u.includes("reset_epoch=run-gamma"))).toBe(true));
    await waitFor(() => {
      const current = screen.getByRole("region", { name: "Knowledge graph summary" });
      expect(within(current).getByText("Run started 2026-12-31 09:07 CET").getAttribute("title")).toBe("Reset epoch: run-gamma");
    });
  });

  it("shows the unknown fallback in the Knowledge Graph when times are missing", async () => {
    setup((s) => visitsPayload(s, false), "kg");
    await loadedPicker();
    const summary = await screen.findByRole("region", { name: "Knowledge graph summary" });
    expect((await within(summary).findByText("Run started: unknown (current)")).getAttribute("title")).toBe("Reset epoch: run-alpha");
    expect(document.querySelector(".an-shell")!.textContent).not.toMatch(/epoch/i);
  });
});
