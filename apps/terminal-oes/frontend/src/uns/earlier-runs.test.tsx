import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { UnsExplorerApp } from "./UnsExplorerApp";
import type { UnsExplorerConfig, UnsSnapshot, UnsTopic } from "./types";

const CONFIG: UnsExplorerConfig = {
  snapshot_url: "/uns/api/snapshot.json",
  messages_url: "/uns/api/topics/messages.json",
  interval_ms: 60000,
};

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function makeTopic(overrides: Partial<UnsTopic> & { topic: string }): UnsTopic {
  return {
    kind: "scms",
    retained: false,
    retained_checked_at: "2026-12-23T11:00:00Z",
    retained_payload: null,
    last_payload: { event: "state-changed", status: "IDLE" },
    last_qos: 1,
    message_count: 3,
    first_seen_at: "2026-12-23T10:50:00Z",
    last_seen_at: "2026-12-23T11:00:00Z",
    observed_before_restart: false,
    decode_status: "ok",
    payload_truncated: false,
    payload_size: 48,
    policy: "not_retained_expected",
    policy_rule: "scms.oes.equipment.state_changed",
    reset_epoch: "epoch-2026-12-23",
    epoch_status: "match",
    flags: [],
    che: null,
    sparkplug: null,
    ...overrides,
  };
}

function makeSnapshot(overrides: Partial<UnsSnapshot> = {}): UnsSnapshot {
  return {
    generated_at: "2026-12-23T11:00:05Z",
    broker: {
      connected: true,
      stale: false,
      heartbeat_at: "2026-12-23T11:00:04Z",
      subscriber_started_at: "2026-12-23T10:00:00Z",
      retained_scan_at: "2026-12-23T11:00:00Z",
    },
    warming: false,
    current_reset_epoch: "epoch-2026-12-23",
    current_reset_epoch_since: "2026-12-23T10:05:00Z",
    truncated: false,
    truncated_counts: {},
    topics: [],
    ...overrides,
  };

}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", window.location.pathname);
});

// Simulate the browser's local time zone with a fixed offset from UTC.
function simulateLocalOffset(minutes: number) {
  const zone = ({ [-480]: "America/Los_Angeles", 60: "Europe/Madrid", 540: "Asia/Tokyo", 0: "UTC" } as Record<number, string>)[minutes];
  const OriginalDateTimeFormat = Intl.DateTimeFormat;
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

function topics(): UnsTopic[] {
  return [
    makeTopic({ topic: "scms/current/match", epoch_status: "match", reset_epoch: "run-current" }),
    makeTopic({ topic: "scms/current/unknown", epoch_status: "epoch_unknown", reset_epoch: null, kind: "sparkplug" }),
    makeTopic({ topic: "scms/current/none", epoch_status: "none", reset_epoch: null, last_payload: null }),
    makeTopic({ topic: "scms/old/mismatch", epoch_status: "mismatch", reset_epoch: "run-old", flags: ["epoch_mismatch", "undecodable"], policy: "unknown", retained: true }),
    makeTopic({ topic: "scms/old/pre-reset", epoch_status: "pre_reset_unmarked", reset_epoch: null, flags: ["pre_reset_unmarked"] }),
  ];
}

function setup(initial: UnsSnapshot = makeSnapshot({
  current_reset_epoch: "run-current",
  current_reset_epoch_since: "2026-12-23T23:05:00Z",
  topics: topics(),
}), search = "", syncUrl = false) {
  let snapshot = initial;
  const requests: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    requests.push(url);
    if (url.includes("/topics/messages.json")) {
      return jsonResponse({
        topic: "scms/old/mismatch", limit: 20, ring_size: 20,
        messages: [{
          received_at: "2026-12-22T11:00:00Z", qos: 1, retain: false,
          payload: { note: "earlier history" }, payload_size: 10, payload_truncated: false,
          decode_status: "ok", reset_epoch: "run-old", observed_before_restart: false,
        }],
      });
    }
    return jsonResponse(snapshot);
  });
  if (syncUrl) window.history.replaceState(null, "", window.location.pathname + search);
  render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={syncUrl} initialSearch={search} />);
  return { requests, set: (next: UnsSnapshot) => { snapshot = next; } };
}

function rows(): string[] {
  return Array.from(screen.getByTestId("topic-tree-list").querySelectorAll("[data-topic]"))
    .map((el) => el.getAttribute("data-topic") || "").sort();
}

function row(name: string): HTMLElement {
  const el = Array.from(screen.getByTestId("topic-tree-list").querySelectorAll<HTMLElement>("[data-topic]"))
    .find((e) => e.getAttribute("data-topic") === name);
  if (!el) throw new Error("Topic not shown: " + name);
  return el;
}

const CURRENT = ["scms/current/match", "scms/current/none", "scms/current/unknown"];
const EARLIER = ["scms/old/mismatch", "scms/old/pre-reset"];

async function loaded() {
  await screen.findByText(/Topics:/);
  await waitFor(() => expect(screen.queryByText("Loading UNS topics…")).toBeNull());
}

describe("UNS Explorer earlier runs", () => {
  it("shows only current-run topics by default, keeping match, epoch_unknown and none", async () => {
    setup();
    await loaded();
    expect(rows()).toEqual(CURRENT);
    fireEvent.click(screen.getByRole("button", { name: "Flat" }));
    expect(rows()).toEqual(CURRENT);
    expect(screen.getByRole("heading", { level: 2, name: "Topics (3)" })).toBeTruthy();
  });

  it("replaces the epoch filters and banner with a counted Earlier runs filter", async () => {
    setup();
    await loaded();
    const filter = screen.getByRole("button", { name: /^Earlier runs\s*\(2\)$/ });
    expect(filter.getAttribute("aria-pressed")).toBe("false");
    expect(screen.queryByRole("button", { name: /Epoch mismatch|Pre-reset unmarked|Show epoch mismatches|Show pre-reset unmarked/i })).toBeNull();
    expect(screen.queryByTestId("epoch-mismatch-banner")).toBeNull();

    fireEvent.click(filter);
    expect(filter.getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual(EARLIER);
    for (const name of EARLIER) {
      expect(within(row(name)).getAllByText("Earlier run")).toHaveLength(1);
    }
    fireEvent.click(screen.getByRole("button", { name: "Flat" }));
    expect(rows()).toEqual(EARLIER);
    expect(within(row("scms/old/mismatch")).getByText("Earlier run")).toBeTruthy();
    expect(within(row("scms/old/mismatch")).getByText("Undecodable")).toBeTruthy();

    fireEvent.click(filter);
    expect(filter.getAttribute("aria-pressed")).toBe("false");
    expect(rows()).toEqual(CURRENT);
  });

  it("shows a zero count when there are no earlier-run topics", async () => {
    setup(makeSnapshot({ topics: [makeTopic({ topic: "scms/current/match" })] }));
    await loaded();
    expect(screen.getByRole("button", { name: /^Earlier runs\s*\(0\)$/ })).toBeTruthy();
    expect(rows()).toEqual(["scms/current/match"]);
  });

  it("keeps earlier-run topics out of search and other quick filters", async () => {
    setup();
    await loaded();
    fireEvent.change(screen.getByLabelText("Search topics / CHE / flags"), { target: { value: "old" } });
    expect(rows()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: /^Earlier runs/ }));
    expect(rows()).toEqual(EARLIER);
    fireEvent.change(screen.getByLabelText("Search topics / CHE / flags"), { target: { value: "mismatch" } });
    expect(rows()).toEqual(["scms/old/mismatch"]);
    fireEvent.change(screen.getByLabelText("Search topics / CHE / flags"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Undecodable" }));
    expect(rows()).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Unclassified" }));
    expect(rows()).toEqual([]);
  });

  it("removes epoch ids and epoch wording from the normal view and keeps them in technical details", async () => {
    simulateLocalOffset(60);
    setup();
    await loaded();
    const run = screen.getByTestId("current-run-started");
    expect(run.textContent).toBe("Run started 2026-12-24 00:05:00 CET");
    expect(run.getAttribute("title")).toContain("run-current");

    const shell = document.querySelector(".uns-shell") as HTMLElement;
    const clone = shell.cloneNode(true) as HTMLElement;
    clone.querySelectorAll("details").forEach((d) => {
      const summary = d.querySelector("summary");
      d.replaceWith(summary ? summary.cloneNode(true) : document.createTextNode(""));
    });
    expect(clone.textContent).not.toMatch(/epoch/i);
    expect(clone.textContent).not.toContain("run-current");

    fireEvent.click(screen.getByRole("button", { name: /^Earlier runs/ }));
    expect(screen.getByTestId("topic-tree-list").textContent).not.toMatch(/epoch/i);
    expect(screen.getByTestId("topic-tree-list").textContent).not.toContain("run-old");

    fireEvent.click(row("scms/old/mismatch"));
    const inspector = await screen.findByTestId("topic-inspector");
    expect(inspector.querySelector("details.uns-inspector-technical")?.textContent).toContain("run-old");
    expect(inspector.textContent).toContain("Earlier run");
    await waitFor(() => expect(within(inspector).getByTestId("recent-messages-panel").textContent).toContain("earlier history"));
    const visibleInspector = inspector.cloneNode(true) as HTMLElement;
    visibleInspector.querySelectorAll("details").forEach((d) => {
      const summary = d.querySelector("summary");
      d.replaceWith(summary ? summary.cloneNode(true) : document.createTextNode(""));
    });
    expect(visibleInspector.textContent).not.toMatch(/epoch/i);
    expect(visibleInspector.textContent).not.toContain("run-old");
  });

  it.each([
    ["UTC-8", -480, "Run started 2026-12-23 15:05:00 PST"],
    ["UTC+9", 540, "Run started 2026-12-24 08:05:00 GMT+9"],
    ["UTC", 0, "Run started 2026-12-23 23:05:00 UTC"],
  ])("formats the run start in the browser time zone %s", async (_tz, offset, expected) => {
    simulateLocalOffset(offset);
    setup();
    await loaded();
    expect(screen.getByTestId("current-run-started").textContent).toBe(expected);
  });

  it("does not fall back to showing the epoch id when no run start time is available", async () => {
    setup(makeSnapshot({ current_reset_epoch: "run-current", current_reset_epoch_since: null, topics: topics() }));
    await loaded();
    const run = screen.getByTestId("current-run-started");
    expect(run.textContent).toBe("Run start time unavailable");
    expect(run.getAttribute("title")).toContain("run-current");
  });

  it("moves the reset epoch field into collapsed advanced options and keeps server filters working", async () => {
    const { requests } = setup();
    await loaded();
    const field = screen.getByLabelText("Reset epoch (server)");
    const details = field.closest("details");
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(details!.querySelector("summary")!.textContent).toBe("Advanced options");
    expect(details!.querySelector("summary")!.textContent).not.toMatch(/epoch/i);

    fireEvent.click(screen.getByLabelText("Retained only"));
    await waitFor(() => expect(requests.some((u) => u.includes("retained_only=1"))).toBe(true));
    fireEvent.click(screen.getByLabelText("Anomalies only"));
    await waitFor(() => expect(requests.some((u) => u.includes("anomalies_only=1") && u.includes("retained_only=1"))).toBe(true));
    fireEvent.change(field, { target: { value: "run-old" } });
    await waitFor(() => expect(requests.some((u) => u.includes("reset_epoch=run-old"))).toBe(true));
    expect(requests.some((u) => u.includes("/snapshot.json") && u.includes("earlier_runs"))).toBe(false);
  });

  it("restores an earlier-run epoch from the advanced filter when Earlier runs is selected", async () => {
    setup(makeSnapshot({
      current_reset_epoch: "run-current",
      topics: [topics()[3]],
    }), "?reset_epoch=run-old&quick=earlier_runs");
    await loaded();
    const field = screen.getByLabelText("Reset epoch (server)") as HTMLInputElement;
    expect(field.value).toBe("run-old");
    expect(field.closest("details")!.open).toBe(true);
    expect(rows()).toEqual(["scms/old/mismatch"]);
  });

  it.each(["earlier_runs", "epoch_mismatch", "pre_reset_unmarked"])("opens Earlier runs from ?quick=%s and clears back to the current run", async (quick) => {
    setup(undefined, "?quick=" + quick, true);
    await loaded();
    expect(rows()).toEqual(EARLIER);
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("quick")).toBe("earlier_runs"));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(rows()).toEqual(CURRENT);
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("moves topics behind Earlier runs when a refresh reports a new run", async () => {
    const ctl = setup(makeSnapshot({ current_reset_epoch: "run-current", topics: [topics()[0]] }));
    await loaded();
    expect(rows()).toEqual(["scms/current/match"]);
    ctl.set(makeSnapshot({
      current_reset_epoch: "run-next",
      topics: [{ ...topics()[0], epoch_status: "mismatch", flags: ["epoch_mismatch"] }],
    }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /^Earlier runs\s*\(1\)$/ })).toBeTruthy());
    expect(rows()).toEqual([]);
  });
});
