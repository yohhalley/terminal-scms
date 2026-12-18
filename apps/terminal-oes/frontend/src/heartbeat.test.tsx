// D-124 heartbeat (PR #158) from the React fleet poll (D-125): a 304 on the
// fleet feed dispatches "oes:equipment-live-unchanged" on the document, like
// equipment_console_live.js on d124-smooth-markers. A failed poll does not.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type SpikeApi } from "./main";
import { che, detailFor, ok, status, type FakeResponse } from "./test/fixtures";
import type { LiveEquipment } from "./types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let api: SpikeApi | null = null;
let fleet: LiveEquipment[] = [];
let fleetReply: () => FakeResponse | Promise<FakeResponse>;
let detailReply: () => FakeResponse;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  document.body.innerHTML = '<aside class="equipment-list"><div id="oes-react-fleet" data-site-id=""></div></aside>'
    + '<aside class="inspector"><div id="oes-react-detail" data-detail-url="/equipment/0/live.json"></div></aside>';
  const config = document.createElement("script");
  config.type = "application/json";
  config.id = "equipment-live-config";
  config.textContent = JSON.stringify({ live_url: "/equipment/live.json", site_id: "", interval_ms: 2000 });
  document.body.appendChild(config);
  fleet = [che(1, {}), che(2, {})];
  fleetReply = () => ok({ generated_at: "2026-12-14T09:00:00Z", equipment: fleet });
  detailReply = () => ok(detailFor(fleet[0]));
  vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(
    url.startsWith("/equipment/live.json") ? fleetReply() : detailReply(),
  )));
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  window.history.replaceState(null, "", "/equipment/?equipment=1");
});

afterEach(async () => {
  await act(async () => { api?.unmount(); });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe("D-124 heartbeat from the React fleet poll", () => {
  it("a 304 on the fleet feed sends oes:equipment-live-unchanged on the document", async () => {
    const beats: Event[] = [];
    const winBeats: Event[] = [];
    document.addEventListener("oes:equipment-live-unchanged", (e) => beats.push(e));
    window.addEventListener("oes:equipment-live-unchanged", (e) => winBeats.push(e));
    await act(async () => { api = mount(window, document); });
    await tick(0);
    expect(beats).toHaveLength(0); // the first answer is a 200

    fleetReply = () => status(304);
    await tick(2100);
    expect(beats).toHaveLength(1);
    await tick(2100);
    expect(beats).toHaveLength(2);
    expect(winBeats).toHaveLength(0); // sent on the document, not the window

    fleetReply = () => ok({ generated_at: "2026-12-14T09:00:10Z", equipment: fleet });
    await tick(2100);
    expect(beats).toHaveLength(2); // a 200 is a normal update, not a heartbeat
  });

  it("a failed fleet poll does not send it", async () => {
    const beats: Event[] = [];
    document.addEventListener("oes:equipment-live-unchanged", (e) => beats.push(e));
    await act(async () => { api = mount(window, document); });
    await tick(0);

    fleetReply = () => status(500);
    await tick(6300);
    fleetReply = () => Promise.reject(new TypeError("network"));
    await tick(4200);
    expect(beats).toHaveLength(0);
    expect(document.querySelector("#oes-react-fleet .connection-lost")).not.toBeNull();
  });

  it("a 304 on the detail feed is not a fleet heartbeat", async () => {
    const beats: Event[] = [];
    document.addEventListener("oes:equipment-live-unchanged", (e) => beats.push(e));
    await act(async () => { api = mount(window, document); });
    await tick(0);
    detailReply = () => status(304);
    await tick(4200);
    expect(beats).toHaveLength(0);
  });
});
