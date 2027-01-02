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
});

describe("UnsExplorerApp", () => {
  it("renders separate retained_payload and last_payload panes, topic_truncated badge, and on-demand message history", async () => {
    const orderTopic = makeTopic({
      topic: "scms/v2/demo/site1/tos/orders/12/state",
      retained: true,
      retained_payload: { source: "retained-scan", status: "RELEASED" },
      last_payload: { source: "live-stream", status: "IN_PROGRESS" },
      policy: "retained_expected",
      policy_rule: "scms.tos.order.state",
      flags: ["topic_truncated"],
      topic_truncated: true,
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/topics/messages.json")) {
        return jsonResponse({
          topic: orderTopic.topic,
          limit: 20,
          ring_size: 20,
          messages: [
            {
              received_at: "2026-12-23T11:00:00Z",
              qos: 1,
              retain: false,
              payload: { seq: 42 },
              payload_size: 10,
              payload_truncated: false,
              decode_status: "ok",
              reset_epoch: "epoch-2026-12-23",
              observed_before_restart: false,
            },
          ],
        });
      }
      return jsonResponse(makeSnapshot({ topics: [orderTopic] }), 200, { ETag: '"uns-abc"' });
    });

    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={false} initialSearch="" />);

    const rowBtn = await screen.findByRole("button", { name: /state/i });
    expect(within(rowBtn).getByText("Topic truncated")).toBeTruthy();
    fireEvent.click(rowBtn);

    const inspector = await screen.findByTestId("topic-inspector");
    expect(within(inspector).getByTestId("topic-truncated-badge")).toBeTruthy();
    const retainedPane = within(inspector).getByTestId("retained-payload-pane");
    const lastPane = within(inspector).getByTestId("last-payload-pane");
    expect(retainedPane.textContent).toContain("retained-scan");
    expect(retainedPane.textContent).not.toContain("live-stream");
    expect(lastPane.textContent).toContain("live-stream");
    expect(lastPane.textContent).not.toContain("retained-scan");

    await waitFor(() => {
      expect(within(inspector).getByTestId("recent-messages-panel").textContent).toContain('"seq": 42');
    });
  });

  it("handles 404 gracefully on recent message history fetch", async () => {
    const t = makeTopic({ topic: "scms/v2/demo/site1/tos/site/state", retained: true, last_payload: null, retained_payload: { name: "Site 1" } });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ error: "Unknown topic." }, 404);
      }
      return jsonResponse(makeSnapshot({ topics: [t] }));
    });

    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={false} initialSearch="" />);
    fireEvent.click(await screen.findByRole("button", { name: /state/i }));
    await waitFor(() => {
      expect(screen.getByTestId("recent-messages-panel").textContent).toContain("404");
    });
  });

  it("displays Sparkplug NBIRTH/DBIRTH separately from DDATA, observed: false state, and CHE related topics", async () => {
    const spObserved = makeTopic({
      topic: "spBv1.0/SCMS/DDATA/SIM/QC-1",
      kind: "sparkplug",
      policy: "not_retained_expected",
      che: { tos_che_id: 4, name: "QC-01", sparkplug_device_id: "QC-1" },
      sparkplug: {
        message_type: "DDATA",
        group_id: "SCMS",
        node_id: "SIM",
        device_id: "QC-1",
        seq: 7,
        timestamp: 1734951600000,
        observed: true,
        online: true,
        last_birth: {
          message_type: "DBIRTH",
          received_at: "2026-12-23T10:10:00Z",
          metrics: [{ name: "bdSeq", datatype: "Int64", value: 1 }],
        },
        last_data: {
          message_type: "DDATA",
          received_at: "2026-12-23T10:59:00Z",
          metrics: [{ name: "", alias: 11, datatype: "Double", value: 14.5 }],
        },
        metrics: [
          { name: "bdSeq", datatype: "Int64", value: 1 },
          { name: "", alias: 11, datatype: "Double", value: 14.5 },
        ],
      },
    });
    const spUnobserved = makeTopic({
      topic: "spBv1.0/SCMS/DBIRTH/SIM/RTG-2",
      kind: "sparkplug",
      flags: ["not_observed"],
      sparkplug: {
        message_type: "DBIRTH",
        group_id: "SCMS",
        node_id: "SIM",
        device_id: "RTG-2",
        seq: null,
        timestamp: null,
        observed: false,
        online: false,
        last_birth: null,
        last_data: null,
        metrics: [],
      },
    });
    const scmsChe = makeTopic({
      topic: "scms/v2/demo/site1/oes/equipment/4/state-changed",
      kind: "scms",
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      return jsonResponse(makeSnapshot({ topics: [spObserved, spUnobserved, scmsChe] }));
    });

    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={false} initialSearch="" />);

    const qcBtn = await screen.findByRole("button", { name: /QC-1/i });
    fireEvent.click(qcBtn);
    const birthSection = await screen.findByTestId("sparkplug-birth-section");
    const dataSection = await screen.findByTestId("sparkplug-data-section");
    expect(birthSection.textContent).toContain("Last DBIRTH");
    expect(birthSection.textContent).toContain("bdSeq");
    expect(dataSection.textContent).toContain("Last DDATA");
    expect(dataSection.textContent).toContain("(alias 11)");
    expect(screen.getByTestId("che-identity-panel").textContent).toContain("QC-01");
    expect(screen.getByTestId("che-identity-panel").textContent).toContain(scmsChe.topic);

    // Switch to unobserved Sparkplug device
    fireEvent.click(screen.getByRole("button", { name: /RTG-2/i }));
    expect(screen.getByTestId("sparkplug-panel").textContent).toContain("Not observed since subscriber start");
  });

  it("renders broker-down degraded states: 200 stale, 200 warming, 503 broker_unavailable, and truncated banner", async () => {
    // 1. 200 stale + warming + truncated
    const staleFetch = vi.fn(async () =>
      jsonResponse(
        makeSnapshot({
          broker: {
            connected: false,
            stale: true,
            heartbeat_at: "2026-12-23T10:40:00Z",
            subscriber_started_at: "2026-12-23T10:00:00Z",
            retained_scan_at: "2026-12-23T10:39:55Z",
          },
          warming: true,
          truncated: true,
          truncated_counts: { topics_evicted: 4 },
          topics: [makeTopic({ topic: "scms/v2/e/s/unknown/x", policy: "unknown", epoch_status: "mismatch", flags: ["epoch_mismatch"] })],
        }),
      ),
    );
    const { unmount } = render(<UnsExplorerApp config={CONFIG} fetchImpl={staleFetch} syncUrl={false} initialSearch="" />);
    expect(await screen.findByTestId("stale-banner")).toBeTruthy();
    expect(screen.getByTestId("warming-banner")).toBeTruthy();
    expect(screen.getByTestId("truncated-banner").textContent).toContain("topics_evicted=4");
    const earlier = screen.getByRole("button", { name: "Earlier runs (1)" });
    expect(screen.queryByTestId("epoch-mismatch-banner")).toBeNull();
    expect(screen.getByTestId("uns-workspace").className).toContain("uns-stale");
    fireEvent.click(earlier);
    expect(within(screen.getByTestId("topic-tree-list")).getByText("Unclassified")).toBeTruthy();
    unmount();

    // 2. 503 broker_unavailable
    const offlineFetch = vi.fn(async () => jsonResponse({ reason: "broker_unavailable" }, 503));
    render(<UnsExplorerApp config={CONFIG} fetchImpl={offlineFetch} syncUrl={false} initialSearch="" />);
    expect(await screen.findByTestId("broker-offline-banner")).toBeTruthy();
    expect(screen.getByTestId("topic-tree-list").textContent).toContain("Broker offline");
  });

  it("sends ETag If-None-Match on refresh and resets ETag when server filters change", async () => {
    const seenRequests: { url: string; ifNoneMatch: string | null }[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = (init?.headers || {}) as Record<string, string>;
      seenRequests.push({ url, ifNoneMatch: headers["If-None-Match"] || null });
      if (headers["If-None-Match"] === '"uns-e1"') {
        return new Response(null, { status: 304 });
      }
      return jsonResponse(makeSnapshot({ topics: [] }), 200, { ETag: '"uns-e1"' });
    });

    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={false} initialSearch="" />);
    await waitFor(() => expect(seenRequests.length).toBe(1));
    expect(seenRequests[0].ifNoneMatch).toBeNull();

    // Manual refresh sends If-None-Match and receives 304
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(seenRequests.length).toBe(2));
    expect(seenRequests[1].ifNoneMatch).toBe('"uns-e1"');

    // Toggling Retained only changes URL and clears ETag
    fireEvent.click(screen.getByLabelText("Retained only"));
    await waitFor(() => expect(seenRequests.length).toBe(3));
    expect(seenRequests[2].url).toContain("retained_only=1");
    expect(seenRequests[2].ifNoneMatch).toBeNull();
  });
  it("shows session-expired banner on 302 redirect and supports Pause/Resume", async () => {
    const redirectFetch = vi.fn(async () => new Response(null, { status: 302, headers: { Location: "/login/" } }));
    const { unmount } = render(<UnsExplorerApp config={CONFIG} fetchImpl={redirectFetch} syncUrl={false} initialSearch="" />);
    expect(await screen.findByTestId("session-expired-banner")).toBeTruthy();
    unmount();

    let calls = 0;
    const okFetch = vi.fn(async () => {
      calls += 1;
      return jsonResponse(makeSnapshot({ topics: [] }));
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={okFetch} syncUrl={false} initialSearch="" />);
    await waitFor(() => expect(calls).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(screen.getByText("Paused")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Resume" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Resume" }));
    await waitFor(() => expect(calls).toBe(2));
  });

  it("shows undecodable payload warning, pre_reset_unmarked, and epoch_unknown states", async () => {
    const badTopic = makeTopic({
      topic: "scms/v2/demo/site1/oes/orders/9/execution",
      decode_status: "undecodable",
      last_payload: { raw_base64: "AQID" },
      epoch_status: "pre_reset_unmarked",
      reset_epoch: null,
      flags: ["undecodable", "pre_reset_unmarked"],
    });
    const unknownEpochTopic = makeTopic({
      topic: "scms/v2/demo/site1/tos/site/created",
      epoch_status: "epoch_unknown",
      reset_epoch: null,
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: badTopic.topic, limit: 20, ring_size: 20, messages: [] });
      }
      return jsonResponse(makeSnapshot({ topics: [badTopic, unknownEpochTopic] }));
    });

    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock} syncUrl={false} initialSearch="" />);
    fireEvent.click(await screen.findByRole("button", { name: "Earlier runs (1)" }));
    fireEvent.click(screen.getByRole("button", { name: /execution/i }));
    const lastPane = await screen.findByTestId("last-payload-pane");
    expect(lastPane.textContent).toContain("could not be decoded");
    expect(lastPane.textContent).toContain("AQID");
    const technical = screen.getByTestId("topic-inspector").querySelector("details.uns-inspector-technical") as HTMLDetailsElement;
    expect(technical.open).toBe(false);
    expect(technical.textContent).toContain("Pre-reset unmarked");

    fireEvent.click(screen.getByRole("button", { name: "All" }));
    expect(screen.queryByTestId("topic-inspector")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /created/i }));
    expect(screen.getByTestId("topic-inspector").textContent).toContain("Epoch unknown");
  });

  // ---- QA PR #188 follow-ups (m-1 .. m-4) --------------------------------------------------

  it("m-1: clears a transient 500 error banner when the next poll returns 304, and re-fetches fully after a 503", async () => {
    const topicA = makeTopic({ topic: "scms/v2/demo/site1/tos/orders/77/state" });
    let call = 0;
    const seen: (string | null)[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      call += 1;
      seen.push(((init?.headers || {}) as Record<string, string>)["If-None-Match"] || null);
      if (call === 1) return jsonResponse(makeSnapshot({ topics: [topicA] }), 200, { ETag: '"e1"' });
      if (call === 2) return jsonResponse({ error: "boom" }, 500);
      if (call === 3) {
        // The server answers 304 Not Modified (the transient 500 came from a proxy).
        return new Response(null, { status: 304 });
      }
      if (call === 4) return jsonResponse({ reason: "broker_unavailable" }, 503);
      // After the 503 the poller must drop its ETag, so the server sends the full snapshot.
      return seen[4] ? new Response(null, { status: 304 }) : jsonResponse(makeSnapshot({ topics: [topicA] }), 200, { ETag: '"e1"' });
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    expect(await screen.findByRole("button", { name: /orders\/77/i })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText(/Could not refresh UNS snapshot \(HTTP 500\)/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /orders\/77/i })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(call).toBe(3));
    await waitFor(() => expect(screen.queryByText(/Could not refresh UNS snapshot/)).toBeNull());
    expect(screen.getByRole("button", { name: /orders\/77/i })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByTestId("broker-offline-banner")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(call).toBe(5));
    expect(seen[4]).toBeNull();
    await waitFor(() => expect(screen.queryByTestId("broker-offline-banner")).toBeNull());
    expect(await screen.findByRole("button", { name: /orders\/77/i })).toBeTruthy();
  });

  it("m-4 M07: a 304 Not Modified keeps the rendered topic list", async () => {
    const topics = [
      makeTopic({ topic: "scms/v2/demo/site1/tos/orders/1/state" }),
      makeTopic({ topic: "scms/v2/demo/site1/tos/orders/2/state" }),
    ];
    let call = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      call += 1;
      if (call === 1) return jsonResponse(makeSnapshot({ topics }), 200, { ETag: '"keep"' });
      return new Response(null, { status: 304 });
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    const tree = await screen.findByTestId("topic-tree-list");
    expect(within(tree).getByRole("button", { name: /orders\/1/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(call).toBe(2));
    await new Promise((r) => setTimeout(r, 10));
    expect(within(screen.getByTestId("topic-tree-list")).getByRole("button", { name: /orders\/1/i })).toBeTruthy();
    expect(within(screen.getByTestId("topic-tree-list")).getByRole("button", { name: /orders\/2/i })).toBeTruthy();
  });

  it("m-4 M01: 200 -> 503 clears the previously rendered snapshot (a later 304 cannot bring it back)", async () => {
    let call = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      call += 1;
      if (call === 1) {
        return jsonResponse(makeSnapshot({ topics: [makeTopic({ topic: "scms/v2/demo/site1/tos/orders/5/state" })] }), 200, { ETag: '"s"' });
      }
      if (call === 2) return jsonResponse({ reason: "broker_unavailable" }, 503);
      return new Response(null, { status: 304 });
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    expect(await screen.findByRole("button", { name: /orders\/5/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByTestId("broker-offline-banner")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /orders\/5/i })).toBeNull();
    expect(screen.getByTestId("topic-tree-list").textContent).toContain("Broker offline");
    // Broker answers 304: with the snapshot cleared, the old topic must not reappear.
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(call).toBe(3));
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.queryByRole("button", { name: /orders\/5/i })).toBeNull();
  });

  it("m-4 M13: topic_truncated delivered only via flags shows the Topic truncated badge", async () => {
    const flagged = makeTopic({ topic: "scms/v2/demo/site1/tos/orders/8/state", flags: ["topic_truncated"] });
    expect(flagged.topic_truncated).toBeUndefined();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      return jsonResponse(makeSnapshot({ topics: [flagged] }));
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    const row = await screen.findByRole("button", { name: /orders\/8/i });
    expect(within(row).getByText("Topic truncated")).toBeTruthy();
    fireEvent.click(row);
    const inspector = await screen.findByTestId("topic-inspector");
    expect(within(inspector).getByTestId("topic-truncated-badge")).toBeTruthy();
  });

  it("m-4 M06/M12: not_observed badge in the topic row and the warning banner in the Sparkplug panel", async () => {
    const unobserved = makeTopic({
      topic: "spBv1.0/SCMS/DBIRTH/SIM/RTG-9",
      kind: "sparkplug",
      flags: [],
      sparkplug: {
        message_type: "DBIRTH", group_id: "SCMS", node_id: "SIM", device_id: "RTG-9",
        seq: null, timestamp: null, observed: false, online: false,
        last_birth: null, last_data: null, metrics: [],
      },
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      return jsonResponse(makeSnapshot({ topics: [unobserved] }));
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    const row = await screen.findByRole("button", { name: /RTG-9/i });
    expect(within(row).getByText("Not observed")).toBeTruthy();
    fireEvent.click(row);
    const panel = await screen.findByTestId("sparkplug-panel");
    expect(within(panel).getByText(/no birth or data message has arrived yet/)).toBeTruthy();
    expect(within(panel).queryByText("Offline")).toBeNull();
  });

  it("m-2: manual Refresh history passes an AbortSignal and aborts the previous in-flight history fetch", async () => {
    const topicA = makeTopic({ topic: "scms/v2/demo/site1/tos/orders/3/state" });
    const historySignals: (AbortSignal | undefined)[] = [];
    const pending: ((r: Response) => void)[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/topics/messages.json")) {
        historySignals.push(init?.signal ?? undefined);
        if (historySignals.length === 1) {
          return jsonResponse({ topic: topicA.topic, limit: 20, ring_size: 20, messages: [] });
        }
        return new Promise<Response>((resolve) => pending.push(resolve));
      }
      return jsonResponse(makeSnapshot({ topics: [topicA] }));
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    fireEvent.click(await screen.findByRole("button", { name: /orders\/3/i }));
    const refresh = await screen.findByRole("button", { name: "Refresh history" });
    await waitFor(() => expect(historySignals.length).toBe(1));

    fireEvent.click(refresh);
    await waitFor(() => expect(historySignals.length).toBe(2));
    expect(historySignals[1]).toBeInstanceOf(AbortSignal);
    expect(historySignals[1]?.aborted).toBe(false);

    fireEvent.click(refresh);
    await waitFor(() => expect(historySignals.length).toBe(3));
    expect(historySignals[1]?.aborted).toBe(true);
    expect(historySignals[2]?.aborted).toBe(false);

    // The stale second request resolves late with an error status; it must be ignored.
    pending[0](jsonResponse({ error: "late" }, 500));
    pending[1](jsonResponse({
      topic: topicA.topic, limit: 20, ring_size: 20,
      messages: [{ received_at: "2026-12-23T11:00:00Z", qos: 1, retain: false, payload: { fresh: "history" }, payload_size: 9, payload_truncated: false, decode_status: "ok", reset_epoch: null, observed_before_restart: false }],
    }));
    const panel = screen.getByTestId("recent-messages-panel");
    await waitFor(() => expect(panel.textContent).toContain('"fresh": "history"'));
    expect(panel.textContent).not.toContain("Failed to load messages");
  });

  it("m-3: Offline / death quick filter shows NDEATH/DDEATH, offline Sparkplug entities and STATE OFFLINE", async () => {
    const sp = (message_type: string, observed: boolean, online: boolean) => ({
      message_type, group_id: "SCMS", node_id: "SIM", device_id: "QC-1",
      seq: 1, timestamp: null, observed, online, last_birth: null, last_data: null, metrics: [],
    });
    const topics = [
      makeTopic({ topic: "spBv1.0/SCMS/NDEATH/SIM", kind: "sparkplug", sparkplug: sp("NDEATH", true, false) }),
      makeTopic({ topic: "spBv1.0/SCMS/DDEATH/SIM/QC-1", kind: "sparkplug", sparkplug: sp("DDEATH", true, false) }),
      makeTopic({ topic: "spBv1.0/STATE/TERMINAL-OES", kind: "sparkplug_host_state", retained: true, retained_payload: { text: "OFFLINE" }, last_payload: { text: "OFFLINE" } }),
      makeTopic({ topic: "spBv1.0/STATE/OTHER-HOST", kind: "sparkplug_host_state", retained: true, retained_payload: { text: "ONLINE" }, last_payload: { text: "ONLINE" } }),
      makeTopic({ topic: "spBv1.0/SCMS/DDATA/SIM/QC-1", kind: "sparkplug", sparkplug: sp("DDATA", true, true) }),
      makeTopic({ topic: "scms/v2/demo/site1/tos/orders/4/state" }),
    ];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/topics/messages.json")) {
        return jsonResponse({ topic: "", limit: 20, ring_size: 20, messages: [] });
      }
      return jsonResponse(makeSnapshot({ topics }));
    });
    render(<UnsExplorerApp config={CONFIG} fetchImpl={fetchMock as unknown as typeof fetch} syncUrl={false} initialSearch="" />);
    const tree = await screen.findByTestId("topic-tree-list");
    await within(tree).findByRole("button", { name: /orders\/4/i });
    fireEvent.click(screen.getByRole("button", { name: "Offline / death" }));
    await waitFor(() => {
      const list = screen.getByTestId("topic-tree-list");
      expect(within(list).queryByRole("button", { name: /orders\/4/i })).toBeNull();
    });
    const list = screen.getByTestId("topic-tree-list");
    expect(list.querySelector('[data-topic="spBv1.0/SCMS/NDEATH/SIM"]')).toBeTruthy();
    expect(list.querySelector('[data-topic="spBv1.0/SCMS/DDEATH/SIM/QC-1"]')).toBeTruthy();
    expect(list.querySelector('[data-topic="spBv1.0/STATE/TERMINAL-OES"]')).toBeTruthy();
    expect(list.querySelector('[data-topic="spBv1.0/STATE/OTHER-HOST"]')).toBeNull();
    expect(list.querySelector('[data-topic="spBv1.0/SCMS/DDATA/SIM/QC-1"]')).toBeNull();
  });
});
