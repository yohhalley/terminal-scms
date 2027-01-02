import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type SpikeApi } from "../main";
import { che, detailFor, ok, type FakeResponse } from "../test/fixtures";
import type { DetailPayload, LiveEquipment } from "../types";
import { rtgContext, rtgPayload } from "./rtg-context.test";
import { payload, RTG_REF, QC_REF } from "./spreader-logic.test";
import { computeRanges, guidesFor, makePlot } from "./geometry";
import { rtgContextOf } from "./rtgContext";
import type { SpreaderReference } from "./types";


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

  it("m-2 RTG-25: draws the lane but no truck when present is null", async () => {
    spreaderBody = rtgPayload(rtgContext({ truck: { present: null, che: "TT04", laden: null } }));
    await show(6, "RTG");
    expect(q("[data-role='rtg-bay-view']")).not.toBeNull();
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

  for (const [name, overrides] of [
    ["duplicate row labels", { rows: [{ label: "1", offset_m: 4.0 }, { label: "1", offset_m: 6.8 }] }],
    ["duplicate row offsets", { rows: [{ label: "1", offset_m: 4.0 }, { label: "2", offset_m: 4.0 }] }],
    ["duplicate tiers", { tiers: [{ tier: 1, top_m: 2.59 }, { tier: 1, top_m: 5.18 }] }],
    ["non-contiguous tiers", { tiers: [{ tier: 1, top_m: 2.59 }, { tier: 3, top_m: 7.77 }] }],
    ["inverted tier tops", { tiers: [{ tier: 1, top_m: 2.59 }, { tier: 2, top_m: 1.0 }] }],
  ] as const) {
    it(`m-1: falls back to the view without a bay for ${name}`, async () => {
      spreaderBody = rtgPayload(rtgContext(overrides as unknown as Record<string, unknown>));
      await show(6, "RTG");
      expect(q("[data-role='rtg-bay-view']")).toBeNull();
      expect(q("[data-guide='row_1']")).not.toBeNull();
      expect(q("[data-role='tt-chassis']")).not.toBeNull();
    });
  }

  it("QC ignores context and keeps QC guides", async () => {
    spreaderBody = { ...payload({ reference: QC_REF }), context: rtgContext() };
    await show(7, "QC");
    expect(q("[data-role='rtg-bay-view']")).toBeNull();
    expect(q("[data-guide='quay_datum_m']")).not.toBeNull();
  });
});

const { tt_chassis_deck_m: _deck, tt_laden_top_m: _top, ...rest } = RTG_REF;
const legacy: SpreaderReference = { ...rest, tt_chassis_top_m: 4.1 };

function truckBody(reference: SpreaderReference, extra: Record<string, unknown> = {}) {
  return rtgPayload(rtgContext({ truck: { present: true, che: "TT01", laden: true, ...extra } }), { reference });
}

function expectCorrectHeights() {
  const ground = num(q("[data-guide='yard_ground_m'] line")!, "y1");
  const tier1 = num(q("[data-guide='tier_1'] line")!, "y1");
  const scale = (ground - tier1) / 2.59;
  const chassis = q("[data-role='rtg-truck-chassis']")!;
  const box = q("[data-role='rtg-truck-box']")!;
  const guide = q("[data-guide='tt_laden_top_m']")!;
  const height = (y: number) => (ground - y) / scale;
  expect(Math.abs(height(num(chassis, "y")) - 1.51)).toBeLessThan(0.03);
  expect(Math.abs(height(num(chassis, "y") + num(chassis, "height")))).toBeLessThan(0.03);
  expect(Math.abs(height(num(box, "y") + num(box, "height")) - 1.51)).toBeLessThan(0.03);
  expect(Math.abs(height(num(box, "y")) - 4.10)).toBeLessThan(0.03);
  expect(Math.abs(num(q("[data-role='rtg-truck-lane']")!, "y") - num(chassis, "y"))).toBeLessThanOrEqual(0.1);
  expect(Math.abs(num(guide.querySelector("line")!, "y1") - num(box, "y"))).toBeLessThanOrEqual(0.1);
  expect(guide.querySelector("text")!.textContent).toBe("TT box top 4.1 m");
  expect(guide.querySelector("title")!.textContent).toBe("TT box top 4.1 m");
}

describe("RTG truck heights after SME pre-merge review", () => {
  it("draws the chassis to the deck and the laden box from the deck to the laden top", async () => {
    spreaderBody = truckBody(RTG_REF);
    await show(6, "RTG");
    expectCorrectHeights();
  });

  it("uses the served deck and laden top rather than deriving the box from container height", async () => {
    spreaderBody = truckBody({ ...RTG_REF, tt_chassis_deck_m: 1.2, tt_laden_top_m: 3.6, container_height_m: 2.0 });
    await show(6, "RTG");
    const ground = num(q("[data-guide='yard_ground_m'] line")!, "y1");
    const scale = (ground - num(q("[data-guide='tier_1'] line")!, "y1")) / 2.59;
    expect(Math.abs((ground - num(q("[data-role='rtg-truck-chassis']")!, "y")) / scale - 1.2)).toBeLessThan(0.03);
    expect(Math.abs((ground - num(q("[data-role='rtg-truck-box']")!, "y")) / scale - 3.6)).toBeLessThan(0.03);
    expect(q("[data-label='tt_laden_top_m']")!.textContent).toBe("TT box top 3.6 m");
  });

  it("ignores the removed tt_chassis_top_m field", async () => {
    spreaderBody = truckBody(legacy);
    await show(6, "RTG");
    expect(q("[data-role='rtg-truck']")).toBeNull();
    expect(q("[data-role='rtg-truck-lane']")).not.toBeNull();
    expect(q("[data-guide='tt_laden_top_m']")).toBeNull();
    expect(q("[data-guide='tt_chassis_top_m']")).toBeNull();
    const fallback = guidesFor("RTG", legacy, "above");
    expect(fallback.some((g) => g.key === "tt_laden_top_m" || g.key === "tt_chassis_top_m")).toBe(false);
    const qc = guidesFor("QC", { ...QC_REF, tt_laden_top_m: null, tt_chassis_top_m: 4.1 }, "above");
    expect(qc.some((g) => g.key === "tt_laden_top_m" || g.key === "tt_chassis_top_m")).toBe(false);
  });

  it("omits the box when the laden top is missing", async () => {
    spreaderBody = truckBody({ ...rest, tt_chassis_deck_m: 1.51 });
    await show(6, "RTG");
    expect(q("[data-role='rtg-truck-chassis']")).not.toBeNull();
    expect(q("[data-role='rtg-truck-box']")).toBeNull();
    expect(q("[data-guide='tt_laden_top_m']")).toBeNull();
  });

  it("does not draw a truck when heights are inverted", async () => {
    spreaderBody = truckBody({ ...RTG_REF, tt_chassis_deck_m: 4.1, tt_laden_top_m: 1.51 });
    await show(6, "RTG");
    expect(q("[data-role='rtg-truck']")).toBeNull();
  });

  it("labels the RTG fallback guide at the laden top", async () => {
    const reference = RTG_REF;
    spreaderBody = rtgPayload(null, { reference });
    await show(6, "RTG");
    const guide = q("[data-guide='tt_laden_top_m']")!;
    expect(guide.querySelector("text")!.textContent).toBe("TT box top 4.1 m");
    expect(guide.querySelector("title")!.textContent).toBe("TT box top 4.1 m (reference truck)");
    const p = rtgPayload(null, { reference });
    const plot = makePlot(computeRanges("RTG", reference, p.samples)!);
    expect(Math.abs(num(guide.querySelector("line")!, "y1") - plot.y(4.1))).toBeLessThanOrEqual(0.1);
    expect(q("[data-guide='tt_chassis_top_m']")).toBeNull();
  });

  it("n-1: the RTG fallback laden-top guide tooltip reads TT box top with the reference truck", async () => {
    spreaderBody = rtgPayload(null, { reference: RTG_REF });
    await show(6, "RTG");
    const guide = q("[data-guide='tt_laden_top_m']")!;
    expect(guide.querySelector("text")!.textContent).toBe("TT box top 4.1 m");
    expect(guide.querySelector("title")!.textContent).toBe("TT box top 4.1 m (reference truck)");
  });

  it("draws no RTG fallback truck guide when only the removed field is served", async () => {
    spreaderBody = rtgPayload(null, { reference: legacy });
    await show(6, "RTG");
    expect(q("[data-guide='tt_laden_top_m']")).toBeNull();
    expect(q("[data-guide='tt_chassis_top_m']")).toBeNull();
    expect(q("[data-guide='yard_ground_m']")).not.toBeNull();
  });
});

describe("RTG wait labels after SME pre-merge review", () => {
  const texts = () => qa(".sp-chips .sp-chip").map((c) => c.textContent);

  it("shows RTG waiting for truck only from the RTG's waiting_for TT chip", async () => {
    const p = truckBody(RTG_REF);
    p.chips = { ...p.chips, waiting_for: "TT", wait_cause_che: "TT01" };
    spreaderBody = p;
    await show(6, "RTG");
    expect(q("[data-chip='wait']")!.textContent).toBe("RTG waiting for truck (TT01)");
    expect(q("[data-chip='truck-wait']")).toBeNull();
  });

  it("shows RTG waiting for truck without a name, also in the fallback view", async () => {
    const p = rtgPayload(null);
    p.chips = { ...p.chips, waiting_for: "TT", wait_cause_che: null };
    spreaderBody = p;
    await show(6, "RTG");
    expect(q("[data-role='rtg-bay-view']")).toBeNull();
    expect(q("[data-chip='wait']")!.textContent).toBe("RTG waiting for truck");
  });

  it("leaves other RTG wait causes as they were", async () => {
    const p = truckBody(RTG_REF);
    p.chips = { ...p.chips, waiting_for: "dispatch", wait_cause_che: null };
    spreaderBody = p;
    await show(6, "RTG");
    expect(q("[data-chip='wait']")!.textContent).toBe("Waiting for dispatch");
    expect(texts()).not.toContain("RTG waiting for truck");
  });

  it("shows Truck waiting for RTG from the served wait_state", async () => {
    spreaderBody = truckBody(RTG_REF, { wait_state: "waiting_for_crane" });
    await show(6, "RTG");
    expect(q("[data-chip='truck-wait']")!.textContent).toBe("Truck waiting for RTG (TT01)");
    expect(q("[data-chip='wait']")?.textContent ?? "").not.toContain("RTG waiting for truck");
  });

  it("shows Truck waiting for RTG without a name when che is null", async () => {
    spreaderBody = truckBody(RTG_REF, { che: null, wait_state: "waiting_for_crane" });
    await show(6, "RTG");
    expect(q("[data-chip='truck-wait']")!.textContent).toBe("Truck waiting for RTG");
  });

  it("keeps the two wait directions as separate chips", async () => {
    const p = truckBody(RTG_REF, { che: "TT02", wait_state: "waiting_for_crane" });
    p.chips = { ...p.chips, waiting_for: "TT", wait_cause_che: "TT01" };
    spreaderBody = p;
    await show(6, "RTG");
    expect(q("[data-chip='wait']")!.textContent).toBe("RTG waiting for truck (TT01)");
    expect(q("[data-chip='truck-wait']")!.textContent).toBe("Truck waiting for RTG (TT02)");
  });

  for (const laden of [true, false, null]) {
    it("present truck alone never shows Truck waiting for RTG (laden " + String(laden) + ")", async () => {
      spreaderBody = truckBody(RTG_REF, { present: true, laden });
      await show(6, "RTG");
      expect(q("[data-role='rtg-truck']")).not.toBeNull();
      expect(q("[data-chip='truck-wait']")).toBeNull();
      expect(section().textContent).not.toContain("Truck waiting for RTG");
    });
  }

  for (const wait_state of [null, "", "waiting_for_rtg", "waiting_for_tt", true]) {
    it("ignores truck wait_state " + JSON.stringify(wait_state), async () => {
      spreaderBody = truckBody(RTG_REF, { present: true, laden: false, wait_state });
      await show(6, "RTG");
      expect(q("[data-chip='truck-wait']")).toBeNull();
      expect(section().textContent).not.toContain("Truck waiting for RTG");
    });
  }

  it("shows the truck wait label and removes it on later polls", async () => {
    const p = truckBody(RTG_REF, { wait_state: "waiting_for_crane" });
    spreaderBody = p;
    await show(6, "RTG");
    expect(q("[data-chip='truck-wait']")).not.toBeNull();
    spreaderBody = truckBody(RTG_REF, { wait_state: null });
    await tick(30000);
    expect(q("[data-chip='truck-wait']")).toBeNull();
  });

  it("uses the served wait_state independently of present", async () => {
    spreaderBody = truckBody(RTG_REF, { present: false, laden: null, wait_state: "waiting_for_crane" });
    await show(6, "RTG");
    expect(q("[data-chip='truck-wait']")!.textContent).toBe("Truck waiting for RTG (TT01)");
    expect(q("[data-role='rtg-truck']")).toBeNull();
  });

  it("leaves QC guides and wait chips unchanged", async () => {
    const p = payload({ reference: QC_REF });
    p.chips = { ...p.chips, waiting_for: "TT", wait_cause_che: "TT01" };
    spreaderBody = { ...p, context: rtgContext({ truck: { present: true, che: "TT01", laden: true, wait_state: "waiting_for_crane" } }) };
    await show(7, "QC");
    expect(q("[data-label='tt_chassis_deck_m']")!.textContent).toBe("TT deck 1.5 m");
    expect(q("[data-guide='tt_laden_top_m'] title")!.textContent).toBe("Top of the container on the truck 4.1 m");
    expect(q("[data-chip='wait']")!.textContent).toBe("Waiting for TT01");
    expect(q("[data-chip='truck-wait']")).toBeNull();
  });

  it("keeps the existing QC truck guide from the laden top", () => {
    const guides = guidesFor("QC", QC_REF, "above");
    const deck = guides.find((x) => x.key === "tt_chassis_deck_m")!;
    expect(deck.value).toBe(1.51);
    expect(deck.label).toBe("TT deck 1.5 m");
    const guide = guides.find((x) => x.key === "tt_laden_top_m")!;
    expect(guide.value).toBe(4.1);
    expect(guide.label).toBeNull();
    expect(guide.title).toBe("Top of the container on the truck 4.1 m");
    const missing = guidesFor("QC", { ...QC_REF, tt_laden_top_m: null }, "above");
    expect(missing.find((x) => x.key === "tt_laden_top_m")).toBeUndefined();
  });
});

describe("reference truck after merging #227", () => {
  it("draws no reference truck while the RTG context view is shown", async () => {
    spreaderBody = truckBody(RTG_REF);
    await show(6, "RTG");
    expect(q("[data-role='rtg-bay-view']")).not.toBeNull();
    expect(q("[data-role='rtg-truck']")).not.toBeNull();
    expect(q("[data-role='tt-chassis']")).toBeNull();
    expect(q("[data-role='tt-box']")).toBeNull();
  });

  it("draws the reference truck in the RTG fallback as a dashed faded outline with no fill", async () => {
    spreaderBody = rtgPayload(null, { reference: RTG_REF });
    await show(6, "RTG");
    expect(q("[data-role='rtg-bay-view']")).toBeNull();
    const shapes = qa("[data-role='tt-chassis'], [data-role='tt-box']");
    expect(shapes.length).toBe(2);
    for (const el of shapes) {
      expect(el.getAttribute("fill")).toBe("none");
      expect(el.getAttribute("stroke-dasharray")).toBeTruthy();
      expect(Number(el.getAttribute("stroke-opacity"))).toBeLessThan(1);
    }
  });

  it("keeps the filled QC reference truck", async () => {
    spreaderBody = payload({ reference: QC_REF });
    await show(7, "QC");
    const shapes = qa("[data-role='tt-chassis'], [data-role='tt-box']");
    expect(shapes.length).toBe(2);
    for (const el of shapes) {
      expect(el.getAttribute("fill")).not.toBe("none");
      expect(el.getAttribute("stroke-dasharray")).toBeNull();
    }
  });
});

describe("QA #213 m-1 and m-3 parser checks", () => {
  const parse = (overrides: Record<string, unknown>) => rtgContextOf(rtgPayload(rtgContext(overrides)));

  it("m-1: rejects duplicate row labels", () => {
    expect(parse({ rows: [{ label: "1", offset_m: 4.0 }, { label: "1", offset_m: 6.8 }] })).toBeNull();
  });

  it("m-1: rejects duplicate row offsets", () => {
    expect(parse({ rows: [{ label: "1", offset_m: 4.0 }, { label: "2", offset_m: 4.0 }] })).toBeNull();
  });

  it("m-1: rejects duplicate tier numbers", () => {
    expect(parse({ tiers: [{ tier: 1, top_m: 2.59 }, { tier: 1, top_m: 5.18 }] })).toBeNull();
  });

  it("m-1: rejects non-contiguous tiers", () => {
    expect(parse({ tiers: [{ tier: 1, top_m: 2.59 }, { tier: 3, top_m: 7.77 }] })).toBeNull();
    expect(parse({ tiers: [{ tier: 2, top_m: 5.18 }, { tier: 3, top_m: 7.77 }] })).toBeNull();
  });

  it("m-1: rejects tier tops that do not increase", () => {
    expect(parse({ tiers: [{ tier: 1, top_m: 2.59 }, { tier: 2, top_m: 1.0 }] })).toBeNull();
    expect(parse({ tiers: [{ tier: 1, top_m: 2.59 }, { tier: 2, top_m: 2.59 }] })).toBeNull();
  });

  it("m-1: still accepts the contract grid, including reversed row order", () => {
    expect(parse({})).not.toBeNull();
    expect(parse({ rows: [{ label: "4", offset_m: 4.0 }, { label: "3", offset_m: 6.8 }, { label: "2", offset_m: 9.6 }] })).not.toBeNull();
  });

  it("m-3 P03: rejects a grid that mixes a valid row with an invalid one", () => {
    expect(parse({ rows: [{ label: "1", offset_m: 4.0 }, { label: "2", offset_m: "x" }] })).toBeNull();
  });

  it("m-3 P04: rejects a grid that mixes a valid tier with an invalid one", () => {
    expect(parse({ tiers: [{ tier: 1, top_m: 2.59 }, { tier: 2, top_m: "x" }] })).toBeNull();
  });

  it("m-3 P05: sorts tiers served out of order", () => {
    const c = parse({ tiers: [{ tier: 3, top_m: 7.77 }, { tier: 1, top_m: 2.59 }, { tier: 2, top_m: 5.18 }] })!;
    expect(c.tiers.map((t) => t.tier)).toEqual([1, 2, 3]);
  });

  it("m-3 P08: defaults a missing lane offset to 0", () => {
    expect(parse({ truck_lane: { side: "left", label: "truck lane" } })!.lane_offset_m).toBe(0);
    expect(parse({ truck_lane: undefined })!.lane_offset_m).toBe(0);
  });
});
