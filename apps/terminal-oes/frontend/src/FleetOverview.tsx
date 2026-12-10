// D-119 §5.1: one row per CHE from GET /equipment/live.json, every 2 s.
// The words on a row are the backend's (name, type, site, current_action tag and
// summary, the No-result badge); the dot and the energy/fuel figure follow the
// vanilla console's rules (format.ts).
import type { MouseEvent } from "react";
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

export function FleetOverview() {
  const { fleetUrl, selection } = useEnv();
  const selectedId = useSelectedId();
  const { data, lost } = useLivePoll(fleetUrl, isFleetPayload);
  const equipment = data ? data.equipment : [];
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
