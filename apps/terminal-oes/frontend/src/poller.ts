// The polling "source" behind the islands (D-119 §6: one small data module, so an
// SSE source can replace it later without touching the components).
//
// Same behaviour as createPoller() in equipment_console_live.js: one request at a
// time, the next one INTERVAL_MS after the previous one ends, ETag / 304, a
// timeout, a pause while the tab is not visible (with an immediate poll when it is
// shown again), and no callback at all once stop() was called, so a machine that
// is no longer selected can never paint stale data.

export const INTERVAL_MS = 2000;
export const TIMEOUT_MS = 10000;

export type FailureReason = "redirect" | "http" | "invalid" | "timeout" | "network";
export type PollOutcome = "ok" | "not-modified" | "skipped" | "hidden" | "aborted" | "stopped" | FailureReason;

export interface PollerOptions<T> {
  url: string;
  fetch: typeof fetch;
  setTimeout: (fn: () => void, ms: number) => unknown;
  clearTimeout: (id: unknown) => void;
  isHidden: () => boolean;
  validate: (payload: unknown) => payload is T;
  onPayload: (payload: T) => void;
  onNotModified?: () => void;
  onFailure?: (reason: FailureReason, status: number | null) => void;
  intervalMs?: number;
  timeoutMs?: number;
}

export interface Poller {
  start(): Promise<PollOutcome>;
  stop(): void;
  poll(): Promise<PollOutcome>;
  onVisibilityChange(): void;
  readonly running: boolean;
}

function isRedirect(response: Response): boolean {
  return response.type === "opaqueredirect"
    || response.status === 0
    || (response.status >= 300 && response.status < 400 && response.status !== 304);
}

export function createPoller<T>(options: PollerOptions<T>): Poller {
  const intervalMs = options.intervalMs || INTERVAL_MS;
  const timeoutMs = options.timeoutMs || TIMEOUT_MS;
  let etag: string | null = null;
  let running = false;
  let inFlight = false;
  let pollAgain = false;
  let timer: unknown = null;
  let controller: AbortController | null = null;
  let abortReason: "timeout" | "hidden" | "stopped" | null = null;

  function clearTimer() {
    if (timer !== null) {
      options.clearTimeout(timer);
      timer = null;
    }
  }

  function schedule() {
    clearTimer();
    if (!running || options.isHidden() || inFlight) return;
    timer = options.setTimeout(() => {
      timer = null;
      void poll();
    }, intervalMs);
  }

  function fail(reason: FailureReason, status: number | null): PollOutcome {
    // After a failure the client may no longer hold the representation the ETag
    // names (e.g. a 503 cleared the rendered snapshot), so drop it: the next poll
    // asks unconditionally and gets a full 200 instead of a 304 (QA PR #188 m-1).
    etag = null;
    if (running && options.onFailure) options.onFailure(reason, status);
    return reason;
  }

  async function poll(): Promise<PollOutcome> {
    if (inFlight) return "skipped";
    if (!running || options.isHidden()) return "hidden";
    clearTimer();
    inFlight = true;
    abortReason = null;
    const mine = new AbortController();
    controller = mine;
    const timeoutId = options.setTimeout(() => {
      abortReason = abortReason || "timeout";
      mine.abort();
    }, timeoutMs);
    let outcome: PollOutcome;
    try {
      const headers: Record<string, string> = { Accept: "application/json" };
      if (etag) headers["If-None-Match"] = etag;
      const aborted = new Promise<never>((_, reject) => {
        mine.signal.addEventListener("abort", () => reject(new Error("aborted")));
      });
      const response = await Promise.race([
        options.fetch(options.url, {
          credentials: "same-origin",
          cache: "no-store",
          redirect: "manual",
          headers,
          signal: mine.signal,
        }),
        aborted,
      ]);
      if (isRedirect(response)) {
        outcome = fail("redirect", response.status);
      } else if (response.status === 304) {
        if (running && options.onNotModified) options.onNotModified();
        outcome = "not-modified";
      } else if (response.status === 200) {
        const payload: unknown = await Promise.race([response.json(), aborted]);
        if (!running) {
          outcome = "stopped";
        } else if (!options.validate(payload)) {
          outcome = fail("invalid", 200);
        } else {
          options.onPayload(payload);
          etag = (response.headers && response.headers.get("ETag")) || null;
          outcome = "ok";
        }
      } else {
        outcome = fail("http", response.status);
      }
    } catch {
      if (abortReason === "hidden" || abortReason === "stopped") {
        outcome = "aborted";
      } else if (abortReason === "timeout") {
        outcome = fail("timeout", null);
      } else {
        outcome = fail("network", null);
      }
    } finally {
      options.clearTimeout(timeoutId);
      inFlight = false;
      if (controller === mine) controller = null;
    }
    if (pollAgain) {
      pollAgain = false;
      if (running && !options.isHidden()) {
        void poll();
        return outcome;
      }
    }
    schedule();
    return outcome;
  }

  function abortInFlight(reason: "hidden" | "stopped") {
    if (inFlight && controller) {
      abortReason = reason;
      controller.abort();
    }
  }

  return {
    poll,
    get running() {
      return running;
    },
    start() {
      running = true;
      return poll();
    },
    stop() {
      running = false;
      pollAgain = false;
      clearTimer();
      abortInFlight("stopped");
    },
    onVisibilityChange() {
      if (!running) return;
      if (options.isHidden()) {
        clearTimer();
        abortInFlight("hidden");
        return;
      }
      clearTimer();
      if (inFlight) {
        pollAgain = true;
      } else {
        void poll();
      }
    },
  };
}
