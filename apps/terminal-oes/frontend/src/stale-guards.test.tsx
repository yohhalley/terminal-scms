// TL review n-1 (D-125): pin F4's stale-data guards. In the real poller,
// stop() aborts the old request and drops late answers, so removing the three
// guards (the panel's `data.equipment.id === selectedId` check, the hook's
// `held.url === url` check and the reset on url change) still passed. Here the
// poller module is replaced by one whose stop() does nothing and which lets the
// test deliver a late answer from the previous machine's poll. The guards must
// then keep that answer off the panel by themselves.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PollerOptions } from "./poller";
import { detailFor, che } from "./test/fixtures";

const pollers: Array<{ url: string; deliver: (payload: unknown) => void }> = [];

vi.mock("./poller", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./poller")>();
  return {
    ...actual,
    createPoller<T>(options: PollerOptions<T>) {
      pollers.push({ url: options.url, deliver: (payload) => options.onPayload(payload as T) });
      return {
        start: async () => "ok" as const,
        poll: async () => "ok" as const,
        stop: () => undefined, // a stopped poller that still reports, unlike the real one
        onVisibilityChange: () => undefined,
        running: true,
      };
    },
  };
});

const { mount } = await import("./main");
type Api = ReturnType<typeof mount>;

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let api: Api = null;

beforeEach(() => {
  pollers.length = 0;
  document.body.innerHTML = '<aside class="equipment-list"><div id="oes-react-fleet" data-site-id=""></div></aside>'
    + '<aside class="inspector"><div id="oes-react-detail" data-detail-url="/equipment/0/live.json"></div></aside>';
  window.history.replaceState(null, "", "/equipment/?equipment=2");
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
});

afterEach(async () => {
  await act(async () => { api?.unmount(); });
  document.body.innerHTML = "";
});

const panel = () => document.querySelector("#oes-react-detail [data-role='react-detail']") as HTMLElement;
const shownName = () => panel().querySelector(".identity h2")?.textContent ?? null;
const detailPollers = (id: number) => pollers.filter((p) => p.url === "/equipment/" + id + "/live.json");

describe("n-1: F4 stale-data guards without the poller's stop()", () => {
  it("a late answer from the previous machine's poll is not shown after the switch", async () => {
    await act(async () => { api = mount(window, document); });
    const tt02 = che(2, {});
    const tt03 = che(3, { powered_on: false });
    expect(detailPollers(2)).toHaveLength(1);
    await act(async () => { detailPollers(2)[0].deliver(detailFor(tt02)); });
    expect(shownName()).toBe(tt02.name);

    await act(async () => { api!.select(3); });
    expect(detailPollers(3)).toHaveLength(1);
    // Right after the switch, before TT03 answers, TT02 must not be shown (reset on url change).
    expect(shownName()).toBeNull();
    await act(async () => { detailPollers(3)[0].deliver(detailFor(tt03)); });
    expect(shownName()).toBe(tt03.name);

    // TT02's poll reports late although the selection moved on.
    await act(async () => { detailPollers(2)[0].deliver(detailFor(tt02)); });
    // Without the guards this late answer would replace TT03 with TT02.
    expect(shownName()).not.toBe(tt02.name);
    expect(panel().querySelector("[data-che-id='2']")).toBeNull();
    expect(panel().getAttribute("data-selected-id")).toBe("3");
  });

  it("an answer for another machine on the selected machine's own poll is not shown", async () => {
    await act(async () => { api = mount(window, document); });
    const tt02 = che(2, {});
    await act(async () => { detailPollers(2)[0].deliver(detailFor(che(5, {}))); });
    expect(shownName()).toBeNull();
    await act(async () => { detailPollers(2)[0].deliver(detailFor(tt02)); });
    expect(shownName()).toBe(tt02.name);
  });
});
