// Header chips, wait chip (D-140 1B), RTG gantry chip and the fast-profile caveat (spec §6).
import type { SpreaderChips, SpreaderKind, SpreaderLatest } from "./types";
import type { RtgTruck } from "./rtgContext";

const named = (label: string, name: string | null | undefined): string => {
  const n = typeof name === "string" ? name.trim() : "";
  return n ? label + " (" + n + ")" : label;
};

export interface Chip { key: string; text: string; title?: string; tone?: string }

export function phaseLabel(phase: string | null | undefined): string {
  if (!phase) return "—";
  const words = phase.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const WAITING_FOR = new Set(["TT", "handoff", "dispatch"]);

/** D-140 1B wait chip text, or null when no wait chip is shown. */
export function waitChipText(chips: SpreaderChips, latest: SpreaderLatest | null, pausedUnmoved: boolean): string | null {
  const cause = typeof chips.wait_cause_che === "string" ? chips.wait_cause_che.trim() : "";
  if (cause) return `Waiting for ${cause}`;
  const waiting = typeof chips.waiting_for === "string" && WAITING_FOR.has(chips.waiting_for) ? chips.waiting_for : null;
  if (waiting) return `Waiting for ${waiting}`;
  if (latest && latest.working === true && pausedUnmoved) return "Unattributed";
  return null;
}

export function headerChips(kind: SpreaderKind, chips: SpreaderChips, latest: SpreaderLatest | null, pausedUnmoved: boolean, truck?: RtgTruck | null): Chip[] {
  const locked = latest ? latest.twistlock_locked : null;
  const size = chips.spreader_size_ft;
  const f = chips.freshness || { stale: false, connected: true };
  const fresh = f.connected === false ? "Disconnected" : f.stale === true ? "Stale" : "Live";
  const out: Chip[] = [
    { key: "twistlock", text: locked === true ? "Locked" : locked === false ? "Open" : "—", tone: locked ? "locked" : "open" },
    { key: "size", text: typeof size === "number" ? `${size} ft` : "—" },
  ];
  if (chips.container_number) out.push({ key: "container", text: chips.container_number });
  out.push({ key: "freshness", text: fresh, tone: fresh === "Live" ? undefined : "stale", title: chips.freshness?.last_seen ? `Last seen ${chips.freshness.last_seen}` : undefined });
  if (chips.energy_source) out.push({ key: "energy", text: chips.energy_source });
  const wait = kind === "RTG" && chips.waiting_for === "TT"
    ? named("RTG waiting for truck", typeof chips.wait_cause_che === "string" ? chips.wait_cause_che : null)
    : waitChipText(chips, latest, pausedUnmoved);
  if (wait) out.push({ key: "wait", text: wait, tone: "wait" });
  if (kind === "RTG" && truck?.wait_state === "waiting_for_crane") {
    out.push({ key: "truck-wait", text: named("Truck waiting for RTG", truck.che), tone: "wait" });
  }
  if (kind === "RTG") {
    const dash = (v: unknown) => (v === null || v === undefined || v === "" ? "—" : String(v));
    out.push({ key: "gantry", text: `Block ${dash(chips.block)} · Bay ${dash(chips.bay)}${chips.gantrying === true ? " · gantrying" : ""}` });
  }
  return out;
}

export function caveatFor(representative: boolean | null | undefined): { badge: string; note: string | null } | null {
  if (representative === false) return { badge: "Fast mode — not representative", note: "Fast profile is active — timing figures are not representative." };
  if (representative === null || representative === undefined) return { badge: "Timing profile unknown", note: null };
  return null;
}
