import { createContext, useContext, useEffect, useState, useSyncExternalStore } from "react";
import { createPoller, type FailureReason } from "./poller";
import type { Selection } from "./selection";

export interface SpikeEnv {
  win: Window;
  doc: Document;
  selection: Selection;
  fleetUrl: string;
  detailUrl: (id: number) => string;
  intervalMs?: number;
}

const EnvContext = createContext<SpikeEnv | null>(null);
export const EnvProvider = EnvContext.Provider;

export function useEnv(): SpikeEnv {
  const env = useContext(EnvContext);
  if (!env) throw new Error("SpikeEnv missing");
  return env;
}

export function useSelectedId(): number | null {
  const { selection } = useEnv();
  return useSyncExternalStore(selection.subscribe, selection.get, selection.get);
}

export interface LiveState<T> {
  data: T | null;
  lost: FailureReason | null;
}

interface Held<T> extends LiveState<T> {
  url: string | null;
}

// Polls `url` every interval while it is not null and the tab is visible. A new
// url stops the old poll (its in-flight request is aborted and can no longer
// report) and starts a fresh one with no data, so nothing of the previous
// machine is ever shown under the new one.
export function useLivePoll<T>(
  url: string | null,
  validate: (payload: unknown) => payload is T,
  options: { heartbeatOnNotModified?: boolean } = {},
): LiveState<T> {
  const { win, doc, intervalMs } = useEnv();
  const heartbeat = options.heartbeatOnNotModified === true;
  const [held, setHeld] = useState<Held<T>>({ url: null, data: null, lost: null });

  useEffect(() => {
    setHeld({ url, data: null, lost: null });
    if (url === null) return undefined;
    const poller = createPoller<T>({
      url,
      fetch: win.fetch.bind(win),
      setTimeout: (fn, ms) => win.setTimeout(fn, ms),
      clearTimeout: (id) => win.clearTimeout(id as number),
      isHidden: () => doc.visibilityState !== "visible",
      validate,
      intervalMs,
      onPayload: (data) => setHeld({ url, data, lost: null }),
      onNotModified: () => {
        setHeld((prev) => (prev.url === url && prev.lost ? { ...prev, lost: null } : prev));
        // D-124 / PR #158: a 304 means the poll succeeded and nothing changed. The
        // fleet poll tells the map, so an idle stretch does not look like missing
        // polls (same event and target as equipment_console_live.js on
        // d124-smooth-markers). The map does not redraw for it.
        if (heartbeat) doc.dispatchEvent(new CustomEvent("oes:equipment-live-unchanged"));
      },
      onFailure: (reason) => setHeld((prev) => (prev.url === url ? { ...prev, lost: reason } : prev)),
    });
    const onVisibility = () => poller.onVisibilityChange();
    doc.addEventListener("visibilitychange", onVisibility);
    void poller.start();
    return () => {
      doc.removeEventListener("visibilitychange", onVisibility);
      poller.stop();
    };
  }, [url, win, doc, intervalMs, validate, heartbeat]);

  return held.url === url ? { data: held.data, lost: held.lost } : { data: null, lost: null };
}
