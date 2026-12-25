// D-119 §5.2: the selected CHE from GET /equipment/<id>/live.json, every 2 s while
// a CHE is selected and the tab is visible. Same blocks and words as the
// server-rendered inspector: action_summary, no_result and action_details come
// ready-made from the backend (the helpers the inspector uses).
import { useEnv, useLivePoll, useSelectedId } from "./env";
import { factValues } from "./format";
import { SpreaderSideProfile } from "./spreader/SpreaderSideProfile";
import { isSpreaderType } from "./spreader/types";
import type { DetailPayload } from "./types";

export function isDetailPayload(payload: unknown): payload is DetailPayload {
  if (!payload || typeof payload !== "object") return false;
  const body = payload as DetailPayload;
  return !!body.equipment && typeof body.equipment === "object" && typeof body.equipment.id === "number"
    && !!body.action_summary && Array.isArray(body.action_details);
}

function Body({ detail, detailUrl }: { detail: DetailPayload; detailUrl: string }) {
  const item = detail.equipment;
  const summary = detail.action_summary;
  const noResult = detail.no_result;
  const staleFlag = !item.connected || item.stale;
  return (
    <div className="inspector-body" data-role="react-inspector" data-che-id={item.id}>
      <div>
        <div className="identity">
          <h2>{item.name}</h2>
          <div className="identity-line">
            <strong>{item.type || "CHE"}</strong><span>·</span><span>{`${item.enterprise_code}/${item.site_code}`}</span>
            {staleFlag ? <span className="stale-flag">Stale</span> : null}
          </div>
        </div>
        <section className="current-action" aria-label="Current action">
          <h3>Current action</h3>
          {summary.tag ? (
            <span className={`action-tag action-${summary.category}`} data-role="react-action-tag-detail" title={summary.summary}>{summary.tag}</span>
          ) : null}
          <p className="action-summary" data-role="react-action-summary">{summary.summary || "No current action reported."}</p>
          {noResult ? (
            <div className="no-result" data-role="react-no-result">
              <span className="action-tag action-alert" title={noResult.detail || noResult.summary}>{noResult.badge}</span>
              <p className="no-result-summary">{noResult.summary}</p>
              <p className="no-result-detail">{noResult.detail}</p>
            </div>
          ) : null}
          {detail.action_details.length ? (
            <dl className="action-details" data-role="react-action-details">
              {detail.action_details.map((entry) => (
                <div key={entry.label}><dt>{entry.label}</dt><dd>{entry.value}</dd></div>
              ))}
            </dl>
          ) : null}
        </section>
        <div className="facts">
          {factValues(item, detail.site_zone).map(([label, value]) => (
            <div className="fact" key={label}><span>{label}</span><strong>{value}</strong></div>
          ))}
        </div>
        {isSpreaderType(item.type) ? (
          <SpreaderSideProfile key={item.id} equipmentId={item.id} detailUrl={detailUrl} />
        ) : null}
      </div>
    </div>
  );
}

export function DetailPanel() {
  const { detailUrl } = useEnv();
  const selectedId = useSelectedId();
  const { data, lost } = useLivePoll(selectedId === null ? null : detailUrl(selectedId), isDetailPayload);
  // Belt and braces for F4: only a payload of the selected machine is shown.
  const detail = data && data.equipment.id === selectedId ? data : null;
  return (
    <div data-role="react-detail" data-selected-id={selectedId ?? ""}>
      <div className="section-heading">
        <h2>Equipment state</h2>
        {lost ? <span className="connection-lost" role="alert">Connection lost</span> : null}
        {detail && detail.equipment.tos_che_id ? <span className="count">#{detail.equipment.tos_che_id}</span> : null}
      </div>
      {selectedId === null ? <div className="empty-state">No equipment selected.</div> : null}
      {detail ? <Body detail={detail} detailUrl={detailUrl(detail.equipment.id)} /> : null}
    </div>
  );
}
