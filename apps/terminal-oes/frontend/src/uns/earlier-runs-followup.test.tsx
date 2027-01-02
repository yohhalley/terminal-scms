import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { UnsExplorerApp } from "./UnsExplorerApp";
import type { UnsExplorerConfig, UnsSnapshot, UnsTopic } from "./types";

const CONFIG: UnsExplorerConfig = {
  snapshot_url: "/uns/api/snapshot.json",
  messages_url: "/uns/api/topics/messages.json",
  interval_ms: 60000,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function makeTopic(overrides: Partial<UnsTopic> & { topic: string }): UnsTopic {
  return {
    kind: "scms",
    retained: false,
    retained_checked_at: "2026-12-23T11:00:00Z",
    retained_payload: null,
    last_payload: { status: "IDLE" },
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
    reset_epoch: "run-current",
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
    current_reset_epoch: "run-current",
    current_reset_epoch_since: "2026-12-23T23:05:00Z",
    truncated: false,
    truncated_counts: {},
    topics: [],
    ...overrides,
  };
}

const CHE = { tos_che_id: 4, name: "QC-01", sparkplug_device_id: "QC-1" };

function topics(): UnsTopic[] {
  return [
    makeTopic({ topic: "spBv1.0/SCMS/DDATA/SIM/QC-1", kind: "sparkplug", che: CHE, epoch_status: "match", reset_epoch: "run-current" }),
    makeTopic({ topic: "scms/current/match", epoch_status: "match", reset_epoch: "run-current" }),
    makeTopic({ topic: "scms/v2/demo/site1/oes/equipment/4/state-changed", che: CHE, epoch_status: "mismatch", reset_epoch: "run-old", flags: ["epoch_mismatch"] }),
    makeTopic({ topic: "scms/old/pre-reset", epoch_status: "pre_reset_unmarked", reset_epoch: null, flags: ["pre_reset_unmarked"] }),
  ];
}

function setup(initial: UnsSnapshot = makeSnapshot({ topics: topics() }), search = "") {
  let snapshot = initial;
  const requests: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    requests.push(url);
    if (url.includes("/topics/messages.json")) {
      return jsonResponse({
        topic: "scms/v2/demo/site1/oes/equipment/4/state-changed",
        limit: 20,
        ring_size: 20,
        messages: [{
          received_at: "2026-12-22T11:00:00Z", qos: 1, retain: false,
          payload: { note: "earlier history" }, payload_size: 10, payload_truncated: false,
          decode_status: "ok", reset_epoch: "run-old", observed_before_restart: false,
        }],
      });
    }
    const epoch = new URL(url, "http://localhost").searchParams.get("reset_epoch");
    if (epoch) {
      return jsonResponse({ ...snapshot, topics: snapshot.topics.filter((t) => t.reset_epoch === epoch) });
    }
    return jsonResponse(snapshot);
  });
  render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={true} initialSearch={search} />);
  return { requests, set: (next: UnsSnapshot) => { snapshot = next; } };
}

function rows(): string[] {
  return Array.from(screen.getByTestId("topic-tree-list").querySelectorAll("[data-topic]"))
    .map((el) => el.getAttribute("data-topic") || "").sort();
}

async function loaded() {
  await screen.findByText(/Topics:/);
  await waitFor(() => expect(screen.queryByText("Loading UNS topics…")).toBeNull());
}

function earlierButton(): HTMLElement {
  return screen.getByRole("button", { name: /^Earlier runs/ });
}

function epochField(): HTMLInputElement {
  return screen.getByLabelText("Reset epoch (server)") as HTMLInputElement;
}

function simulateMadrid() {
  const madrid = new Intl.DateTimeFormat("en-GB", {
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
  const OriginalDateTimeFormat = Intl.DateTimeFormat;
  vi.spyOn(Intl, "DateTimeFormat").mockImplementation(function (locales?: Intl.LocalesArgument, options?: Intl.DateTimeFormatOptions) {
    return new OriginalDateTimeFormat(locales, { ...options, timeZone: "Europe/Madrid" });
  } as unknown as typeof Intl.DateTimeFormat);
}

beforeEach(() => {
  simulateMadrid();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", window.location.pathname);
});

describe("UNS earlier runs follow-up", () => {
  it("switches to Earlier runs when the advanced epoch field names a run other than the current one", async () => {
    setup();
    await loaded();
    expect(earlierButton().getAttribute("aria-pressed")).toBe("false");
    fireEvent.change(epochField(), { target: { value: "run-old" } });
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("true"));
    await waitFor(() => expect(rows()).toEqual(["scms/v2/demo/site1/oes/equipment/4/state-changed"]));
    expect(new URLSearchParams(window.location.search).get("quick")).toBe("earlier_runs");
    expect(new URLSearchParams(window.location.search).get("reset_epoch")).toBe("run-old");
  });

  it("returns to the current run when the advanced epoch field is cleared or names the current run", async () => {
    setup();
    await loaded();
    fireEvent.change(epochField(), { target: { value: "run-old" } });
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("true"));

    fireEvent.change(epochField(), { target: { value: "run-current" } });
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("false"));
    await waitFor(() => expect(rows()).toEqual(["scms/current/match", "spBv1.0/SCMS/DDATA/SIM/QC-1"]));

    fireEvent.click(earlierButton());
    expect(earlierButton().getAttribute("aria-pressed")).toBe("true");
    fireEvent.change(epochField(), { target: { value: "" } });
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("false"));
  });

  it("opens Earlier runs for an old link that names an earlier epoch", async () => {
    setup(undefined, "?reset_epoch=run-old");
    await loaded();
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("true"));
    expect(rows()).toEqual(["scms/v2/demo/site1/oes/equipment/4/state-changed"]);
  });

  it("marks a related earlier-run topic with the Earlier run badge", async () => {
    setup();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: /QC-1/ }));
    const related = await screen.findByRole("button", { name: /equipment\/4\/state-changed/ });
    expect(within(related).getByText("Earlier run")).toBeTruthy();
  });

  it("says No run recorded when there is no current run and no start time", async () => {
    setup(makeSnapshot({ current_reset_epoch: null, current_reset_epoch_since: null, topics: topics() }));
    await loaded();
    expect(screen.getByTestId("current-run-started").textContent).toBe("No run recorded");
  });

  it("adds the short local zone label to the run start, including daylight saving time", async () => {
    setup();
    await loaded();
    expect(screen.getByTestId("current-run-started").textContent).toBe("Run started 2026-12-24 00:05:00 CET");
    cleanup();
    setup(makeSnapshot({ current_reset_epoch: "run-current", current_reset_epoch_since: "2027-07-02T08:15:00Z", topics: topics() }));
    await loaded();
    expect(screen.getByTestId("current-run-started").textContent).toBe("Run started 2027-07-02 10:15:00 CEST");
  });

  it("clears the inspector when the selected topic leaves the current run view", async () => {
    const ctl = setup();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: /current\/match/ }));
    expect(await screen.findByTestId("topic-inspector")).toBeTruthy();

    fireEvent.click(earlierButton());
    await waitFor(() => expect(screen.queryByTestId("topic-inspector")).toBeNull());
    // Returning to the previous view does not reopen the cleared topic.
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    expect(screen.queryByTestId("topic-inspector")).toBeNull();
    fireEvent.click(earlierButton());
    expect(screen.getByText(/Select a topic from the tree/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /equipment\/4\/state-changed/ }));
    expect(await screen.findByTestId("topic-inspector")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(screen.queryByTestId("topic-inspector")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: /current\/match/ }));
    expect(await screen.findByTestId("topic-inspector")).toBeTruthy();
    ctl.set(makeSnapshot({
      current_reset_epoch: "run-next",
      topics: topics().map((t) => t.topic === "scms/current/match"
        ? { ...t, epoch_status: "mismatch", reset_epoch: "run-current", flags: ["epoch_mismatch"] }
        : t),
    }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(screen.queryByTestId("topic-inspector")).toBeNull());
  });

  it("keeps the inspector when search hides the selected topic", async () => {
    setup();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: /current\/match/ }));
    expect(await screen.findByTestId("topic-inspector")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Search topics / CHE / flags"), { target: { value: "no-such-topic" } });
    expect(rows()).toEqual([]);
    expect(screen.getByTestId("topic-inspector")).toBeTruthy();
  });

  it("switches the run view when a related topic belongs to the other view", async () => {
    setup();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: /QC-1/ }));
    const related = await screen.findByRole("button", { name: /equipment\/4\/state-changed/ });
    fireEvent.click(related);
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("true"));
    expect(rows()).toContain("scms/v2/demo/site1/oes/equipment/4/state-changed");
    const inspector = await screen.findByTestId("topic-inspector");
    expect(inspector.querySelector(".uns-topic-title")?.textContent).toBe("scms/v2/demo/site1/oes/equipment/4/state-changed");
    expect(new URLSearchParams(window.location.search).get("quick")).toBe("earlier_runs");

    const relatedCurrent = within(screen.getByTestId("che-identity-panel")).getByRole("button", { name: /DDATA\/SIM\/QC-1/ });
    expect(within(relatedCurrent).queryByText("Earlier run")).toBeNull();
    fireEvent.click(relatedCurrent);
    await waitFor(() => expect(earlierButton().getAttribute("aria-pressed")).toBe("false"));
    expect(rows()).toContain("spBv1.0/SCMS/DDATA/SIM/QC-1");
    expect(screen.getByTestId("topic-inspector").querySelector(".uns-topic-title")?.textContent).toBe("spBv1.0/SCMS/DDATA/SIM/QC-1");
    expect(new URLSearchParams(window.location.search).get("quick")).toBeNull();
  });

  it("keeps inspector epoch details inside collapsed technical details", async () => {
    setup();
    await loaded();
    fireEvent.click(earlierButton());
    fireEvent.click(screen.getByRole("button", { name: /equipment\/4\/state-changed/ }));
    const inspector = await screen.findByTestId("topic-inspector");
    await waitFor(() => expect(within(inspector).getByTestId("recent-messages-panel").textContent).toContain("earlier history"));

    const details = within(inspector).getByText("Technical details").closest("details");
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(details!.textContent).toContain("run-old");

    const visible = inspector.cloneNode(true) as HTMLElement;
    visible.querySelectorAll("details").forEach((d) => {
      const summary = d.querySelector("summary");
      d.replaceWith(summary ? summary.cloneNode(true) : document.createTextNode(""));
    });
    expect(visible.textContent).not.toMatch(/epoch/i);
    expect(visible.textContent).not.toContain("run-old");

    const time = within(inspector).getByText("2026-12-22 11:00:00 UTC");
    expect(time.getAttribute("title")).toContain("run-old");
    expect(within(inspector).queryByText(/epoch: run-old/)).toBeNull();
  });
});
