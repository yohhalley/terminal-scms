import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { UnsExplorerApp } from "./UnsExplorerApp";
import type { UnsExplorerConfig, UnsSnapshot, UnsTopic } from "./types";

// D-151 / walkthrough finding 13: UNS "Recent messages" stayed on
// "Loading recent messages…" because the default fetchImpl
// (window.fetch.bind(window)) was a new function on every render, so each
// snapshot refresh restarted and aborted the history load.

const CONFIG: UnsExplorerConfig = {
  snapshot_url: "/uns/api/snapshot.json",
  messages_url: "/uns/api/topics/messages.json",
  interval_ms: 40,
};

const TOPIC = "scms/v2/demo/site1/oes/equipment/RTG01/state";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const topic: UnsTopic = {
  topic: TOPIC,
  kind: "scms",
  retained: false,
  retained_checked_at: "2026-12-27T13:00:00Z",
  retained_payload: null,
  last_payload: { status: "IDLE" },
  last_qos: 1,
  message_count: 3,
  first_seen_at: "2026-12-27T12:50:00Z",
  last_seen_at: "2026-12-27T13:00:00Z",
  observed_before_restart: false,
  decode_status: "ok",
  payload_truncated: false,
  payload_size: 20,
  policy: "not_retained_expected",
  policy_rule: "scms.oes.equipment.state_changed",
  reset_epoch: "epoch-2026-12-27",
  epoch_status: "match",
  flags: [],
  che: null,
  sparkplug: null,
};

function snapshot(generatedAt: string): UnsSnapshot {
  return {
    generated_at: generatedAt,
    broker: {
      connected: true,
      stale: false,
      heartbeat_at: generatedAt,
      subscriber_started_at: "2026-12-27T12:00:00Z",
      retained_scan_at: "2026-12-27T12:00:00Z",
    },
    warming: false,
    current_reset_epoch: "epoch-2026-12-27",
    current_reset_epoch_since: "2026-12-27T12:05:00Z",
    truncated: false,
    truncated_counts: {},
    topics: [topic],
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("UNS Recent messages with the default fetch (walkthrough finding 13)", () => {
  it("finishes loading history while snapshot refreshes keep re-rendering the app", async () => {
    let snapshotCalls = 0;
    let historyCalls = 0;
    let historyAborts = 0;
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/topics/messages.json")) {
        historyCalls += 1;
        // History answers 200 after ~120 ms, slower than the snapshot refresh cadence.
        return new Promise<Response>((resolve, reject) => {
          const timer = setTimeout(() => {
            resolve(
              jsonResponse({
                topic: TOPIC,
                limit: 20,
                ring_size: 20,
                messages: [
                  {
                    received_at: "2026-12-27T13:00:00Z",
                    qos: 1,
                    retain: false,
                    payload: { seq: 7 },
                    payload_size: 10,
                    payload_truncated: false,
                    decode_status: "ok",
                    reset_epoch: "epoch-2026-12-27",
                    observed_before_restart: false,
                  },
                ],
              }),
            );
          }, 120);
          init?.signal?.addEventListener("abort", () => {
            historyAborts += 1;
            clearTimeout(timer);
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      }
      snapshotCalls += 1;
      // Each snapshot differs so every poll re-renders the app.
      return Promise.resolve(jsonResponse(snapshot(`2026-12-27T13:00:${String(snapshotCalls % 60).padStart(2, "0")}Z`)));
    });
    vi.stubGlobal("fetch", fetchMock);

    // No fetchImpl prop: the app uses its default fetch, as on the live page.
    render(<UnsExplorerApp config={CONFIG} syncUrl={false} initialSearch="" />);

    const tree = await screen.findByTestId("topic-tree-list");
    fireEvent.click(await within(tree).findByRole("button", { name: /^state/i }));

    const panel = await screen.findByTestId("recent-messages-panel");
    await waitFor(
      () => {
        expect(snapshotCalls).toBeGreaterThanOrEqual(4);
      },
      { timeout: 3000 },
    );
    await waitFor(
      () => {
        expect(within(panel).queryByText("Loading recent messages…")).toBeNull();
      },
      { timeout: 3000 },
    );
    expect(historyAborts).toBe(0);
    expect(historyCalls).toBe(1);
  });
});
