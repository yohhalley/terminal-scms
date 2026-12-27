import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type SpikeApi } from "../main";
import { che, detailFor, ok, type FakeResponse } from "../test/fixtures";
import type { DetailPayload, LiveEquipment } from "../types";
import { rtgContext, rtgPayload } from "./rtg-context.test";
import { payload, QC_REF } from "./spreader-logic.test";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PAGE = `
  <aside class="equipment-list"><div id="oes-react-fleet" class="react-spike-island"></div></aside>
  <aside class="inspector"><div id="oes-react-detail" class="react-spike-island" data-detail-url="/equipment/0/live.json"></div>
    <div class="inspector-body" data-role="inspector-live"></div>
  </aside>`;

let spreaderBody: unknown;
let details: Map<number, DetailPayload>;
let fleet: LiveEquipment[];
let api: SpikeApi | null;

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const section = () => document.querySelector("#oes-react-detail [data-role='spreader-side-profile']") as HTMLElement;
const q = (sel: string) => section().querySelector(sel);
const qa = (sel: string) => Array.from(section().querySelectorAll(sel));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  document.body.innerHTML = PAGE;
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  details = new Map();
  fleet = [];
  spreaderBody = rtgPayload(rtgContext());
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url.includes("/spreader.json")) return Promise.resolve(ok(spreaderBody) as FakeResponse);
    if (url.startsWith("/equipment/live.json")) return Promise.resolve(ok({ generated_at: "x", equipment: fleet }));
    const id = Number((url.match(/^\/equipment\/(\d+)\/live\.json$/) || [])[1]);
    const d = details.get(id);
    return Promise.resolve(d ? ok(d) : ok(null));
  }));
  api = null;
});

afterEach(() => {
  if (api) act(() => api!.unmount());
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function addMachine(id: number, type: string) {
  const item = che(id, { type, name: type + "01" });
  fleet.push(item);
  details.set(id, detailFor(item));
}

async function show(id: number, type: string) {
  addMachine(id, type);
  window.history.replaceState(null, "", "/equipment/");
  await act(async () => { api = mount(window, document); });
  await tick(0);
  await act(async () => { api!.select(id); });
  await tick(0);
  await tick(0);
}

const num = (el: Element, a: string) => Number(el.getAttribute(a));

describe("RTG bay view (S5)", () => {
  it("draws the slot grid: one cell per row x tier, rows in served lane-side order", async () => {
    await show(6, "RTG");
    expect(q("[data-role='rtg-bay-view']")).not.toBeNull();
    const slots = qa("[data-role='rtg-slot']");
    expect(slots.length).toBe(12);
    const labels = qa("[data-role='rtg-row-label']");
    expect(labels.map((l) => l.textContent)).toEqual(["1", "2", "3", "4"]);
    const xs = labels.map((l) => num(l, "x"));
    expect([...xs].sort((a, b) => a - b)).toEqual(xs);
    // Tiers stack upward: tier 3 is above tier 1 on screen.
    const t1 = q("[data-role='rtg-slot'][data-row='2'][data-tier='1']")!;
    const t3 = q("[data-role='rtg-slot'][data-row='2'][data-tier='3']")!;
    expect(num(t3, "y")).toBeLessThan(num(t1, "y"));
    // Today's row/tier guides are replaced by the grid.
    expect(q("[data-guide='row_1']")).toBeNull();
    expect(q("[data-role='rtg-bay-caption']")!.childNodes[0].textContent).toBe("Bay 5");
  });

  it("highlights only the target slot", async () => {
    await show(6, "RTG");
    const targets = qa("[data-role='rtg-slot'][data-target='true']");
    expect(targets.length).toBe(1);
    expect(targets[0].getAttribute("data-row")).toBe("1");
    expect(targets[0].getAttribute("data-tier")).toBe("1");
    expect(targets[0].querySelector("title")!.textContent).toContain("Target slot BLOCK01.5.1.01");
    expect(targets[0].getAttribute("fill")).not.toBe(q("[data-role='rtg-slot'][data-row='2'][data-tier='1']")!.getAttribute("fill"));
  });

  it("highlights a target in another row and tier", async () => {
    spreaderBody = rtgPayload(rtgContext({
      target_slot: { code: "BLOCK01.5.3.02", bay_label: "5", row_label: "3", tier: 2, row_offset_m: 9.6, top_m: 5.18, role: "pick" },
    }));
    await show(6, "RTG");
    const targets = qa("[data-role='rtg-slot'][data-target='true']");
    expect(targets.map((t) => [t.getAttribute("data-row"), t.getAttribute("data-tier")])).toEqual([["3", "2"]]);
  });

  it("draws no highlight when target_slot is null and says why", async () => {
    spreaderBody = rtgPayload(rtgContext({ target_slot: null, missing: ["no_active_leg"], truck: { present: false, che: null, laden: null } }));
    await show(6, "RTG");
    expect(qa("[data-role='rtg-slot']").length).toBe(12);
    expect(qa("[data-target='true']").length).toBe(0);
    expect(q("[data-role='rtg-bay-notes']")!.textContent).toContain("No active leg");
  });

  it("draws the truck lane and a laden truck with its CHE", async () => {
    await show(6, "RTG");
    const lane = q("[data-role='rtg-truck-lane']")!;
    expect(lane).not.toBeNull();
    const truck = q("[data-role='rtg-truck']")!;
    expect(truck).not.toBeNull();
    expect(truck.getAttribute("data-laden")).toBe("true");
    expect(q("[data-role='rtg-truck-box']")).not.toBeNull();
    expect(q("[data-role='rtg-truck-label']")!.textContent).toBe("TT04");
    // Lane and truck sit left of row 1.
    const laneCx = num(lane, "x") + num(lane, "width") / 2;
    expect(laneCx).toBeLessThan(num(qa("[data-role='rtg-row-label']")[0], "x"));
  });

  it("draws the lane but no truck when the truck is absent or unknown", async () => {
    spreaderBody = rtgPayload(rtgContext({ truck: { present: false, che: null, laden: null } }));
    await show(6, "RTG");
    expect(q("[data-role='rtg-truck-lane']")).not.toBeNull();
    expect(q("[data-role='rtg-truck']")).toBeNull();
  });

  it("draws an empty chassis without a box when the truck is not laden", async () => {
    spreaderBody = rtgPayload(rtgContext({ truck: { present: true, che: "TT04", laden: false } }));
    await show(6, "RTG");
    expect(q("[data-role='rtg-truck']")).not.toBeNull();
    expect(q("[data-role='rtg-truck-box']")).toBeNull();
  });

  it("draws an even 40 ft bay as one bay under its even label", async () => {
    spreaderBody = rtgPayload(rtgContext({ bay_label: "6", bay_span_labels: ["5", "7"] }), {
      chips: { ...payload().chips, block: "BLOCK01", bay: "6" },
    });
    await show(6, "RTG");
    expect(qa("[data-role='rtg-slot-grid']").length).toBe(1);
    expect(qa("[data-role='rtg-slot']").length).toBe(12);
    const captions = qa("[data-role='rtg-bay-caption']");
    expect(captions.length).toBe(1);
    expect(captions[0].getAttribute("data-even-bay")).toBe("true");
    expect(captions[0].textContent).toContain("Bay 6");
  });

  it("draws a 6 x 5 block as 6 rows and 5 tiers", async () => {
    spreaderBody = rtgPayload(rtgContext({
      max_rows: 6, max_tier: 5,
      rows: [4.0, 6.8, 9.6, 12.4, 15.2, 18.0].map((o, i) => ({ label: String(i + 1), offset_m: o })),
      tiers: [2.59, 5.18, 7.77, 10.36, 12.95].map((t, i) => ({ tier: i + 1, top_m: t })),
      h_clear_m: 13.95, h_top_m: 15.45, target_slot: null,
    }));
    await show(6, "RTG");
    expect(qa("[data-role='rtg-slot']").length).toBe(30);
    expect(q("[data-guide='tier_5']")).not.toBeNull();
  });

  it("keeps RTG guide labels at one decimal in the bay view", async () => {
    await show(6, "RTG");
    expect(q("[data-label='tier_1']")!.textContent).toBe("Tier 1 2.6 m");
    expect(q("[data-label='h_clear_m']")!.textContent).toBe("Clear 8.8 m");
  });

  it("chips.bay is rendered unchanged", async () => {
    await show(6, "RTG");
    expect(q("[data-chip='gantry']")!.textContent).toBe("Block BLOCK01 · Bay 5");
  });
});

describe("RTG bay view fallback", () => {
  for (const [name, ctx] of [["absent", undefined], ["null", null], ["malformed", { kind: "rtg", rows: "x" }]] as const) {
    it(`falls back to today's guides when context is ${name}`, async () => {
      spreaderBody = rtgPayload(ctx);
      await show(6, "RTG");
      expect(q("[data-role='rtg-bay-view']")).toBeNull();
      expect(q("[data-guide='row_1']")).not.toBeNull();
      expect(q("[data-guide='row_4']")).not.toBeNull();
      expect(q("[data-guide='tier_3']")).not.toBeNull();
      expect(q("[data-label='tier_1']")!.textContent).toBe("Tier 1 2.6 m");
      expect(q("[data-role='rtg-bay-notes']")).toBeNull();
    });
  }

  it("QC ignores context and keeps QC guides", async () => {
    spreaderBody = { ...payload({ reference: QC_REF }), context: rtgContext() };
    await show(7, "QC");
    expect(q("[data-role='rtg-bay-view']")).toBeNull();
    expect(q("[data-guide='quay_datum_m']")).not.toBeNull();
  });
});
