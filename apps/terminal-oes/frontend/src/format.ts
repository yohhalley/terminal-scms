// Display rules shared with the vanilla console (equipment_console_live.js), so the
// islands show the same meaning. Operator wording only ever comes from the backend
// (current_action tag/summary, the No-result fields, action_details); the strings
// here are the existing field labels and the dash for a missing value.
import type { ActionSummary, CurrentAction, LiveEquipment, NoResultView } from "./types";

export const MISSING = "\u2014";
const DEFAULT_ZONE = "UTC";
const NO_RESULT_BADGE = "No result";

// Keep in step with TAG_CATEGORY in equipment_console_live.js and live_equipment.py.
export const TAG_CATEGORY: Record<string, string> = {
  "Assigned": "work",
  "Discharging": "work",
  "Loading": "work",
  "Driving": "work",
  "Moving": "work",
  "Stacking": "work",
  "Hand-off": "work",
  "Working": "work",
  "Waiting": "wait",
  "Idle": "idle",
  "Failed": "alert",
  "Cancelled": "alert",
  "Maintenance": "off",
  "Powered off": "off",
  "Unavailable": "off",
};

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

export function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function tagCategory(tag: string): string {
  return Object.prototype.hasOwnProperty.call(TAG_CATEGORY, tag) ? TAG_CATEGORY[tag] : "idle";
}

export function actionSummary(action: CurrentAction | null | undefined): ActionSummary {
  if (!action || typeof action !== "object") return { tag: "", summary: "", category: "idle" };
  const tag = text(action.tag);
  const summary = text(action.summary) || tag;
  return { tag, summary, category: tagCategory(tag) };
}

export function noResultView(action: CurrentAction | null | undefined): NoResultView | null {
  if (!action || typeof action !== "object" || action.no_result !== true) return null;
  const badge = text(action.no_result_badge) || NO_RESULT_BADGE;
  const summary = text(action.no_result_summary) || badge;
  return { badge, summary, detail: text(action.no_result_detail) };
}

// Same rule as the server-rendered dots and statusDot() in the vanilla console.
export function statusDot(item: LiveEquipment): { className: string; title: string } {
  if (!item.device_connected || !item.data_valid) return { className: "status-dot stale", title: "Device disconnected" };
  if (item.stale) return { className: "status-dot stale", title: "Stale" };
  if (!item.powered_on) return { className: "status-dot off", title: "Powered off" };
  if (item.working) return { className: "status-dot busy", title: "Working" };
  return { className: "status-dot live", title: "Online" };
}

export function energyText(item: LiveEquipment): string {
  if (isNumber(item.energy_level)) return `${Math.round(item.energy_level)}%`;
  if (isNumber(item.fuel_level)) return `${Math.round(item.fuel_level)}%`;
  return MISSING;
}

function fixed(value: unknown, digits: number, suffix = ""): string {
  return isNumber(value) ? `${value.toFixed(digits)}${suffix}` : MISSING;
}

const SOURCE_LABELS: Record<string, string> = {
  simulator: "Simulator",
  manual: "Manual override",
  "import": "Imported state",
};

/* ---------- time (same format as the vanilla console and POL-8) ---------- */

export function safeZone(zone: unknown): string {
  if (typeof zone !== "string" || !zone) return DEFAULT_ZONE;
  try {
    new Intl.DateTimeFormat("en-GB", { timeZone: zone });
    return zone;
  } catch {
    return DEFAULT_ZONE;
  }
}

function parseTime(value: unknown): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const date = new Date(value as string);
  return Number.isNaN(date.getTime()) ? null : date;
}

function zoneParts(date: Date, zone: string) {
  const formatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: zone,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const parts: Record<string, string> = {};
  formatter.formatToParts(date).forEach((part) => { parts[part.type] = part.value; });
  const hour = parts.hour === "24" ? "00" : parts.hour;
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    clock: `${hour}:${parts.minute}:${parts.second}`,
    asUtc: Date.UTC(+parts.year, +parts.month - 1, +parts.day, +hour, +parts.minute, +parts.second),
  };
}

function offsetLabel(date: Date, zone: string): string {
  const parts = zoneParts(date, safeZone(zone));
  const minutes = Math.round((parts.asUtc - Math.floor(date.getTime() / 1000) * 1000) / 60000);
  const sign = minutes < 0 ? "-" : "+";
  const hours = Math.floor(Math.abs(minutes) / 60);
  const rest = Math.abs(minutes) % 60;
  return `UTC${sign}${String(hours).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

export function formatTerminalTime(value: unknown, zone: unknown): string {
  const date = parseTime(value);
  if (!date) return MISSING;
  const name = safeZone(zone);
  const parts = zoneParts(date, name);
  const offset = offsetLabel(date, name);
  return `${parts.date} ${parts.clock} ${name === DEFAULT_ZONE ? offset : `${name} (${offset})`}`;
}

/* ---------- inspector facts (same labels and order as the server-rendered inspector) ---------- */

export function factValues(item: LiveEquipment, zone: string): Array<[string, string]> {
  return [
    ["Latitude", fixed(item.latitude, 7)],
    ["Longitude", fixed(item.longitude, 7)],
    ["Heading", isNumber(item.heading) ? `${item.heading.toFixed(1)}\u00b0` : MISSING],
    ["Speed", fixed(item.speed_mps, 2, " m/s")],
    ["Fuel", fixed(item.fuel_level, 1, "%")],
    ["Energy", fixed(item.energy_level, 1, "%")],
    ["Source", SOURCE_LABELS[item.state_source || ""] || text(item.state_source) || MISSING],
    ["Device link", item.connected ? "Connected" : "Disconnected"],
    ["Session", item.simulation_session_id || MISSING],
    ["Last seen", formatTerminalTime(item.last_seen, zone)],
  ];
}
