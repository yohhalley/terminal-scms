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
    expect(screen.getByTestId("epoch-mismatch-banner").textContent).toContain("1 epoch mismatch");
    expect(screen.getByTestId("uns-workspace").className).toContain("uns-stale");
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
    expect(await screen.findByTestId("epoch-mismatch-banner")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /execution/i }));
    const lastPane = await screen.findByTestId("last-payload-pane");
    expect(lastPane.textContent).toContain("could not be decoded");
    expect(lastPane.textContent).toContain("AQID");
    expect(screen.getByTestId("topic-inspector").textContent).toContain("Pre-reset unmarked");

    fireEvent.click(screen.getByRole("button", { name: /created/i }));
    expect(screen.getByTestId("topic-inspector").textContent).toContain("Epoch unknown");
  });
});
