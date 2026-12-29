import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type SpikeApi } from "../main";
import { che, detailFor, ok, type FakeResponse } from "../test/fixtures";
import type { DetailPayload, LiveEquipment } from "../types";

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
  spreaderBody = null;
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


import rawSamples from "./s3-rtg-samples.json?raw";
import { rtgContextOf } from "./rtgContext";
import { isSpreaderPayload, type SpreaderPayload } from "./types";
import { SVG_H, SVG_W } from "./geometry";

// Eight synthetic OES responses captured from S3 (vault a389256, fe288e5 and 6a89fca; refreshed from vault 38badc8), kept verbatim.
type Sample = Omit<SpreaderPayload, "context"> & {
  context: null | {
    bay_label: string | null;
    bay_span_labels: string[]; max_rows: number; max_tier: number;
    bay_label_source: string | null;
    rows: { label: string; offset_m: number }[];
    tiers: { tier: number; top_m: number }[];
    truck_lane: { offset_m: number };
    target_slot: null | { code: string; bay_label: string; row_label: string; tier: number; row_offset_m: number; top_m: number; role: string };
    truck: { present: boolean | null; che: string | null; laden: boolean | null; wait_state?: string | null };
    missing: string[];
  };
};
const samples = JSON.parse(rawSamples) as Sample[];
const truckStates = [
  [true, true, false],
  [false, null, false],
  [false, null, false],
  null,
  [true, false, false],
  [true, true, false],
  [true, true, false],
  [true, false, false],
] as const;

describe("RTG bay view with S3 sample payloads", () => {
  it("contains all eight responses", () => {
    expect(samples.length).toBe(8);
  });

  samples.forEach((p, i) => {
    it(`renders S3 sample ${i + 1} completely inside the plot`, async () => {
      spreaderBody = structuredClone(p);
      expect(isSpreaderPayload(p)).toBe(true);
      await show(p.equipment_id, "RTG");
      const truckWait = q("[data-chip='truck-wait']")?.textContent ?? null;
      expect(truckWait).toBe([5, 7, 8].includes(i + 1) ? "Truck waiting for RTG (TT01)" : null);
      const c = p.context;
      const parsed = rtgContextOf(structuredClone(p) as unknown as SpreaderPayload);
      expect(q("[data-chip='gantry']")!.textContent).toBe(`Block ${p.chips.block} · Bay ${p.chips.bay}`);
      const guideKeys = qa("[data-guide]").map((g) => g.getAttribute("data-guide"));
      if (!c) {
        expect(parsed).toBeNull();
        expect(q("[data-role='rtg-bay-view']")).toBeNull();
        expect(guideKeys).toEqual(expect.arrayContaining(["yard_ground_m", "trolley_home_m", "row_1", "row_4", "tier_3"]));
        expect(q("[data-role='rtg-bay-notes']")).toBeNull();
        expect(num(q("[data-guide='yard_ground_m'] line")!, "x1")).toBeGreaterThanOrEqual(10);
        return;
      }
      expect(parsed).not.toBeNull();
      expect(parsed!.bay_label).toBe(c.bay_label);
      expect(parsed!.target_slot?.code ?? null).toBe(c.target_slot?.code ?? null);
      expect(parsed!.truck).toEqual({ ...c.truck, wait_state: c.truck.wait_state ?? null });
      const rows = qa("[data-role='rtg-row-label']");
      expect(rows.map((r) => r.textContent)).toEqual(c.rows.map((r) => r.label));
      for (let j = 1; j < rows.length; j += 1) expect(num(rows[j], "x")).toBeGreaterThan(num(rows[j - 1], "x"));
      expect(qa("[data-role='rtg-slot']").length).toBe(c.rows.length * c.tiers.length);
      expect(q("[data-role='rtg-bay-caption']")!.childNodes[0].textContent).toBe(`Bay ${c.bay_label}`);
      expect(guideKeys).not.toContain("row_1");

      const ground = q("[data-guide='yard_ground_m'] line")!;
      const left = num(ground, "x1");
      const right = num(ground, "x2");
      const scale = (num(rows[1], "x") - num(rows[0], "x")) / (c.rows[1].offset_m - c.rows[0].offset_m);
      const lane = q("[data-role='rtg-truck-lane']")!;
      const laneCx = num(lane, "x") + num(lane, "width") / 2;
      expect(num(rows[0], "x") - laneCx).toBeCloseTo((c.rows[0].offset_m - c.truck_lane.offset_m) * scale, 0);

      const drawn = qa("[data-role='rtg-slot'], [data-role='rtg-truck-lane'], [data-role='rtg-truck'] rect");
      for (const el of drawn) {
        expect(num(el, "x")).toBeGreaterThanOrEqual(left - 0.2);
        expect(num(el, "x") + num(el, "width")).toBeLessThanOrEqual(right + 0.2);
        expect(num(el, "y")).toBeGreaterThanOrEqual(0);
        expect(num(el, "y") + num(el, "height")).toBeLessThanOrEqual(SVG_H);
      }
      expect(left).toBeGreaterThanOrEqual(0);
      expect(right).toBeLessThan(SVG_W);
      expect(num(q("[data-label='tier_1']")!, "x")).toBeGreaterThan(right);

      const targets = qa("[data-target='true']");
      if (c.target_slot) {
        expect(targets.length).toBe(1);
        const t = targets[0];
        expect(t.getAttribute("data-row")).toBe(c.target_slot.row_label);
        expect(t.getAttribute("data-tier")).toBe(String(c.target_slot.tier));
        expect(t.querySelector("title")!.textContent).toBe(
          `Target slot ${c.target_slot.code} (${c.target_slot.role === "pick" ? "pick" : "set-down"})`,
        );
        expect(Math.abs(num(t, "x") + num(t, "width") / 2 - (laneCx + c.target_slot.row_offset_m * scale))).toBeLessThan(0.3);
        const tierLine = q(`[data-guide='tier_${c.target_slot.tier}'] line`)!;
        expect(Math.abs(num(t, "y") - num(tierLine, "y1"))).toBeLessThan(1);
      } else {
        expect(targets.length).toBe(0);
      }

      expect(q("[data-label='tt_laden_top_m']")!.textContent).toBe("TT box top 4.1 m");
      if (c.truck.present === true) {
        const chassis = q("[data-role='rtg-truck-chassis']")!;
        expect(Math.abs((num(ground, "y1") - num(chassis, "y")) / scale - 1.51)).toBeLessThan(0.03);
        const box = q("[data-role='rtg-truck-box']");
        if (c.truck.laden === true) {
          expect(Math.abs((num(ground, "y1") - num(box!, "y")) / scale - 4.10)).toBeLessThan(0.03);
          expect(Math.abs(num(box!, "y") + num(box!, "height") - num(chassis, "y"))).toBeLessThanOrEqual(0.2);
        }
      }

      const state = truckStates[i]!;
      expect(c.truck.present).toBe(state[0]);
      if (state[0]) {
        const truck = q("[data-role='rtg-truck']")!;
        expect(truck).not.toBeNull();
        expect(truck.getAttribute("data-laden")).toBe(String(state[1]));
        expect(q("[data-role='rtg-truck-label']")!.textContent).toBe(c.truck.che);
        expect(!!q("[data-role='rtg-truck-box']")).toBe(state[1] === true);
      } else {
        expect(q("[data-role='rtg-truck']")).toBeNull();
      }

      if (c.missing.includes("no_active_leg")) {
        expect(c.bay_label_source).toBe("standing_position");
        expect(q("[data-role='rtg-bay-notes']")!.textContent).toBe("No active leg: no target slot");
      } else {
        expect(c.bay_label_source).toBe("active_leg");
        expect(q("[data-role='rtg-bay-notes']")).toBeNull();
      }
    });
  });

  it("sample 6: draws a laden receiving truck with its box after the transfer", async () => {
    const p = structuredClone(samples[5]);
    const c = p.context!;
    expect(c.target_slot!.role).toBe("pick");
    expect(c.truck.present).toBe(true);
    expect(c.truck.laden).toBe(true);
    expect(rtgContextOf(p as unknown as SpreaderPayload)!.truck).toEqual({ ...c.truck, wait_state: c.truck.wait_state ?? null });

    spreaderBody = structuredClone(p);
    await show(p.equipment_id, "RTG");
    const trucks = qa("[data-role='rtg-truck']");
    expect(trucks.length).toBe(1);
    const truck = trucks[0];
    expect(truck.getAttribute("data-laden")).toBe("true");
    const boxes = truck.querySelectorAll("[data-role='rtg-truck-box']");
    expect(boxes.length).toBe(1);
    const box = boxes[0];
    const chassis = truck.querySelector("[data-role='rtg-truck-chassis']")!;
    const lane = q("[data-role='rtg-truck-lane']")!;
    // The box rests on the chassis, centred in the truck lane.
    expect(Math.abs(num(box, "y") + num(box, "height") - num(chassis, "y"))).toBeLessThanOrEqual(0.2);
    expect(Math.abs(num(box, "x") + num(box, "width") / 2 - (num(lane, "x") + num(lane, "width") / 2))).toBeLessThanOrEqual(0.2);
    expect(num(box, "x")).toBeGreaterThanOrEqual(0);
    expect(num(box, "height")).toBeGreaterThan(0);
    expect(truck.querySelector("[data-role='rtg-truck-label']")!.textContent).toBe(c.truck.che);
    expect(truck.querySelector("title")!.textContent).toBe(`Truck ${c.truck.che}, laden in the truck lane`);
  });

  it("sample 7: draws all 6 rows and 5 tiers inside the plot with the served row labels", async () => {
    const p = structuredClone(samples[6]);
    const c = p.context!;
    const parsed = rtgContextOf(p as unknown as SpreaderPayload)!;
    expect([parsed.max_rows, parsed.max_tier]).toEqual([6, 5]);
    expect(parsed.rows).toEqual(c.rows);
    expect(parsed.tiers).toEqual(c.tiers);

    spreaderBody = structuredClone(p);
    await show(p.equipment_id, "RTG");
    const grid = q("[data-role='rtg-slot-grid']")!;
    expect(grid.getAttribute("data-rows")).toBe("6");
    expect(grid.getAttribute("data-tiers")).toBe("5");
    const rows = qa("[data-role='rtg-row-label']");
    expect(rows.map((r) => r.textContent)).toEqual(["1", "2", "3", "4", "5", "6"]);
    const slots = qa("[data-role='rtg-slot']");
    expect(slots.length).toBe(30);

    const ground = q("[data-guide='yard_ground_m'] line")!;
    const left = num(ground, "x1");
    const right = num(ground, "x2");
    const top = num(q("[data-guide='h_top_m'] line")!, "y1");
    const bottom = num(ground, "y1");
    for (let ri = 0; ri < c.rows.length; ri += 1) {
      const column = qa(`[data-role='rtg-slot'][data-row='${c.rows[ri].label}']`);
      expect(column.map((e) => e.getAttribute("data-tier"))).toEqual(["1", "2", "3", "4", "5"]);
      for (let ti = 0; ti < column.length; ti += 1) {
        const e = column[ti];
        expect(Math.abs(num(e, "x") + num(e, "width") / 2 - num(rows[ri], "x"))).toBeLessThanOrEqual(0.2);
        expect(num(e, "x")).toBeGreaterThanOrEqual(left - 0.2);
        expect(num(e, "x") + num(e, "width")).toBeLessThanOrEqual(right + 0.2);
        expect(num(e, "y")).toBeGreaterThanOrEqual(top - 0.2);
        expect(num(e, "y") + num(e, "height")).toBeLessThanOrEqual(bottom + 0.2);
        if (ti > 0) expect(num(e, "y")).toBeLessThan(num(column[ti - 1], "y"));
      }
    }
    expect(left).toBeGreaterThanOrEqual(0);
    expect(top).toBeGreaterThanOrEqual(0);
    expect(right).toBeLessThan(num(q("[data-label='tier_5']")!, "x"));
    for (const label of qa("[data-label]")) {
      const y = num(label, "y");
      expect(y).toBeGreaterThanOrEqual(8);
      expect(y).toBeLessThanOrEqual(SVG_H);
    }
    expect(qa("[data-role='rtg-row-label']").every((r) => num(r, "x") >= left && num(r, "x") <= right)).toBe(true);
    const targets = qa("[data-target='true']");
    expect(targets.map((t) => [t.getAttribute("data-row"), t.getAttribute("data-tier")])).toEqual([["6", "5"]]);
  });

  it("sample 8: draws the reversed block in the served lane-side order with the served bay label", async () => {
    const p = structuredClone(samples[7]);
    const c = p.context!;
    const parsed = rtgContextOf(p as unknown as SpreaderPayload)!;
    expect(parsed.rows).toEqual(c.rows);
    expect(parsed.bay_label).toBe(c.bay_label);
    expect(parsed.bay_span_labels).toEqual(c.bay_span_labels);

    spreaderBody = structuredClone(p);
    await show(p.equipment_id, "RTG");
    const lane = q("[data-role='rtg-truck-lane']")!;
    const laneCx = num(lane, "x") + num(lane, "width") / 2;
    const rows = qa("[data-role='rtg-row-label']").sort((a, b) => num(a, "x") - num(b, "x"));
    expect(rows.map((r) => r.textContent)).toEqual(c.rows.map((r) => r.label));
    expect(rows.map((r) => r.textContent)).toEqual(["1", "2", "3", "4"]);
    expect(rows.every((r) => num(r, "x") > laneCx)).toBe(true);
    const columns = ["1", "2", "3", "4"].map((label) => num(q(`[data-role='rtg-slot'][data-row='${label}'][data-tier='1']`)!, "x"));
    expect([...columns].sort((a, b) => a - b)).toEqual(columns);
    expect(q("[data-role='rtg-bay-caption']")!.childNodes[0].textContent).toBe(`Bay ${c.bay_label}`);
    expect(q("[data-chip='gantry']")!.textContent).toBe(`Block ${p.chips.block} · Bay ${p.chips.bay}`);
    const targets = qa("[data-target='true']");
    expect(targets.length).toBe(1);
    expect(Math.abs(num(targets[0], "x") + num(targets[0], "width") / 2 - num(rows[0], "x"))).toBeLessThanOrEqual(0.2);
    expect(targets[0].getAttribute("data-tier")).toBe("2");
  });

  it("sample 8 variant: never re-sorts served row labels and keeps served even-bay span labels", async () => {
    // Derived from sample 8 to prove the frontend does not sort labels itself.
    const p = structuredClone(samples[7]);
    const c = p.context!;
    const labels = ["04", "03", "02", "01"];
    c.rows = c.rows.map((r, i) => ({ ...r, label: labels[i] }));
    c.bay_label = "06";
    c.bay_span_labels = ["07", "05"];
    p.chips.bay = "06";
    c.target_slot = { ...c.target_slot!, bay_label: "06", row_label: "03", row_offset_m: c.rows[1].offset_m };
    const parsed = rtgContextOf(p as unknown as SpreaderPayload)!;
    expect(parsed.rows.map((r) => r.label)).toEqual(labels);
    expect(parsed.bay_span_labels).toEqual(["07", "05"]);

    spreaderBody = structuredClone(p);
    await show(p.equipment_id, "RTG");
    const rows = qa("[data-role='rtg-row-label']").sort((a, b) => num(a, "x") - num(b, "x"));
    expect(rows.map((r) => r.textContent)).toEqual(labels);
    expect(qa("[data-role='rtg-slot-grid']").length).toBe(1);
    expect(qa("[data-role='rtg-slot']").length).toBe(12);
    const caption = q("[data-role='rtg-bay-caption']")!;
    expect(caption.childNodes[0].textContent).toBe("Bay 06 (40 ft: 07 + 05)");
    expect(caption.querySelector("title")!.textContent).toBe("One 40 ft bay covering 20 ft cells 07 and 05");
    expect(qa("[data-target='true']").map((t) => t.getAttribute("data-row"))).toEqual(["03"]);
  });

  it("switches between a context view and the original fallback guides without keeping the extra padding", async () => {
    spreaderBody = structuredClone(samples[3]);
    await show(samples[3].equipment_id, "RTG");
    const before = attrsGround();
    spreaderBody = structuredClone(samples[3]);
    addIncremental(samples[4], 9000);
    await tick(2000);
    expect(q("[data-role='rtg-bay-view']")).not.toBeNull();
    expect(attrsGround()).not.toEqual(before);
    addIncremental(samples[3], 11000);
    await tick(2000);
    expect(q("[data-role='rtg-bay-view']")).toBeNull();
    const ground = q("[data-guide='yard_ground_m'] line")!;
    expect(guideRowX()).toBeCloseTo(num(ground, "x1") + (num(ground, "x2") - num(ground, "x1")) * 4 / 12.4, 0);
  });
});

function attrsGround() {
  const g = q("[data-guide='yard_ground_m'] line")!;
  return [num(g, "x1"), num(g, "x2")];
}
function guideRowX() {
  return num(q("[data-guide='row_1'] line")!, "x1");
}
function addIncremental(p: Sample, sim: number) {
  const next = structuredClone(p);
  next.latest = { ...next.latest!, sim_time_ms: sim };
  next.samples = [{ ...next.samples[next.samples.length - 1], sim_time_ms: sim }];
  spreaderBody = next;
}
