import { useState } from "react";
import {
  formatBackendEnum,
  formatPercent,
  formatRate,
  formatSeconds,
  formatWaitCauseChe,
  formatWaitCauseKind,
} from "./format";
import type { RtgByCraneItem, RtgMove, RtgOeeSummary, WaitByCauseItem } from "./types";

/**
 * RTG OEE panel (KG and KPI iteration 2, slice S1; contract
 * BE-rtg-oee-contract-2026-12-27). Renders `rtg_oee` / `rtg_moves` from
 * GET /analytics/api/kpis.json. Every value is read from the payload; the client
 * never computes cycle boundaries, P, waits or positioning.
 */

const RTG_REASON_LABELS: Record<string, string> = {
  no_data: "No RTG moves yet",
  missing_cycle_times: "No completed RTG moves with cycle times yet",
  fast_profile_not_representative: "Fast profile (not representative)",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function list<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value.filter((item) => isRecord(item)) as T[]) : [];
}

function count(value: unknown): number {
  const n = num(value);
  return n === null ? 0 : n;
}

function hasCausingMachine(che: string | null | undefined): boolean {
  return typeof che === "string" && che.trim().length > 0 && che.trim().toLowerCase() !== "unknown";
}

/** D-140 3A wording, used only when the backend sets the warning without its text. */
function fallbackText(n: number, idealS: number | null): string {
  return `Computed ideal not available for ${n} move(s): move geometry is missing, so a ${idealS ?? 60} s fallback ideal is used.`;
}

function RtgWaitCauses({ items }: { items: WaitByCauseItem[] }) {
  if (items.length === 0) return null;
  return (
    <ul
      data-testid="rtg-wait-causes"
      style={{ margin: "2px 0 0", padding: 0, listStyle: "none", fontSize: 11 }}
      className="muted"
    >
      {items.map((item, idx) => (
        <li key={`${item.wait_cause_che ?? "null"}:${item.wait_cause_kind}:${idx}`}>
          {`${formatWaitCauseChe(item.wait_cause_che)} · ${formatWaitCauseKind(item.wait_cause_kind)} · ${formatSeconds(num(item.wait_s))} (${count(item.moves)} move(s))`}
        </li>
      ))}
    </ul>
  );
}

function RtgMoveRow({
  move,
  onInspectContainerInKg,
}: {
  move: RtgMove;
  onInspectContainerInKg: (containerVisitId: number) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const excluded = move.excluded === true;
  const isFallback = !excluded && (move.ideal_source === "fallback" || move.fallback_warning === true);
  const segments = list<{ name?: string; label?: string; seconds?: number; duration_s?: number }>(move.segments);
  const assumptionFlags = Array.isArray(move.assumption_flags)
    ? move.assumption_flags.filter((flag): flag is string => typeof flag === "string")
    : [];
  const waitS = num(move.wait_s);
  const positioningS = num(move.positioning_s);
  const slotCode = str(move.destination_position_code);
  const slot = isRecord(move.slot) ? move.slot : null;
  const containerVisitId = num(move.container_visit_id);

  return (
    <>
      <tr className={excluded ? "is-excluded" : undefined} data-testid="rtg-move-row">
        <td>
          <code>{`#${move.order_id ?? "—"} / L${move.leg_id ?? "—"}`}</code>
        </td>
        <td>
          {containerVisitId !== null ? (
            <button
              type="button"
              className="an-link-btn"
              onClick={() => onInspectContainerInKg(containerVisitId)}
              title="Inspect container custody & delays in Knowledge Graph"
            >
              {`Container #${containerVisitId}`}
            </button>
          ) : (
            "—"
          )}
        </td>
        <td>{str(move.crane) ?? "—"}</td>
        <td>
          {slotCode ? <code data-testid="rtg-move-slot">{slotCode}</code> : <span className="muted">—</span>}
          {slot && (
            <div className="muted" style={{ fontSize: 11 }}>
              {`Bay ${slot.bay_label ?? "—"} · row ${slot.row ?? "—"} · tier ${slot.tier ?? "—"}`}
            </div>
          )}
        </td>
        <td>{str(move.move_type) ?? "—"}</td>
        <td>
          <div>{formatSeconds(num(move.t_ideal_s))}</div>
          {isFallback ? (
            <div style={{ marginTop: 3 }}>
              <span
                className="an-badge amber"
                title={str(move.fallback_warning_text) ?? "60 s fallback ideal used"}
              >
                60 s fallback
              </span>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                Computed ideal not available
              </div>
            </div>
          ) : str(move.ideal_source) ? (
            <span className="an-badge green" style={{ marginTop: 3 }}>
              {move.ideal_source}
            </span>
          ) : null}
        </td>
        <td>
          <div>{formatSeconds(num(move.t_actual_s))}</div>
          {num(move.crane_controlled_s) !== null && (
            <div className="muted" style={{ fontSize: 11 }}>
              {`Crane-ctrl: ${formatSeconds(move.crane_controlled_s)}`}
            </div>
          )}
        </td>
        <td>
          <strong data-testid="rtg-move-p">{formatPercent(num(move.p))}</strong>
          {move.above_standard === true && (
            <div style={{ marginTop: 3 }}>
              <span className="an-badge blue" title={str(move.above_standard_flag) ?? "Above standard"}>
                Above std
              </span>
            </div>
          )}
          <div className="muted" style={{ fontSize: 11, marginTop: 3 }} data-testid="rtg-move-wait">
            <div>{"RTG waiting for truck: "}<strong>{waitS !== null ? formatSeconds(waitS) : "—"}</strong></div>
            {waitS !== null && waitS > 0 && (
              <div data-testid="rtg-move-wait-cause">
                {`Caused by: ${formatWaitCauseChe(move.wait_cause_che)}${
                  move.wait_cause_kind ? ` · ${formatWaitCauseKind(move.wait_cause_kind)}` : ""
                }`}
              </div>
            )}
          </div>
          <div className="muted" style={{ fontSize: 11 }} data-testid="rtg-move-positioning">
            {"Positioning (gantry to bay): "}
            <strong>{positioningS !== null ? formatSeconds(positioningS) : "—"}</strong>
          </div>
        </td>
        <td>
          {excluded ? (
            <span className="an-badge muted">
              {`Excluded${str(move.excluded_reason) ? `: ${move.excluded_reason}` : ""}`}
            </span>
          ) : (
            <span className="an-badge green">Scored</span>
          )}
          {assumptionFlags.length > 0 && (
            <div className="muted" style={{ fontSize: 11, marginTop: 3 }}>
              {`Assumed: ${assumptionFlags.join(", ")}`}
            </div>
          )}
          {segments.length > 0 && (
            <div style={{ marginTop: 4 }}>
              <button
                type="button"
                className="an-link-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded((prev) => !prev)}
              >
                {expanded ? "Hide segments" : `Segments (${segments.length})`}
              </button>
            </div>
          )}
        </td>
      </tr>
      {expanded && segments.length > 0 && (
        <tr>
          <td colSpan={9}>
            <div className="an-segments">
              <strong>Ideal cycle segments:</strong>{" "}
              <ul style={{ margin: "4px 0 0 18px", padding: 0 }}>
                {segments.map((seg, i) => {
                  const secs = num(seg.seconds) ?? num(seg.duration_s);
                  return (
                    <li key={i}>
                      <code>{String(seg.name ?? seg.label ?? `segment_${i + 1}`)}</code>:{" "}
                      {secs !== null ? formatSeconds(secs) : "—"}
                    </li>
                  );
                })}
              </ul>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

export function RtgOeePanel({
  rtgOee,
  rtgMoves,
  onInspectContainerInKg,
}: {
  rtgOee: unknown;
  rtgMoves: unknown;
  onInspectContainerInKg: (containerVisitId: number) => void;
}) {
  const hasOee = isRecord(rtgOee);
  const hasMoves = Array.isArray(rtgMoves);

  if (!hasOee && !hasMoves) {
    return (
      <section className="an-card" aria-label="RTG OEE Performance" data-testid="rtg-oee-unavailable">
        <div className="an-card-head">
          <h2>RTG OEE Performance (P)</h2>
          <span className="an-badge muted">Not in this payload</span>
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          This KPI payload does not include RTG OEE yet. QC and TT figures above are unaffected.
        </div>
      </section>
    );
  }

  const rtg: RtgOeeSummary = hasOee ? (rtgOee as RtgOeeSummary) : {};
  const moves = list<RtgMove>(rtgMoves);
  const byCrane = list<RtgByCraneItem>(rtg.by_crane);
  const waitByCause = list<WaitByCauseItem>(rtg.wait_by_cause);
  const performance = num(rtg.performance) ?? num(rtg.value);
  const reason = str(rtg.reason);
  const waitS = num(rtg.wait_s);
  const fallbackCount = count(rtg.fallback_count);
  const showFallbackWarning = rtg.fallback_warning === true || fallbackCount > 0;
  const aboveCount = count(rtg.above_standard_count);
  const aboveWarning = str(rtg.above_standard_warning);
  const causingNames = Array.from(
    new Set(waitByCause.filter((item) => hasCausingMachine(item.wait_cause_che)).map((item) => item.wait_cause_che!.trim())),
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }} data-testid="rtg-oee-panel">
      {showFallbackWarning && (
        <div className="an-banner warn" role="alert" data-testid="rtg-fallback-warning-banner">
          <div>
            <strong>RTG: 60 s ideal fallback active (D-140 3A)</strong>
            <div>{str(rtg.fallback_warning_text) ?? fallbackText(fallbackCount, num(rtg.fallback_ideal_s))}</div>
          </div>
        </div>
      )}

      {aboveCount > 0 && aboveWarning && (
        <div className="an-banner info" role="status" data-testid="rtg-above-standard-banner">
          <div>
            <strong>{`RTG above-standard moves (${aboveCount})`}</strong>
            <div>{aboveWarning}</div>
          </div>
        </div>
      )}

      <div className="an-grid-2">
        <section className="an-card" aria-label="RTG OEE Performance">
          <div className="an-card-head">
            <h2>RTG OEE Performance (P)</h2>
            <span className="an-badge muted">RTG roll-up</span>
          </div>
          {!hasOee && (
            <div className="muted" style={{ fontSize: 12 }} data-testid="rtg-oee-rollup-missing">
              RTG roll-up not included in this payload.
            </div>
          )}
          <div className="an-kpi-row">
            <div>
              <div className="an-kpi-big" data-testid="rtg-oee-p">
                {formatPercent(performance)}
              </div>
              <div className="an-kpi-sub">
                {performance === null && reason
                  ? (RTG_REASON_LABELS[reason] ?? formatBackendEnum(reason))
                  : str(rtg.ideal_label) ?? "Ideal (per move)"}
              </div>
            </div>
            <div style={{ borderLeft: "1px solid var(--line)", paddingLeft: 14 }}>
              <div className="an-kpi-big" style={{ fontSize: 22 }} data-testid="rtg-wait-beside-p">
                {waitS !== null ? formatSeconds(waitS) : "—"}
              </div>
              <div className="an-kpi-sub" data-testid="rtg-wait-label">
                {waitS !== null
                  ? "RTG waiting for a truck (in T_actual)"
                  : str(rtg.wait_reason) === "wait_phases_not_recorded"
                    ? "RTG waiting for a truck: wait phases not recorded"
                    : "RTG waiting for a truck"}
              </div>
              {waitS !== null && waitS > 0 && (
                <div className="an-kpi-sub" data-testid="rtg-wait-causing">
                  {`Caused by: ${causingNames.length > 0 ? causingNames.join(", ") : "Unattributed"}`}
                </div>
              )}
              <RtgWaitCauses items={waitByCause} />
            </div>
          </div>
          <dl className="an-meta-list">
            <dt>RTG moves</dt>
            <dd>{`${num(rtg.moves) ?? "—"} (${num(rtg.excluded_count) ?? "—"} excl.)`}</dd>
            <dt>Mean cycle / rate</dt>
            <dd>{`${formatSeconds(num(rtg.cycle_s))} · ${formatRate(num(rtg.implied_moves_per_h), "mv/h")}`}</dd>
            <dt>Sum ideal / actual</dt>
            <dd>{`${formatSeconds(num(rtg.sum_ideal_s))} / ${formatSeconds(num(rtg.sum_actual_s))}`}</dd>
            <dt>Mean ideal cycle</dt>
            <dd>{formatSeconds(num(rtg.effective_mean_ideal_cycle_s))}</dd>
            <dt>Availability / Quality</dt>
            <dd className="muted" data-testid="rtg-aq">
              {`${formatBackendEnum(str(rtg.availability) ?? "not_yet_measured")} / ${formatBackendEnum(
                str(rtg.quality) ?? "not_yet_measured",
              )}`}
            </dd>
            <dt>Speed basis (2A)</dt>
            <dd>{formatBackendEnum(str(rtg.speed_basis), "Telemetry reference speeds")}</dd>
          </dl>
          {str(rtg.definition) && (
            <div className="an-definition">
              <strong>K8:</strong> {rtg.definition}
            </div>
          )}
        </section>

        <section className="an-card" aria-label="RTG breakdown by crane">
          <div className="an-card-head">
            <h3>{`By RTG (${byCrane.length})`}</h3>
            <span className="an-badge muted">Per-RTG breakdown</span>
          </div>
          {byCrane.length === 0 ? (
            <div className="an-empty">No per-RTG breakdown for this visit.</div>
          ) : (
            <div className="an-table-wrap">
              <table className="an-table" data-testid="rtg-by-crane-table">
                <thead>
                  <tr>
                    <th>RTG</th>
                    <th>P</th>
                    <th>Sum ideal</th>
                    <th>Sum actual</th>
                    <th>Moves</th>
                    <th>Fallback</th>
                    <th>Waiting for truck</th>
                  </tr>
                </thead>
                <tbody>
                  {byCrane.map((item, idx) => (
                    <tr key={`${item.crane ?? "x"}:${idx}`} data-testid="rtg-by-crane-row">
                      <td>
                        <strong>{str(item.crane) ?? "—"}</strong>
                      </td>
                      <td>{formatPercent(num(item.performance))}</td>
                      <td>{formatSeconds(num(item.sum_ideal_s))}</td>
                      <td>{formatSeconds(num(item.sum_actual_s))}</td>
                      <td>{num(item.moves) ?? "—"}</td>
                      <td>
                        {count(item.fallback_count) > 0 ? (
                          <span className="an-badge amber">{`${count(item.fallback_count)} × 60 s fallback`}</span>
                        ) : (
                          (num(item.fallback_count) ?? "—")
                        )}
                      </td>
                      <td>{formatSeconds(num(item.wait_s))}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      <section className="an-card" aria-label="RTG moves breakdown">
        <div className="an-card-head">
          <h3>{`RTG Moves (${moves.length})`}</h3>
          <span className="muted" style={{ fontSize: 12 }}>
            Wait for a truck and gantry-to-bay positioning are shown beside P for context; neither is subtracted from
            T_actual on this page.
          </span>
        </div>
        {moves.length === 0 ? (
          <div className="an-empty">
            {hasMoves ? "No RTG moves recorded for this visit." : "RTG move list not included in this payload."}
          </div>
        ) : (
          <div className="an-table-wrap">
            <table className="an-table" data-testid="rtg-moves-table">
              <thead>
                <tr>
                  <th>Order / Leg</th>
                  <th>Container</th>
                  <th>RTG</th>
                  <th>Slot</th>
                  <th>Type</th>
                  <th>T_ideal</th>
                  <th>T_actual</th>
                  <th>P · wait · positioning</th>
                  <th>Status / Segments</th>
                </tr>
              </thead>
              <tbody>
                {moves.map((move, idx) => (
                  <RtgMoveRow
                    key={`${move.order_id ?? "x"}:${move.leg_id ?? idx}`}
                    move={move}
                    onInspectContainerInKg={onInspectContainerInKg}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
