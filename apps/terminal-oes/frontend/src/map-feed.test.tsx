// D-125: with React on the template stops the old fleet poll, so the React
// fleet poll feeds the drawn map through the same `oes:equipment-live` event,
// with items shaped by the vanilla EquipmentConsoleLive.mapItems.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import liveSource from "../../execution/static/execution/equipment_console_live.js?raw";
import { mount, type SpikeApi } from "./main";
import { che, ok } from "./test/fixtures";
import type { LiveEquipment } from "./types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let api: SpikeApi | null = null;
let fleet: LiveEquipment[] = [];

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  document.body.innerHTML = '<span class="live-stamp" data-role="live-stamp"></span>'
    + '<aside class="equipment-list"><div id="oes-react-fleet" data-site-id=""></div></aside>'
    + '<aside class="inspector"><div id="oes-react-detail" data-detail-url="/equipment/0/live.json"></div></aside>';
  const config = document.createElement("script");
  config.type = "application/json";
  config.id = "equipment-live-config";
  config.textContent = JSON.stringify({ live_url: "/equipment/live.json", site_id: "", interval_ms: 2000, stamp_zone: "UTC" });
  document.body.appendChild(config);
  new Function(liveSource).call(window);
  fleet = [che(1, { latitude: 17.94, longitude: -102.15 }), che(2, { latitude: 17.95, longitude: -102.14 })];
  vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(
    url.startsWith("/equipment/live.json")
      ? ok({ generated_at: "2026-12-14T09:00:00Z", equipment: fleet })
      : ok({ generated_at: "2026-12-14T09:00:00Z", equipment: fleet[0], action_summary: { tag: "", summary: "", category: "idle" }, no_result: null, action_details: [], site_zone: "UTC" }),
  )));
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  window.history.replaceState(null, "", "/equipment/");
});

afterEach(async () => {
  await act(async () => { api?.unmount(); });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("D-125: the React fleet poll feeds the map", () => {
  it("dispatches oes:equipment-live with the vanilla map items and generated_at on each fleet payload", async () => {
    const events: Array<{ items: unknown[]; generated_at?: string }> = [];
    document.addEventListener("oes:equipment-live", (event) => events.push((event as CustomEvent).detail));
    await act(async () => { api = mount(window, document); });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    const live = (window as unknown as { EquipmentConsoleLive: { mapItems(e: LiveEquipment[]): unknown[] } }).EquipmentConsoleLive;
    expect(events.length).toBeGreaterThanOrEqual(1);
    expect(events[0].generated_at).toBe("2026-12-14T09:00:00Z");
    expect(events[0].items).toEqual(live.mapItems(fleet));
    expect(events[0].items).toHaveLength(2);

    const before = events.length;
    fleet = [che(1, { latitude: 17.941, longitude: -102.15 })];
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(events.length).toBeGreaterThan(before);
    expect(events[events.length - 1].items).toEqual(live.mapItems(fleet));
  });
});
