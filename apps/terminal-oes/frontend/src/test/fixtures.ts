// Fixtures in the shapes of live.json and /equipment/<id>/live.json (D-119 §5.4),
// with the backend's own wording (POL-2 tags and summaries, OT-1 (b) No-result fields).
import type { DetailPayload, LiveEquipment } from "../types";

export function che(id: number, overrides: Partial<LiveEquipment> = {}): LiveEquipment {
  return {
    id,
    tos_che_id: `${id}0`,
    name: `TT${String(id).padStart(2, "0")}`,
    type: "TT",
    site_id: 1,
    site_code: "DEMO",
    enterprise_code: "TSCMS",
    powered_on: true,
    working: false,
    device_connected: true,
    data_valid: true,
    connected: true,
    stale: false,
    state_source: "simulator",
    last_seen: "2026-12-10T09:00:00Z",
    latitude: 17.94,
    longitude: -102.15,
    heading: 90,
    speed_mps: 0,
    fuel_level: null,
    energy_level: 80,
    simulation_session_id: null,
    current_action: { tag: "Idle", summary: "Idle, waiting for work" },
    ...overrides,
  };
}

export function detailFor(item: LiveEquipment, overrides: Partial<DetailPayload> = {}): DetailPayload {
  const tag = item.current_action?.tag || "";
  return {
    generated_at: "2026-12-10T09:00:00Z",
    equipment: item,
    action_summary: { tag, summary: item.current_action?.summary || tag, category: tag === "Driving" ? "work" : "idle" },
    no_result: null,
    action_details: [],
    site_zone: "Europe/Madrid",
    ...overrides,
  };
}

export interface FakeResponse {
  status: number;
  type: string;
  headers: Headers;
  json: () => Promise<unknown>;
}

export function ok(payload: unknown, etag = `"${JSON.stringify(payload).length}"`): FakeResponse {
  return { status: 200, type: "basic", headers: new Headers({ ETag: etag }), json: async () => payload };
}

export function status(code: number): FakeResponse {
  return { status: code, type: "basic", headers: new Headers(), json: async () => ({}) };
}
