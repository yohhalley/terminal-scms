// D-119 spike entry: mounts the two React islands into the OES console when the
// template rendered their mount nodes (only with OES_REACT_CONSOLE_SPIKE_ENABLED
// on), and exposes window.OesReactConsoleSpike for the map's `navigate` option.
import type { ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { DetailPanel } from "./DetailPanel";
import { EnvProvider, type SpikeEnv } from "./env";
import { FleetOverview } from "./FleetOverview";
import { createSelection, parseEquipmentId, type Selection } from "./selection";

export interface SpikeApi {
  selection: Selection;
  /** The map's `navigate` option: select the CHE named in `?equipment=` instead of loading the URL. */
  navigate(url: string): void;
  select(id: number | null): void;
  unmount(): void;
}

interface LiveConfig {
  live_url?: string;
  site_id?: string;
  interval_ms?: number;
}

interface MapApi {
  state: { selectedId: number | null };
  render(): void;
}

declare global {
  interface Window {
    OesReactConsoleSpike?: SpikeApi;
    EquipmentConsoleLayout?: { current?: MapApi | null };
  }
}

function readConfig(doc: Document): LiveConfig {
  const node = doc.getElementById("equipment-live-config");
  try {
    return node && node.textContent ? (JSON.parse(node.textContent) as LiveConfig) : {};
  } catch {
    return {};
  }
}

export function fleetUrlFor(config: LiveConfig): string {
  const base = config.live_url || "/equipment/live.json";
  const site = (config.site_id || "").trim();
  return site ? `${base}?site_id=${encodeURIComponent(site)}` : base;
}

// The template passes {% url 'equipment-live-detail' 0 %}; swap the 0 for the id.
export function detailUrlFor(template: string, id: number): string {
  return template.replace(/\/0\/live\.json$/, `/${id}/live.json`);
}

export function mount(win: Window, doc: Document): SpikeApi | null {
  const fleetNode = doc.getElementById("oes-react-fleet");
  const detailNode = doc.getElementById("oes-react-detail");
  if (!fleetNode && !detailNode) return null;
  const config = readConfig(doc);
  const detailTemplate = (detailNode && detailNode.getAttribute("data-detail-url")) || "/equipment/0/live.json";
  // ?equipment=<id> wins; else the CHE the server picked for the old inspector and the map.
  const serverPick = Number((detailNode && detailNode.getAttribute("data-selected-id")) || "");
  const initial = parseEquipmentId(win.location.search) ?? (Number.isInteger(serverPick) && serverPick > 0 ? serverPick : null);
  const selection = createSelection(win, initial);
  const env: SpikeEnv = {
    win,
    doc,
    selection,
    fleetUrl: fleetUrlFor(config),
    detailUrl: (id) => detailUrlFor(detailTemplate, id),
    intervalMs: config.interval_ms,
  };
  // The drawn map highlights the same CHE; its default click handler never runs
  // here because the template hands it navigate() below.
  const unsubscribe = selection.subscribe((id) => {
    const map = win.EquipmentConsoleLayout && win.EquipmentConsoleLayout.current;
    if (map && map.state.selectedId !== id) {
      map.state.selectedId = id;
      map.render();
    }
  });
  const roots: Root[] = [];
  const island = (node: HTMLElement | null, element: ReactElement) => {
    if (!node) return;
    const root = createRoot(node);
    root.render(<EnvProvider value={env}>{element}</EnvProvider>);
    roots.push(root);
  };
  island(fleetNode, <FleetOverview />);
  island(detailNode, <DetailPanel />);
  return {
    selection,
    navigate(url) {
      selection.select(parseEquipmentId(new URL(url, win.location.href).search));
    },
    select: (id) => selection.select(id),
    unmount() {
      unsubscribe();
      roots.forEach((root) => root.unmount());
    },
  };
}

if (typeof window !== "undefined" && typeof document !== "undefined") {
  const api = mount(window, document);
  if (api) window.OesReactConsoleSpike = api;
}
