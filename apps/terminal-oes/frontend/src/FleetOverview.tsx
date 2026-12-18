// D-119 §5.1: one row per CHE from GET /equipment/live.json, every 2 s.
// The words on a row are the backend's (name, type, site, current_action tag and
// summary, the No-result badge); the dot and the energy/fuel figure follow the
// vanilla console's rules (format.ts).
import { useEffect, type MouseEvent } from "react";
import { useEnv, useLivePoll, useSelectedId } from "./env";
import { actionSummary, energyText, noResultView, statusDot } from "./format";
import type { FleetPayload, LiveEquipment } from "./types";

export function isFleetPayload(payload: unknown): payload is FleetPayload {
  return !!payload && typeof payload === "object" && Array.isArray((payload as FleetPayload).equipment);
}

function FleetRow({ item, selected, onSelect }: { item: LiveEquipment; selected: boolean; onSelect: (id: number) => void }) {
  const dot = statusDot(item);
  const action = actionSummary(item.current_action);
  const noResult = noResultView(item.current_action);
  const select = (event: MouseEvent) => {
    // Plain clicks select in place; modified clicks keep the link behaviour (new tab).
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onSelect(item.id);
  };
  return (
    <tr className={selected ? "selected" : ""} data-che-id={item.id} onClick={select}>
      <td><span className={dot.className} data-role="react-status-dot" title={dot.title} /></td>
      <td>
        <a href={`?equipment=${item.id}`} onClick={select}>
          <span className="equipment-name">{item.name}</span>
          <span className="equipment-meta">{`${item.type || "CHE"} \u00b7 ${item.enterprise_code}/${item.site_code}`}</span>
        </a>
        {action.tag ? (
          <span className={`action-tag action-${action.category}`} data-role="react-action-tag" title={action.summary}>{action.tag}</span>
        ) : null}
        {noResult ? (
          <span className="action-tag action-alert" data-role="react-no-result-tag" title={noResult.detail || noResult.summary}>{noResult.badge}</span>
        ) : null}
      </td>
      <td className="equipment-energy">{energyText(item)}</td>
    </tr>
  );
}

interface VanillaLive {
  mapItems?: (equipment: LiveEquipment[]) => unknown[];
  formatStamp?: (value: Date, zone: string) => string;
}

// D-125: with React on, the old fleet poll is stopped by the template, so this
// poll feeds the drawn map with the same `oes:equipment-live` event the old
// poller sent (items shaped by the vanilla mapItems, plus generated_at), and
// keeps the toolbar "Updated" stamp and "Connection lost" alert current.
export function publishFleetToPage(win: Window, doc: Document, payload: FleetPayload): void {
  const live = (win as unknown as { EquipmentConsoleLive?: VanillaLive }).EquipmentConsoleLive;
  const items = live && typeof live.mapItems === "function" ? live.mapItems(payload.equipment) : payload.equipment;
  doc.dispatchEvent(new CustomEvent("oes:equipment-live", {
    detail: { items, generated_at: payload.generated_at },
  }));
}

function toolbar(doc: Document) {
  return {
    stamp: doc.querySelector<HTMLElement>('[data-role="live-stamp"]'),
    lost: doc.querySelector<HTMLElement>('.console-toolbar [data-role="connection-lost"]'),
  };
}

export function FleetOverview() {
  const { fleetUrl, selection, win, doc } = useEnv();
  const selectedId = useSelectedId();
  const { data, lost: lostState } = useLivePoll(fleetUrl, isFleetPayload, { heartbeatOnNotModified: true });
  const lost = lostState !== null;
  const equipment = data ? data.equipment : [];
  useEffect(() => {
    if (!data) return;
    publishFleetToPage(win, doc, data);
    const { stamp, lost } = toolbar(doc);
    const config = doc.getElementById("equipment-live-config");
    let zone = "UTC";
    try {
      zone = (config && config.textContent && (JSON.parse(config.textContent) as { stamp_zone?: string }).stamp_zone) || "UTC";
    } catch {
      zone = "UTC";
    }
    const live = (win as unknown as { EquipmentConsoleLive?: VanillaLive }).EquipmentConsoleLive;
    if (stamp && live && typeof live.formatStamp === "function") stamp.textContent = live.formatStamp(new Date(), zone);
    if (lost && !lostState) lost.hidden = true;
  }, [data, win, doc, lostState]);
  useEffect(() => {
    if (!lostState) return;
    const { lost } = toolbar(doc);
    if (!lost) return;
    lost.hidden = false;
    lost.setAttribute("data-reason", lostState);
    lost.textContent = "Connection lost";
  }, [lostState, doc]);
  return (
    <div data-role="react-fleet">
      <div className="section-heading">
        <h2>CHE fleet</h2>
        {lost ? <span className="connection-lost" role="alert">Connection lost</span> : null}
        <span className="count" data-role="react-equipment-count">{data ? equipment.length : ""}</span>
      </div>
      <table className="equipment-table">
        <tbody>
          {equipment.map((item) => (
            <FleetRow key={item.id} item={item} selected={item.id === selectedId} onSelect={(id) => selection.select(id)} />
          ))}
        </tbody>
      </table>
      {data && equipment.length === 0 ? <div className="empty-state">No equipment state received.</div> : null}
    </div>
  );
}
