import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPoller, INTERVAL_MS, type PollerOptions } from "./poller";
import { ok, status, type FakeResponse } from "./test/fixtures";

interface Box { equipment: number[] }
const isBox = (payload: unknown): payload is Box => !!payload && Array.isArray((payload as Box).equipment);

function setup(overrides: Partial<PollerOptions<Box>> = {}) {
  let hidden = false;
  const replies: Array<FakeResponse | Promise<FakeResponse> | (() => Promise<FakeResponse>)> = [];
  const fetch = vi.fn((_url: string, init?: RequestInit) => {
    void init;
    const next = replies.shift() ?? ok({ equipment: [1] }, '"same"');
    return typeof next === "function" ? next() : Promise.resolve(next);
  });
  const onPayload = vi.fn();
  const onNotModified = vi.fn();
  const onFailure = vi.fn();
  const poller = createPoller<Box>({
    url: "/equipment/live.json",
    fetch: fetch as unknown as typeof globalThis.fetch,
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id as ReturnType<typeof setTimeout>),
    isHidden: () => hidden,
    validate: isBox,
    onPayload,
    onNotModified,
    onFailure,
    ...overrides,
  });
  return { poller, fetch, replies, onPayload, onNotModified, onFailure, setHidden: (value: boolean) => { hidden = value; } };
}

describe("createPoller", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("polls at once, then every 2 s after the previous answer", async () => {
    const { poller, fetch, onPayload } = setup();
    await poller.start();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(onPayload).toHaveBeenCalledWith({ equipment: [1] });
    await vi.advanceTimersByTimeAsync(INTERVAL_MS - 1);
    expect(fetch).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetch).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(INTERVAL_MS * 3);
    expect(fetch).toHaveBeenCalledTimes(5);
    poller.stop();
  });

  it("sends the last ETag and treats 304 as fresh", async () => {
    const { poller, fetch, replies, onNotModified, onPayload } = setup();
    replies.push(ok({ equipment: [1] }, '"v1"'), status(304));
    await poller.start();
    await vi.advanceTimersByTimeAsync(INTERVAL_MS);
    const second = fetch.mock.calls[1][1] as RequestInit;
    expect((second.headers as Record<string, string>)["If-None-Match"]).toBe('"v1"');
    expect(second.redirect).toBe("manual");
    expect(onPayload).toHaveBeenCalledTimes(1);
    expect(onNotModified).toHaveBeenCalledTimes(1);
    poller.stop();
  });

  it("pauses while the tab is hidden and polls at once when it is shown again", async () => {
    const { poller, fetch, setHidden } = setup();
    await poller.start();
    setHidden(true);
    poller.onVisibilityChange();
    await vi.advanceTimersByTimeAsync(INTERVAL_MS * 5);
    expect(fetch).toHaveBeenCalledTimes(1);
    setHidden(false);
    poller.onVisibilityChange();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(INTERVAL_MS);
    expect(fetch).toHaveBeenCalledTimes(3);
    poller.stop();
  });

  it("does not start while hidden", async () => {
    const { poller, fetch, setHidden } = setup();
    setHidden(true);
    expect(await poller.start()).toBe("hidden");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("reports failures and keeps polling, so the next good answer recovers", async () => {
    const { poller, replies, onFailure, onPayload } = setup();
    replies.push(status(500), () => Promise.reject(new Error("offline")), status(302), ok({ nope: 1 }));
    await poller.start();
    await vi.advanceTimersByTimeAsync(INTERVAL_MS * 4);
    expect(onFailure.mock.calls.map((call) => call[0])).toEqual(["http", "network", "redirect", "invalid"]);
    expect(onPayload).toHaveBeenCalledTimes(1);
    poller.stop();
  });

  it("times out a hanging request", async () => {
    const { poller, replies, onFailure } = setup({ timeoutMs: 5000 });
    replies.push(new Promise<FakeResponse>(() => {}));
    const first = poller.start();
    await vi.advanceTimersByTimeAsync(5000);
    expect(await first).toBe("timeout");
    expect(onFailure).toHaveBeenCalledWith("timeout", null);
    poller.stop();
  });

  it("never calls back after stop(), even when the answer arrives later", async () => {
    let release: (value: FakeResponse) => void = () => {};
    const { poller, fetch, replies, onPayload, onFailure } = setup();
    replies.push(new Promise<FakeResponse>((resolve) => { release = resolve; }));
    const first = poller.start();
    poller.stop();
    release(ok({ equipment: [9] }));
    expect(await first).toBe("aborted");
    await vi.advanceTimersByTimeAsync(INTERVAL_MS * 3);
    expect(onPayload).not.toHaveBeenCalled();
    expect(onFailure).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect((fetch.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true);
  });
});
