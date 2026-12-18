// D-119 F1–F8 against the real islands in jsdom: mount() on a page shaped like
// equipment_console.html (flag on), a fake fetch in the shapes of live.json and
// /equipment/<id>/live.json, and the real drawn map (equipment_console_layout.js)
// created with the exact `navigate` option the template passes.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import layoutSource from "../../execution/static/execution/equipment_console_layout.js?raw";
import templateSource from "../../execution/templates/execution/equipment_console.html?raw";
import { mount, type SpikeApi } from "./main";
import { che, detailFor, ok, status, type FakeResponse } from "./test/fixtures";
import type { DetailPayload, LiveEquipment } from "./types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface MapApi {
  state: { selectedId: number | null; points: Array<{ id: number; x: number; y: number }> };
}
interface LayoutModule {
  createMap(win: Window, doc: Document, options: { navigate: (url: string) => void; requestAnimationFrame?: unknown }): MapApi;
}

// The `navigate` option exactly as the template writes it (flag on).
function templateNavigate(): (url: string) => void {
  const match = templateSource.match(/navigate: function \(url\) \{.*\},\n/);
  if (!match) throw new Error("navigate option not found in equipment_console.html");
  return (new Function(`return { ${match[0]} };`)() as { navigate: (url: string) => void }).navigate;
}

function loadLayout(): LayoutModule {
  new Function(layoutSource).call(window);
  return (window as unknown as { EquipmentConsoleLayout: LayoutModule }).EquipmentConsoleLayout;
}

function fakeContext(): CanvasRenderingContext2D {
  return new Proxy({}, {
    get: (target: Record<string, unknown>, key: string) => {
      if (key in target) return target[key];
      if (key === "measureText") return (value: string) => ({ width: String(value).length * 6 });
      if (key === "createLinearGradient" || key === "createPattern") return () => ({ addColorStop() {} });
      return () => undefined;
    },
    set: (target: Record<string, unknown>, key: string, value: unknown) => { target[key] = value; return true; },
  }) as unknown as CanvasRenderingContext2D;
}

const PAGE = `
  <section class="console-toolbar"><span data-role="connection-lost" hidden>Connection lost</span></section>
  <aside class="equipment-list"><div id="oes-react-fleet" class="react-spike-island" data-site-id=""></div>
    <table><tbody data-role="equipment-rows"></tbody></table></aside>
  <section class="map-pane"><div class="map-frame"><canvas id="equipment-map"></canvas></div></section>
  <aside class="inspector"><div id="oes-react-detail" class="react-spike-island" data-detail-url="/equipment/0/live.json"></div>
    <div class="inspector-body" data-role="inspector-live" data-equipment-id="1">
      <details open id="raw"><summary>Raw telemetry</summary><pre>{}</pre></details>
      <form class="override-form" method="post"><input id="lat" name="latitude" value="17.9"></form>
    </div>
  </aside>`;

class Server {
  fleet: LiveEquipment[] = [];
  details = new Map<number, DetailPayload>();
  failNext = new Set<string>();
  hold = new Map<string, Array<(r: FakeResponse) => void>>();
  calls: string[] = [];

  fetch = vi.fn((url: string) => {
    this.calls.push(url);
    if (this.failNext.has(url)) {
      this.failNext.delete(url);
      return Promise.resolve(status(500));
    }
    const holders = this.hold.get(url);
    if (holders) return new Promise<FakeResponse>((resolve) => holders.push(resolve));
    if (url.startsWith("/equipment/live.json")) {
      return Promise.resolve(ok({ generated_at: "2026-12-10T09:00:00Z", equipment: this.fleet }));
    }
    const id = Number((url.match(/^\/equipment\/(\d+)\/live\.json$/) || [])[1]);
    const detail = this.details.get(id);
    return Promise.resolve(detail ? ok(detail) : status(404));
  });

  callsTo(path: string) {
    return this.calls.filter((url) => url === path).length;
  }
}

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const $ = (selector: string) => document.querySelector(selector) as HTMLElement | null;
const panel = () => $("#oes-react-detail [data-role='react-detail']")!;
const row = (id: number) => $(`#oes-react-fleet tr[data-che-id='${id}']`)!;

let server: Server;
let api: SpikeApi | null;
let visibility: DocumentVisibilityState;

function setVisibility(value: DocumentVisibilityState) {
  visibility = value;
  document.dispatchEvent(new Event("visibilitychange"));
}

async function start(search = "") {
  window.history.replaceState(null, "", `/equipment/${search}`);
  await act(async () => { api = mount(window, document); });
  await tick(0);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  document.body.innerHTML = PAGE;
  const config = document.createElement("script");
  config.type = "application/json";
  config.id = "equipment-live-config";
  config.textContent = JSON.stringify({ live_url: "/equipment/live.json", site_id: "", interval_ms: 2000 });
  document.body.appendChild(config);
  server = new Server();
  server.fleet = [
    che(1, { current_action: { tag: "Idle", summary: "Idle, waiting for work" } }),
    che(2, {
      working: true,
      energy_level: null,
      fuel_level: 41.6,
      current_action: {
        tag: "Driving", summary: "Driving to the quay crane",
        no_result: true, no_result_badge: "No result", no_result_summary: "No result from TT02 for 3 min",
        no_result_detail: "Last step report 09:00:00",
      },
    }),
    che(3, { powered_on: false, energy_level: null, current_action: { tag: "Powered off", summary: "Powered off" } }),
  ];
  server.fleet.forEach((item) => server.details.set(item.id, detailFor(item)));
  vi.stubGlobal("fetch", server.fetch);
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  api = null;
});

afterEach(async () => {
  await act(async () => { api?.unmount(); });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (window as { EquipmentConsoleLayout?: unknown }).EquipmentConsoleLayout;
  document.body.innerHTML = "";
});

describe("F1 fleet overview", () => {
  it("shows one row per CHE with tag, summary, status dot, energy/fuel and the No-result badge", async () => {
    await start();
    expect(server.callsTo("/equipment/live.json")).toBe(1);
    expect(document.querySelectorAll("#oes-react-fleet tbody tr")).toHaveLength(3);
    expect($("[data-role='react-equipment-count']")!.textContent).toBe("3");

    const tag = row(2).querySelector("[data-role='react-action-tag']")!;
    expect(tag.textContent).toBe("Driving");
    expect(tag.className).toBe("action-tag action-work");
    expect(tag.getAttribute("title")).toBe("Driving to the quay crane");
    const badge = row(2).querySelector("[data-role='react-no-result-tag']")!;
    expect(badge.textContent).toBe("No result");
    expect(badge.className).toBe("action-tag action-alert");
    expect(badge.getAttribute("title")).toBe("Last step report 09:00:00");
    expect(row(1).querySelector("[data-role='react-no-result-tag']")).toBeNull();

    expect(row(1).querySelector(".status-dot")!.className).toBe("status-dot live");
    expect(row(2).querySelector(".status-dot")!.className).toBe("status-dot busy");
    expect(row(3).querySelector(".status-dot")!.className).toBe("status-dot off");
    expect(row(1).querySelector(".equipment-energy")!.textContent).toBe("80%");
    expect(row(2).querySelector(".equipment-energy")!.textContent).toBe("42%");
    expect(row(3).querySelector(".equipment-energy")!.textContent).toBe("\u2014");
    expect(row(1).querySelector(".equipment-meta")!.textContent).toBe("TT \u00b7 TSCMS/DEMO");
  });

  it("picks up a change within one 2 s poll, with no reload", async () => {
    await start();
    server.fleet = server.fleet.map((item) => (item.id === 1
      ? { ...item, stale: true, current_action: { tag: "Waiting", summary: "Waiting for the quay crane" } }
      : item));
    await tick(1999);
    expect(row(1).querySelector("[data-role='react-action-tag']")!.textContent).toBe("Idle");
    await tick(1);
    const tag = row(1).querySelector("[data-role='react-action-tag']")!;
    expect(tag.textContent).toBe("Waiting");
    expect(tag.className).toBe("action-tag action-wait");
    expect(row(1).querySelector(".status-dot")!.getAttribute("title")).toBe("Stale");
    expect(server.callsTo("/equipment/live.json")).toBe(2);
  });
});

describe("F2 / F5 selection without reload, URL kept in sync", () => {
  it("a row click opens the detail panel in place and sets ?equipment=<id> with replaceState", async () => {
    await start();
    (window as { __noReload?: number }).__noReload = 42;
    const push = vi.spyOn(window.history, "pushState");
    const replace = vi.spyOn(window.history, "replaceState");
    const link = row(2).querySelector("a")!;
    expect(link.getAttribute("href")).toBe("?equipment=2");
    const click = new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 });
    await act(async () => { link.dispatchEvent(click); });
    await tick(0);

    expect(click.defaultPrevented).toBe(true);
    expect((window as { __noReload?: number }).__noReload).toBe(42);
    expect(push).not.toHaveBeenCalled();
    expect(replace).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe("/equipment/");
    expect(window.location.search).toBe("?equipment=2");
    expect(row(2).className).toBe("selected");
    expect(server.callsTo("/equipment/2/live.json")).toBe(1);
    expect(panel().getAttribute("data-selected-id")).toBe("2");
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT02");
    expect(panel().querySelector("[data-role='react-action-summary']")!.textContent).toBe("Driving to the quay crane");
  });

  it("a click on a CHE on the drawn map selects it in React (template navigate option), no location change", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => fakeContext() as never);
    const canvas = document.getElementById("equipment-map") as HTMLCanvasElement;
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 600, height: 400, right: 600, bottom: 400, x: 0, y: 0, toJSON() {} });
    const data = document.createElement("script");
    data.type = "application/json";
    data.id = "equipment-map-data";
    // Spread the machines out so each has its own spot on the canvas.
    data.textContent = JSON.stringify(server.fleet.map((item, index) => ({ ...item, longitude: -102.15 + index * 0.002, rotation: 0 })));
    document.body.appendChild(data);
    // D-125: the React fleet poll now feeds the map, so the live payload spreads the machines too.
    server.fleet = server.fleet.map((item, index) => ({ ...item, longitude: -102.15 + index * 0.002 }));
    const layout = loadLayout();
    const map = layout.createMap(window, document, { navigate: templateNavigate(), requestAnimationFrame: null });
    expect(window.EquipmentConsoleLayout!.current).toBe(map);
    await start("?equipment=1");
    window.OesReactConsoleSpike = api!;
    (window as { __noReload?: number }).__noReload = 7;
    const hrefBefore = window.location.href;

    const target = map.state.points.find((point) => point.id === 3)!;
    expect(target).toBeTruthy();
    await act(async () => {
      canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: target.x, clientY: target.y }));
    });
    await tick(0);

    expect((window as { __noReload?: number }).__noReload).toBe(7);
    expect(hrefBefore).toMatch(/\?equipment=1$/);
    expect(window.location.search).toBe("?equipment=3");
    expect(map.state.selectedId).toBe(3);
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT03");
    expect(row(3).className).toBe("selected");

    // And a row click moves the map highlight, again without navigating.
    await act(async () => { row(2).querySelector("a")!.click(); });
    await tick(0);
    expect(map.state.selectedId).toBe(2);
    expect(window.location.search).toBe("?equipment=2");
    delete window.OesReactConsoleSpike;
  });

  it("a reload with ?equipment=<id> opens the same machine", async () => {
    await start("?equipment=3");
    expect(server.callsTo("/equipment/3/live.json")).toBe(1);
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT03");
    expect(row(3).className).toBe("selected");
  });

  it("without ?equipment it opens the CHE the server picked, and leaves the URL alone", async () => {
    $("#oes-react-detail")!.setAttribute("data-selected-id", "2");
    await start();
    expect(server.callsTo("/equipment/2/live.json")).toBe(1);
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT02");
    expect(window.location.search).toBe("");
  });

  it("nothing selected: no detail poll and the existing empty state", async () => {
    await start();
    await tick(6000);
    expect(server.calls.filter((url) => /\/\d+\/live\.json$/.test(url))).toEqual([]);
    expect(panel().textContent).toContain("No equipment selected.");
  });
});

describe("F3 detail polling", () => {
  it("polls /equipment/<id>/live.json every 2 s while selected and visible, and pauses while hidden", async () => {
    await start("?equipment=1");
    expect(server.callsTo("/equipment/1/live.json")).toBe(1);
    await tick(2000);
    expect(server.callsTo("/equipment/1/live.json")).toBe(2);
    server.details.set(1, detailFor(che(1, { current_action: { tag: "Driving", summary: "Driving to block 01" } })));
    await tick(2000);
    expect(server.callsTo("/equipment/1/live.json")).toBe(3);
    expect(panel().querySelector("[data-role='react-action-summary']")!.textContent).toBe("Driving to block 01");

    setVisibility("hidden");
    await tick(10000);
    expect(server.callsTo("/equipment/1/live.json")).toBe(3);
    expect(server.callsTo("/equipment/live.json")).toBe(3);

    setVisibility("visible");
    await tick(0);
    expect(server.callsTo("/equipment/1/live.json")).toBe(4);
    await tick(2000);
    expect(server.callsTo("/equipment/1/live.json")).toBe(5);
  });
});

describe("F4 switching selection", () => {
  it("stops the old poll and never shows the previous machine's data", async () => {
    server.hold.set("/equipment/2/live.json", []);
    await start();
    await act(async () => { row(2).querySelector("a")!.click(); });
    await tick(0);
    expect(server.callsTo("/equipment/2/live.json")).toBe(1);
    expect(panel().querySelector(".identity")).toBeNull();

    await act(async () => { row(3).querySelector("a")!.click(); });
    await tick(0);
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT03");

    // TT02's late answer arrives after the switch: ignored.
    const late = server.hold.get("/equipment/2/live.json")!;
    server.hold.delete("/equipment/2/live.json");
    await act(async () => { late.forEach((resolve) => resolve(ok(server.details.get(2)))); });
    await tick(0);
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT03");
    expect(panel().getAttribute("data-selected-id")).toBe("3");

    await tick(6000);
    expect(server.callsTo("/equipment/2/live.json")).toBe(1);
    expect(server.callsTo("/equipment/3/live.json")).toBe(4);
  });
});

describe("F6 wording from the backend only", () => {
  it("shows action_summary, no_result and action_details exactly as sent", async () => {
    server.details.set(2, detailFor(server.fleet[1], {
      action_summary: { tag: "Hand-off", summary: "Hand-off with QC01 (giver)", category: "work" },
      no_result: { badge: "No result", summary: "No result from TT02 for 3 min", detail: "Last step report 09:00:00" },
      action_details: [
        { label: "Order", value: "#41" },
        { label: "Step", value: "Step 2 of 4" },
        { label: "Started", value: "2026-12-10 10:00:00 Europe/Madrid (UTC+01:00)" },
      ],
    }));
    await start("?equipment=2");
    const p = panel();
    expect(p.querySelector("[data-role='react-action-tag-detail']")!.textContent).toBe("Hand-off");
    expect(p.querySelector("[data-role='react-action-summary']")!.textContent).toBe("Hand-off with QC01 (giver)");
    expect(p.querySelector(".no-result-summary")!.textContent).toBe("No result from TT02 for 3 min");
    expect(p.querySelector(".no-result-detail")!.textContent).toBe("Last step report 09:00:00");
    const details = Array.from(p.querySelectorAll("[data-role='react-action-details'] div"))
      .map((node) => [node.querySelector("dt")!.textContent, node.querySelector("dd")!.textContent]);
    expect(details).toEqual([
      ["Order", "#41"], ["Step", "Step 2 of 4"], ["Started", "2026-12-10 10:00:00 Europe/Madrid (UTC+01:00)"],
    ]);
    const facts = Object.fromEntries(Array.from(p.querySelectorAll(".fact"))
      .map((node) => [node.querySelector("span")!.textContent, node.querySelector("strong")!.textContent]));
    expect(facts["Fuel"]).toBe("41.6%");
    expect(facts["Energy"]).toBe("\u2014");
    expect(facts["Last seen"]).toBe("2026-12-10 10:00:00 Europe/Madrid (UTC+01:00)");
  });
});

describe("F7 the vanilla form and Raw telemetry survive updates", () => {
  it("keeps the open <details> and a typed override value through polls and selection changes", async () => {
    await start("?equipment=1");
    const raw = document.getElementById("raw") as HTMLDetailsElement;
    const input = document.getElementById("lat") as HTMLInputElement;
    input.value = "17.9412345";
    input.focus();
    await tick(2000);
    await act(async () => { row(2).querySelector("a")!.click(); });
    await tick(4000);
    expect(raw.open).toBe(true);
    expect(document.getElementById("raw")).toBe(raw);
    expect(input.value).toBe("17.9412345");
    expect(document.activeElement).toBe(input);
  });
});

describe("F8 connection lost", () => {
  it("shows the existing Connection lost treatment after a failed poll and recovers on the next good one", async () => {
    await start("?equipment=1");
    expect(panel().querySelector(".connection-lost")).toBeNull();
    server.failNext.add("/equipment/1/live.json");
    await tick(2000);
    const lost = panel().querySelector(".connection-lost")!;
    expect(lost.textContent).toBe("Connection lost");
    expect(lost.getAttribute("role")).toBe("alert");
    // The last good data stays on screen meanwhile.
    expect(panel().querySelector(".identity h2")!.textContent).toBe("TT01");
    await tick(2000);
    expect(panel().querySelector(".connection-lost")).toBeNull();

    server.failNext.add("/equipment/live.json");
    await tick(2000);
    expect($("[data-role='react-fleet'] .connection-lost")!.textContent).toBe("Connection lost");
    await tick(2000);
    expect($("[data-role='react-fleet'] .connection-lost")).toBeNull();
  });
});
