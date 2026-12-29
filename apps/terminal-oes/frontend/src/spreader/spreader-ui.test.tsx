import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type SpikeApi } from "../main";
import { che, detailFor, ok, status, type FakeResponse } from "../test/fixtures";
import type { DetailPayload, LiveEquipment } from "../types";
import { payload, sample, QC_REF, RTG_REF } from "./spreader-logic.test";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PAGE = `
  <aside class="equipment-list"><div id="oes-react-fleet" class="react-spike-island"></div></aside>
  <aside class="inspector"><div id="oes-react-detail" class="react-spike-island" data-detail-url="/equipment/0/live.json"></div>
    <div class="inspector-body" data-role="inspector-live"></div>
  </aside>`;

type Handler = (url: string, init: RequestInit) => FakeResponse | Promise<FakeResponse>;

let calls: Array<{ url: string; init: RequestInit }>;
let spreader: Handler;
let details: Map<number, DetailPayload>;
let fleet: LiveEquipment[];
let api: SpikeApi | null;
let visibility: DocumentVisibilityState;

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const spreaderCalls = () => calls.filter((c) => c.url.includes("/spreader.json")).map((c) => c.url);
const section = () => document.querySelector("#oes-react-detail [data-role='spreader-side-profile']") as HTMLElement | null;
const chip = (key: string) => document.querySelector(`[data-role='spreader-side-profile'] [data-chip='${key}']`)?.textContent ?? null;

function setVisibility(value: DocumentVisibilityState) {
  visibility = value;
  document.dispatchEvent(new Event("visibilitychange"));
}

async function select(id: number | null) {
  await act(async () => { api!.select(id); });
  await tick(0);
  await tick(0);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  document.body.innerHTML = PAGE;
  visibility = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
  calls = [];
  details = new Map();
  fleet = [];
  spreader = () => ok(payload());
  vi.stubGlobal("fetch", vi.fn((url: string, init: RequestInit) => {
    calls.push({ url, init });
    if (url.includes("/spreader.json")) return Promise.resolve(spreader(url, init));
    if (url.startsWith("/equipment/live.json")) return Promise.resolve(ok({ generated_at: "x", equipment: fleet }));
    const id = Number((url.match(/^\/equipment\/(\d+)\/live\.json$/) || [])[1]);
    const d = details.get(id);
    return Promise.resolve(d ? ok(d) : status(404));
  }));
  api = null;
});

afterEach(() => {
  if (api) act(() => api!.unmount());
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function start() {
  window.history.replaceState(null, "", "/equipment/");
  await act(async () => { api = mount(window, document); });
  await tick(0);
}

function addMachine(id: number, type: string, name = type + "01") {
  const item = che(id, { type, name });
  fleet.push(item);
  details.set(id, detailFor(item));
}

describe("placement and scoping", () => {
  it("QC: section renders inside #oes-react-detail below the facts grid; first load has no since_sim_ms", async () => {
    addMachine(7, "QC");
    await start();
    await select(7);
    const sec = section()!;
    expect(sec).not.toBeNull();
    expect(sec.closest("#oes-react-detail")).not.toBeNull();
    const facts = document.querySelector("#oes-react-detail .facts")!;
    expect(facts.compareDocumentPosition(sec) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(sec.querySelector("h3")!.textContent).toBe("Spreader side-profile");
    expect(spreaderCalls()).toEqual(["/equipment/7/spreader.json"]);
    expect(document.querySelector("[data-role='inspector-live'] [data-role='spreader-side-profile']")).toBeNull();
  });

  it("STS and RTG request spreader.json; a TT never does", async () => {
    addMachine(3, "TT");
    addMachine(4, "STS");
    addMachine(5, "RTG");
    spreader = (url) => ok(url.includes("/5/") ? payload({ equipment_id: 5, kind: "RTG", code: "RTG01", reference: RTG_REF }) : payload({ equipment_id: 4 }));
    await start();
    await select(3);
    await tick(4000);
    expect(spreaderCalls()).toEqual([]);
    expect(section()).toBeNull();
    await select(4);
    expect(spreaderCalls()).toContain("/equipment/4/spreader.json");
    await select(5);
    expect(spreaderCalls()).toContain("/equipment/5/spreader.json");
    expect(section()!.getAttribute("data-kind")).toBe("RTG");
  });

  it("404 not_spreader_equipment hides the section and stops polling", async () => {
    addMachine(7, "QC");
    spreader = () => status(404);
    await start();
    await select(7);
    expect(section()).toBeNull();
    const n = spreaderCalls().length;
    await tick(6000);
    expect(spreaderCalls().length).toBe(n);
  });

  it("nothing selected: no section", async () => {
    await start();
    expect(section()).toBeNull();
    expect(spreaderCalls()).toEqual([]);
  });
});

describe("polling", () => {
  it("later polls are incremental with since_sim_ms and merge", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = (url) => {
      n += 1;
      if (!url.includes("since_sim_ms")) return ok(payload());
      return ok(payload({ samples: [sample(12000, 12, 6)], latest: { ...payload().latest!, sim_time_ms: 12000 } }));
    };
    await start();
    await select(7);
    await tick(2000);
    expect(spreaderCalls()[1]).toBe("/equipment/7/spreader.json?since_sim_ms=10000");
    expect(n).toBe(2);
    // 3 samples held: 2 segments
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(2);
  });

  it("sends If-None-Match and keeps the trail on 304", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = (_url, init) => {
      n += 1;
      if (n === 1) return ok(payload(), '"abc"');
      expect((init.headers as Record<string, string>)["If-None-Match"]).toBe('"abc"');
      return { status: 304, type: "basic", headers: new Headers({ ETag: '"abc"' }), json: async () => ({}) };
    };
    await start();
    await select(7);
    await tick(2000);
    expect(n).toBe(2);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
  });

  it("pauses while the tab is hidden", async () => {
    addMachine(7, "QC");
    await start();
    await select(7);
    setVisibility("hidden");
    const n = spreaderCalls().length;
    await tick(6000);
    expect(spreaderCalls().length).toBe(n);
    setVisibility("visible");
    await tick(0);
    expect(spreaderCalls().length).toBe(n + 1);
  });

  it("switching equipment aborts the old request and never shows the old crane", async () => {
    addMachine(7, "QC");
    addMachine(8, "QC", "QC02");
    let release: ((r: FakeResponse) => void) | null = null;
    let signal: AbortSignal | undefined;
    spreader = (url, init) => {
      if (url.startsWith("/equipment/7/")) {
        signal = init.signal as AbortSignal;
        return new Promise<FakeResponse>((resolve) => { release = resolve; });
      }
      return ok(payload({ equipment_id: 8, code: "QC02" }));
    };
    await start();
    await select(7);
    await select(8);
    expect(signal?.aborted).toBe(true);
    await act(async () => { release!(ok(payload({ code: "QC-OLD" }))); });
    await tick(0);
    expect(section()!.querySelector("svg")!.getAttribute("aria-label")).toContain("QC02");
    expect(section()!.querySelector("svg")!.getAttribute("aria-label")).not.toContain("QC-OLD");
  });

  it("scenario reset (sim time goes backwards) clears the buffer and refetches the full window", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => {
      n += 1;
      if (n === 1) return ok(payload());
      if (n === 2) return ok(payload({ samples: [sample(500, 3, 1)], latest: { ...payload().latest!, sim_time_ms: 500 } }));
      return ok(payload({ samples: [sample(300, 2, 1), sample(500, 3, 1)], latest: { ...payload().latest!, sim_time_ms: 500 } }));
    };
    await start();
    await select(7);
    await tick(2000);
    await tick(0);
    await tick(0);
    const urls = spreaderCalls();
    expect(urls[1]).toContain("since_sim_ms=10000");
    expect(urls[2]).toBe("/equipment/7/spreader.json");
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
  });

  it("poll failure keeps the last trail and shows Connection lost", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => { n += 1; return n === 1 ? ok(payload()) : status(503); };
    await start();
    await select(7);
    await tick(2000);
    expect(section()!.textContent).toContain("Connection lost");
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
  });

  it("new-session gap (samples [], latest unchanged, latest.edge null) clears the held trail", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => {
      n += 1;
      if (n === 1) return ok(payload());
      // rebind gap: empty delta, same latest.sim_time_ms as run 1, edge null
      return ok(payload({ samples: [], latest: { ...payload().latest!, edge: null } }));
    };
    await start();
    await select(7);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
    await tick(2000);
    expect(spreaderCalls()[1]).toContain("since_sim_ms=10000");
    await tick(0);
    await tick(0);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(0);
    expect(section()!.textContent).toContain("No spreader telemetry yet.");
    await tick(4000);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(0);
  });

  it("new-session gap with latest null clears the held trail", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => { n += 1; return n === 1 ? ok(payload()) : ok(payload({ samples: [], latest: null })); };
    await start();
    await select(7);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
    await tick(2000);
    await tick(0);
    await tick(0);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(0);
    expect(section()!.textContent).toContain("No spreader telemetry yet.");
  });

  it("empty incremental samples with latest.edge !== null keeps the held trail", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => {
      n += 1;
      if (n === 1) return ok(payload());
      return ok(payload({ samples: [], latest: { ...payload().latest!, edge: false } }));
    };
    await start();
    await select(7);
    await tick(2000);
    await tick(2000);
    expect(spreaderCalls()[1]).toContain("since_sim_ms=10000");
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
    expect(section()!.textContent).not.toContain("No spreader telemetry yet.");
  });

  it("initial non-404 failure shows the section with Connection lost and keeps polling", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => { n += 1; return n <= 2 ? status(503) : ok(payload()); };
    await start();
    await select(7);
    expect(section()).not.toBeNull();
    expect(section()!.textContent).toContain("Spreader side-profile");
    expect(section()!.textContent).toContain("Connection lost");
    expect(section()!.querySelector("svg")).toBeNull();
    await tick(2000);
    expect(section()!.textContent).toContain("Connection lost");
    await tick(2000);
    expect(section()!.querySelector("svg")).not.toBeNull();
    expect(section()!.textContent).not.toContain("Connection lost");
  });

  it("initial 404 keeps the section hidden", async () => {
    addMachine(7, "QC");
    spreader = () => status(404);
    await start();
    await select(7);
    expect(section()).toBeNull();
  });

  it("M40: a payload for another equipment_id is ignored", async () => {
    addMachine(7, "QC");
    let n = 0;
    spreader = () => {
      n += 1;
      if (n === 1) return ok(payload());
      return ok(payload({ equipment_id: 99, code: "QC-OTHER", samples: [sample(12000, 1, 1), sample(14000, 2, 2), sample(16000, 3, 3)], latest: { ...payload().latest!, sim_time_ms: 16000 } }));
    };
    await start();
    await select(7);
    await tick(2000);
    expect(n).toBe(2);
    expect(section()!.querySelectorAll("[data-leg]")).toHaveLength(1);
    expect(section()!.querySelector("svg")!.getAttribute("aria-label")).not.toContain("QC-OTHER");
  });

  it("M43: '<' in payload text is escaped in the SVG markup", async () => {
    addMachine(7, "QC");
    const p = payload({
      code: "QC<b>",
      samples: [sample(8000, 18, 4), sample(10000, 19, 5, { twistlock_locked: true })],
      latest: { ...payload().latest!, twistlock_locked: true, hoist_height_m: 19 },
    });
    p.chips.container_number = "<img src=x>";
    spreader = () => ok(p);
    await start();
    await select(7);
    const svg = section()!.querySelector("svg")!;
    expect(svg.querySelector("img")).toBeNull();
    expect(svg.querySelector("b")).toBeNull();
    expect(svg.innerHTML).toContain("&lt;img src=x&gt;");
    expect(svg.getAttribute("aria-label")).toContain("QC<b>");
    expect(section()!.querySelector("[data-role='spreader-container'] title")!.textContent).toBe("<img src=x>");
  });

  it("empty window draws guides and says no telemetry yet", async () => {
    addMachine(7, "QC");
    spreader = () => ok(payload({ samples: [], latest: null }));
    await start();
    await select(7);
    expect(section()!.textContent).toContain("No spreader telemetry yet.");
    expect(section()!.querySelectorAll("[data-guide]").length).toBeGreaterThan(5);
  });
});

describe("rendering", () => {
  it.each([["QC", QC_REF], ["RTG", RTG_REF]] as const)("%s renders the truck chassis and the box above it", async (kind, ref) => {
    addMachine(7, kind);
    spreader = () => ok(payload({ kind, code: kind + "01", reference: { ...ref } }));
    await start();
    await select(7);
    const chassis = section()!.querySelector("[data-role='tt-chassis']");
    const box = section()!.querySelector("[data-role='tt-box']");
    expect(chassis).not.toBeNull();
    expect(box).not.toBeNull();
    expect(Math.abs(Number(box!.getAttribute("y")) + Number(box!.getAttribute("height")) - Number(chassis!.getAttribute("y")))).toBeLessThanOrEqual(0.11);
  });


  it("QC above-deck labels, tooltips on subtle guides, laden/empty legend, chips", async () => {
    addMachine(7, "QC");
    spreader = () => ok(payload({ samples: [sample(8000, 18, 4), sample(10000, 19, 5, { twistlock_locked: true })], latest: { ...payload().latest!, twistlock_locked: true, hoist_height_m: 19 } }));
    await start();
    await select(7);
    const sec = section()!;
    const labels = [...sec.querySelectorAll("text[data-label]")].map((n) => n.textContent).sort();
    expect(labels).toEqual(["19.6 / 21.6 m", "Coaming 16 m", "Quay 0 m", "TT deck 1.5 m"].sort());
    expect(sec.querySelector("[data-guide='deck_top_m'] title")!.textContent).toContain("Deck top");
    expect(sec.querySelector("[data-guide='tt_laden_top_m'] title")!.textContent).toBe("Top of the container on the truck 4.1 m");
    expect(sec.querySelector("svg")!.getAttribute("data-deck")).toBe("above");
    expect(sec.querySelector("[data-leg='laden']")).not.toBeNull();
    expect(sec.textContent).toContain("Laden (twistlock locked)");
    expect(sec.querySelector("[data-role='spreader-container']")).not.toBeNull();
    expect(chip("twistlock")).toBe("Locked");
    expect(chip("size")).toBe("—");
    expect(sec.textContent).not.toMatch(/\b(20|40) ft/);
  });

  it("QC below-deck move labels the 17.5 / 19.5 pair and shades below deck", async () => {
    addMachine(7, "QC");
    spreader = () => ok(payload({ samples: [sample(8000, 14, 30), sample(10000, -2, 30)], latest: { ...payload().latest!, hoist_height_m: -2 } }));
    await start();
    await select(7);
    const sec = section()!;
    const labels = [...sec.querySelectorAll("text[data-label]")].map((n) => n.textContent).sort();
    expect(labels).toEqual(["17.5 / 19.5 m", "Coaming 16 m", "Quay 0 m", "TT deck 1.5 m"].sort());
    expect(sec.textContent).toContain("below deck (hold)");
  });

  it("wait chip, fast-mode caveat, stale greys out", async () => {
    addMachine(7, "QC");
    const p = payload();
    p.chips.wait_cause_che = "TT02";
    p.chips.representative = false;
    spreader = () => ok(p);
    await start();
    await select(7);
    expect(chip("wait")).toBe("Waiting for TT02");
    expect(section()!.textContent).toContain("Fast mode — not representative");
    expect(section()!.textContent).toContain("Fast profile is active — timing figures are not representative.");
  });

  it("RTG shows Block · Bay with zero padding and gantrying", async () => {
    addMachine(5, "RTG");
    const p = payload({ equipment_id: 5, kind: "RTG", code: "RTG01", reference: RTG_REF });
    p.chips.block = "B1";
    p.chips.bay = "01";
    p.chips.gantrying = true;
    spreader = () => ok(p);
    await start();
    await select(5);
    expect(chip("gantry")).toBe("Block B1 · Bay 01 · gantrying");
    expect(section()!.querySelector("[data-guide='row_4']")).not.toBeNull();
    expect(section()!.textContent).toContain("truck lane");
    expect(section()!.textContent).not.toContain("lane (land side)");
  });

  it("stale keeps the trail and marks the section frozen", async () => {
    addMachine(7, "QC");
    const p = payload();
    p.chips.freshness.stale = true;
    spreader = () => ok(p);
    await start();
    await select(7);
    expect(chip("freshness")).toBe("Stale");
    expect(section()!.classList.contains("sp-frozen")).toBe(true);
  });
});

describe("QA #197 n-1 mutation gaps (UI)", () => {
  const dotLabel = () => section()!.querySelector("[data-role='spreader-dot'] text")?.textContent ?? null;

  it("M44: stale or disconnected stops the display clock and holds the newest sample", async () => {
    for (const mode of ["stale", "disconnected"] as const) {
      document.body.innerHTML = PAGE;
      addMachine(7, "QC");
      const p = payload();
      if (mode === "stale") p.chips.freshness.stale = true;
      else p.chips.freshness.connected = false;
      spreader = () => ok(p);
      await start();
      await select(7);
      // Samples 8000 → (8, 4) and 10000 → (10, 5); the live display clock lags one
      // 2000 ms working cadence, so a running clock would draw near (8, 4).
      expect(dotLabel(), mode).toBe("10 / 5");
      await tick(1000);
      expect(dotLabel(), mode).toBe("10 / 5");
      act(() => api!.unmount());
      api = null;
      fleet = [];
      details = new Map();
    }
  });

  it("M44 control: while live, the display clock lags one working cadence", async () => {
    addMachine(7, "QC");
    await start();
    await select(7);
    expect(dotLabel()).toBe("8 / 4");
  });

  it("M45: the visibilitychange listener is removed when the section unmounts", async () => {
    const live = new Set<unknown>();
    const add = document.addEventListener.bind(document);
    const remove = document.removeEventListener.bind(document);
    const addSpy = vi.spyOn(document, "addEventListener").mockImplementation(((type: string, fn: any, opts: any) => {
      if (type === "visibilitychange") live.add(fn);
      return add(type, fn, opts);
    }) as typeof document.addEventListener);
    const removeSpy = vi.spyOn(document, "removeEventListener").mockImplementation(((type: string, fn: any, opts: any) => {
      if (type === "visibilitychange") live.delete(fn);
      return remove(type, fn, opts);
    }) as typeof document.removeEventListener);
    try {
      addMachine(3, "TT");
      addMachine(7, "QC");
      await start();
      const base = live.size;
      await select(7);
      expect(section()).not.toBeNull();
      // detail poller + spreader section listeners
      expect(live.size).toBe(base + 2);
      await select(3);
      expect(section()).toBeNull();
      expect(live.size).toBe(base + 1);
      act(() => api!.unmount());
      api = null;
      expect(live.size).toBe(0);
      const n = spreaderCalls().length;
      setVisibility("hidden");
      setVisibility("visible");
      await tick(6000);
      expect(spreaderCalls().length).toBe(n);
    } finally {
      addSpy.mockRestore();
      removeSpy.mockRestore();
    }
  });

  it("R04: a first load during the new-session gap does not clear and refetch on every full poll", async () => {
    addMachine(7, "QC");
    spreader = () => ok(payload({ samples: [], latest: { ...payload().latest!, edge: null } }));
    await start();
    await select(7);
    expect(section()!.textContent).toContain("No spreader telemetry yet.");
    await tick(4000);
    const urls = spreaderCalls();
    expect(urls.every((u) => u === "/equipment/7/spreader.json")).toBe(true);
    expect(urls).toHaveLength(3);
    expect(section()!.textContent).toContain("No spreader telemetry yet.");
  });

  it("R04 control: a first load during a latest-null gap keeps one request per poll", async () => {
    addMachine(7, "QC");
    spreader = () => ok(payload({ samples: [], latest: null }));
    await start();
    await select(7);
    await tick(4000);
    expect(spreaderCalls()).toHaveLength(3);
  });

  it("R08: nothing is shown while the first spreader.json response is still pending", async () => {
    addMachine(7, "QC");
    let release: ((r: FakeResponse) => void) | null = null;
    spreader = () => new Promise<FakeResponse>((resolve) => { release = resolve; });
    await start();
    await select(7);
    expect(spreaderCalls()).toHaveLength(1);
    expect(section()).toBeNull();
    expect(document.querySelector("#oes-react-detail")!.textContent).not.toContain("Connection lost");
    await act(async () => { release!(status(503)); });
    await tick(0);
    expect(section()).not.toBeNull();
    expect(section()!.textContent).toContain("Connection lost");
  });

  it("R13: the QC bottom-left caption reads 'lane (land side)', not 'truck lane'", async () => {
    addMachine(7, "QC");
    await start();
    await select(7);
    const captions = [...section()!.querySelectorAll("svg text.sp-axis")].map((n) => n.textContent);
    expect(captions).toContain("lane (land side)");
    expect(captions).not.toContain("truck lane");
  });

  it("SME optional: permanent QC guide labels keep vertical separation (above- and below-deck)", async () => {
    const FONT_PX = 8; // .sp-label font-size in equipment_console.html
    for (const below of [false, true]) {
      document.body.innerHTML = PAGE;
      addMachine(7, "QC");
      spreader = () => ok(below
        ? payload({ samples: [sample(8000, 14, 30), sample(10000, -2, 30)], latest: { ...payload().latest!, hoist_height_m: -2 } })
        : payload({ samples: [sample(8000, 18, 4), sample(10000, 19, 5)], latest: { ...payload().latest!, hoist_height_m: 19 } }));
      await start();
      await select(7);
      const sec = section()!;
      expect(sec.querySelector("svg")!.getAttribute("data-deck")).toBe(below ? "below" : "above");
      const labels = [...sec.querySelectorAll("svg text.sp-label[data-label]")]
        .map((n) => ({ text: n.textContent, x: Number(n.getAttribute("x")), y: Number(n.getAttribute("y")) }));
      expect(labels).toHaveLength(4);
      expect(new Set(labels.map((l) => l.x)).size).toBe(1);
      const ys = labels.map((l) => l.y).sort((a, b) => a - b);
      for (let i = 1; i < ys.length; i += 1) {
        expect(ys[i] - ys[i - 1], `${below ? "below" : "above"}: ${labels.map((l) => `${l.text}@${l.y}`).join(", ")}`).toBeGreaterThanOrEqual(FONT_PX);
      }
      act(() => api!.unmount());
      api = null;
      fleet = [];
      details = new Map();
    }
  });
});
