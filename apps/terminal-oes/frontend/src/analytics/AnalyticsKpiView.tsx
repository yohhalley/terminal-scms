import { useState } from "react";
import {
  formatBackendEnum,
  formatFuelRateLabel,
  formatPercent,
  formatRate,
  formatSeconds,
  formatSimTimeMs,
  formatWaitCauseChe,
  formatWaitCauseKind,
} from "./format";
import { RtgOeePanel } from "./RtgOeePanel";
import type { KpisResponse, QcMove, TtBucket, WaitByCauseItem } from "./types";

interface AnalyticsKpiViewProps {
  kpis: KpisResponse | null;
  loading: boolean;
  error: { reason: string; message: string } | null;
  onInspectContainerInKg: (containerVisitId: number) => void;
}

const BUCKET_COLORS: Record<string, string> = {
  B0: "#9ca5a2",
  B1: "#cfd6d3",
  B2: "#dfe4e2",
  B3: "#d49a3a",
  B4: "#2d678c",
  B5: "#5a9bd4",
  B6: "#147d64",
  B7: "#43aa8b",
};

function WaitByCauseChart({ items }: { items: WaitByCauseItem[] }) {
  if (items.length === 0) return null;
  const maxWait = Math.max(...items.map((item) => item.wait_s), 1);
  const rowHeight = 28;
  const svgHeight = items.length * rowHeight + 8;

  return (
    <div className="an-svg-wrap">
      <svg
        role="img"
        aria-label="Wait time by causing machine and cause kind"
        viewBox={`0 0 560 ${svgHeight}`}
        width="100%"
        height={svgHeight}
        style={{ maxWidth: 620, display: "block" }}
      >
        {items.map((item, idx) => {
          const y = idx * rowHeight + 4;
          const barWidth = Math.max(4, Math.round((item.wait_s / maxWait) * 280));
          const label = `${formatWaitCauseChe(item.wait_cause_che)} · ${formatWaitCauseKind(item.wait_cause_kind)}`;
          return (
            <g key={`${item.wait_cause_che ?? "null"}:${item.wait_cause_kind}:${idx}`} transform={`translate(0, ${y})`}>
              <text x={0} y={16} fontSize={11} fill="#394441">
                {label.length > 30 ? `${label.slice(0, 29)}…` : label}
              </text>
              <rect x={195} y={4} width={barWidth} height={16} rx={3} fill="#b76a13" opacity={0.85} />
              <text x={195 + barWidth + 8} y={16} fontSize={11} fill="#18201f" fontWeight={600}>
                {`${formatSeconds(item.wait_s)} (${item.moves})`}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function TtBucketsChart({ buckets }: { buckets: TtBucket[] }) {
  const measured = buckets.filter((b) => b.measured && typeof b.seconds === "number" && b.seconds > 0);
  const total = measured.reduce((acc, b) => acc + (b.seconds ?? 0), 0);
  if (total <= 0) {
    return <div className="an-empty">No measured TT bucket time recorded for this visit yet.</div>;
  }

  let cursor = 0;
  return (
    <div className="an-svg-wrap">
      <svg
        role="img"
        aria-label="TT time buckets B0 to B7 distribution"
        viewBox="0 0 600 38"
        width="100%"
        height={38}
        style={{ display: "block" }}
      >
        {measured.map((bucket) => {
          const secs = bucket.seconds ?? 0;
          const width = Math.max(2, (secs / total) * 600);
          const x = cursor;
          cursor += width;
          return (
            <g key={bucket.code}>
              <rect
                x={x}
                y={4}
                width={width}
                height={26}
                fill={BUCKET_COLORS[bucket.code] ?? "#66706f"}
              >
                <title>{`${bucket.code} (${bucket.label}): ${formatSeconds(secs)}`}</title>
              </rect>
              {width >= 34 && (
                <text
                  x={x + width / 2}
                  y={21}
                  textAnchor="middle"
                  fontSize={11}
                  fontWeight={700}
                  fill="#ffffff"
                >
                  {bucket.code}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function QcMoveRow({
  move,
  onInspectContainerInKg,
}: {
  move: QcMove;
  onInspectContainerInKg: (containerVisitId: number) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const isFallback = move.ideal_source === "fallback" || move.fallback_warning;
  const hasSegments = move.segments.length > 0 || (move.deltas && Object.keys(move.deltas).length > 0);

  return (
    <>
      <tr className={move.excluded ? "is-excluded" : undefined}>
        <td>
          <code>{`#${move.order_id ?? "—"} / L${move.leg_id ?? "—"}`}</code>
        </td>
        <td>
          {move.container_visit_id !== null ? (
            <button
              type="button"
              className="an-link-btn"
              onClick={() => onInspectContainerInKg(move.container_visit_id!)}
              title="Inspect container custody & delays in Knowledge Graph"
            >
              {`Container #${move.container_visit_id}`}
            </button>
          ) : (
            "—"
          )}
        </td>
        <td>{move.crane ?? "—"}</td>
        <td>{move.move_type}</td>
        <td>
          <div>{formatSeconds(move.t_ideal_s)}</div>
          {isFallback ? (
            <div style={{ marginTop: 3 }}>
              <span className="an-badge amber" title={move.fallback_warning_text ?? "60 s fallback ideal used"}>
                60 s fallback
              </span>
              <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                Computed ideal not available
              </div>
            </div>
          ) : (
            <span className="an-badge green" style={{ marginTop: 3 }}>
              {move.ideal_source}
            </span>
          )}
        </td>
        <td>
          <div>{formatSeconds(move.t_actual_s)}</div>
          {move.crane_controlled_s !== null && (
            <div className="muted" style={{ fontSize: 11 }}>
              {`Crane-ctrl: ${formatSeconds(move.crane_controlled_s)}`}
            </div>
          )}
        </td>
        <td>
          <strong>{formatPercent(move.p)}</strong>
          {move.above_standard && (
            <div style={{ marginTop: 3 }}>
              <span className="an-badge blue" title={move.above_standard_flag ?? "Above standard"}>
                Above std
              </span>
            </div>
          )}
        </td>
        <td>
          {move.wait_s !== null ? (
            <>
              <div>
                <strong>{formatSeconds(move.wait_s)}</strong>
              </div>
              <div className="muted" style={{ fontSize: 11 }}>
                {`${formatWaitCauseChe(move.wait_cause_che)} · ${formatWaitCauseKind(move.wait_cause_kind)}`}
              </div>
            </>
          ) : (
            <span className="muted">—</span>
          )}
        </td>
        <td>
          {move.excluded ? (
            <span className="an-badge muted" data-testid="qc-move-status">
              {`Excluded${move.excluded_reason ? `: ${move.excluded_reason}` : ""}`}
            </span>
          ) : move.t_actual_s === null ? (
            <span className="an-badge blue" data-testid="qc-move-status">In progress</span>
          ) : (
            <span className="an-badge green" data-testid="qc-move-status">Scored</span>
          )}
          {move.assumption_flags.length > 0 && (
            <div className="muted" style={{ fontSize: 11, marginTop: 3 }}>
              {`Assumed: ${move.assumption_flags.join(", ")}`}
            </div>
          )}
          {hasSegments && (
            <div style={{ marginTop: 4 }}>
              <button
                type="button"
                className="an-link-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded((prev) => !prev)}
              >
                {expanded ? "Hide segments" : `Segments (${move.segments.length})`}
              </button>
            </div>
          )}
        </td>
      </tr>
      {expanded && hasSegments && (
        <tr>
          <td colSpan={9}>
            <div className="an-segments">
              <strong>Ideal cycle segments:</strong>{" "}
              {move.segments.length > 0 ? (
                <ul style={{ margin: "4px 0 0 18px", padding: 0 }}>
                  {move.segments.map((seg, i) => (
                    <li key={i}>
                      <code>{String(seg.name ?? seg.label ?? `segment_${i + 1}`)}</code>:{" "}
                      {typeof seg.duration_s === "number" ? formatSeconds(seg.duration_s) : "—"}
                      {typeof seg.distance_m === "number" ? ` · ${seg.distance_m.toFixed(1)} m` : ""}
                      {typeof seg.speed_mps === "number" ? ` @ ${seg.speed_mps.toFixed(2)} m/s` : ""}
                    </li>
                  ))}
                </ul>
              ) : (
                <span className="muted">None</span>
              )}
              {move.deltas && Object.keys(move.deltas).length > 0 && (
                <div style={{ marginTop: 4 }}>
                  <strong>Deltas:</strong> <code>{JSON.stringify(move.deltas)}</code>
                </div>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

export function AnalyticsKpiView({
  kpis,
  loading,
  error,
  onInspectContainerInKg,
}: AnalyticsKpiViewProps) {
  if (error) {
    return (
      <div className="an-banner error" role="alert">
        <div>
          <strong>
            {error.reason === "historian_unavailable"
              ? "Historian unavailable"
              : "Analytics KPIs unavailable"}
          </strong>
          <div>{error.message}</div>
        </div>
      </div>
    );
  }

  if (loading && !kpis) {
    return <div className="an-empty">Loading visit KPIs from Historian...</div>;
  }

  if (!kpis) {
    return (
      <div className="an-banner info" role="status">
        <div>
          <strong>No carrier visit selected</strong>
          <div>Select a reset epoch and carrier visit above to inspect QC/TT OEE and waits.</div>
        </div>
      </div>
    );
  }

  const { meta, qc_oee: qc, tt_oee: tt, companions } = kpis;
  const isFastProfile = !meta.representative || meta.timing_profile === "fast";
  const showFallbackWarning = qc.fallback_warning || qc.fallback_count > 0;
  const fuelEntries = Object.entries(companions.tt_fuel_rates_realistic ?? {}).filter(
    (entry): entry is [string, number] => typeof entry[1] === "number" && Number.isFinite(entry[1]),
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {isFastProfile && (
        <div className="an-banner warn" role="alert" data-testid="fast-profile-warning">
          <div>
            <strong>Fast timing profile — not representative</strong>
            <div>
              {meta.profile_label || "Fast profile active."} Performance (P) and TT fuel rates in{" "}
              <code>fast</code> mode are not representative of realistic terminal operations.
            </div>
          </div>
        </div>
      )}

      {showFallbackWarning && (
        <div className="an-banner warn" role="alert" data-testid="fallback-warning-banner">
          <div>
            <strong>60 s ideal fallback active (D-140 3A)</strong>
            <div>
              {qc.fallback_warning_text ||
                `${qc.fallback_count} QC move(s) used the ${qc.fallback_ideal_s} s fallback ideal because a computed dynamic ideal was not available.`}
            </div>
          </div>
        </div>
      )}

      {qc.above_standard_count > 0 && qc.above_standard_warning && (
        <div className="an-banner info" role="status">
          <div>
            <strong>{`Above-standard moves (${qc.above_standard_count})`}</strong>
            <div>{qc.above_standard_warning}</div>
          </div>
        </div>
      )}

      {kpis.reason === "no_data" && (
        <div className="an-banner info" role="status">
          <div>
            <strong>No completed moves or jobs yet</strong>
            <div>Historian returned no scored QC moves or TT jobs for this visit.</div>
          </div>
        </div>
      )}

      <div className="an-grid-3">
        {/* Card 1: QC OEE Performance + Wait beside P */}
        <section className="an-card" aria-label="QC OEE Performance">
          <div className="an-card-head">
            <h2>QC OEE Performance (P)</h2>
            <span className={`an-badge ${isFastProfile ? "amber" : "green"}`}>
              {meta.profile_label || meta.timing_profile}
            </span>
          </div>
          <div className="an-kpi-row">
            <div>
              <div className="an-kpi-big" data-testid="qc-oee-p">
                {formatPercent(qc.performance)}
              </div>
              <div className="an-kpi-sub">{qc.ideal_label || "Dynamic ideal"}</div>
            </div>
            <div style={{ borderLeft: "1px solid var(--line)", paddingLeft: 14 }}>
              <div className="an-kpi-big" style={{ fontSize: 22 }} data-testid="qc-wait-beside-p">
                {qc.wait_s !== null ? formatSeconds(qc.wait_s) : "—"}
              </div>
              <div className="an-kpi-sub">
                {qc.wait_s !== null
                  ? "QC waiting for truck (in T_actual)"
                  : qc.wait_reason === "wait_phases_not_recorded"
                    ? "QC waiting for truck: wait phases not recorded"
                    : "QC waiting for truck"}
              </div>
            </div>
          </div>
          <dl className="an-meta-list">
            <dt>Scored moves</dt>
            <dd>{`${qc.moves} (${qc.excluded_count} excl.)`}</dd>
            <dt>Mean cycle / rate</dt>
            <dd>
              {`${formatSeconds(qc.cycle_s)} · ${formatRate(qc.implied_moves_per_h, "mv/h")}`}
            </dd>
            <dt>Sum ideal / actual</dt>
            <dd>{`${formatSeconds(qc.sum_ideal_s)} / ${formatSeconds(qc.sum_actual_s)}`}</dd>
            <dt>Mean ideal cycle</dt>
            <dd>{formatSeconds(qc.effective_mean_ideal_cycle_s)}</dd>
            <dt>Availability / Quality</dt>
            <dd className="muted">{`${formatBackendEnum(qc.availability)} / ${formatBackendEnum(qc.quality)}`}</dd>
            <dt>Speed basis (2A)</dt>
            <dd data-testid="qc-speed-basis">{formatBackendEnum(qc.speed_basis, "Telemetry reference speeds")}</dd>
          </dl>
          <div className="an-definition">
            <strong>K8:</strong>{" "}
            {qc.definition ||
              "P = sum(T_ideal) / sum(T_actual); T_actual includes truck waits (D-140 1B)."}
          </div>
        </section>

        {/* Card 2: TT Utilization & OEE */}
        <section className="an-card" aria-label="TT Utilization and OEE">
          <div className="an-card-head">
            <h2>TT Utilization (U)</h2>
            <span className="an-badge blue">{tt.net_cycle_label || "TT Net Cycle Time"}</span>
          </div>
          <div className="an-kpi-row">
            <div>
              <div className="an-kpi-big" data-testid="tt-oee-u">
                {formatPercent(tt.u)}
              </div>
              <div className="an-kpi-sub">Active (B4–B7) / (Active + B3)</div>
            </div>
            <div style={{ borderLeft: "1px solid var(--line)", paddingLeft: 14 }}>
              <div className="an-kpi-big" style={{ fontSize: 22 }}>
                {formatSeconds(kpis.tail_idle_s)}
              </div>
              <div className="an-kpi-sub">Tail idle</div>
            </div>
          </div>
          <dl className="an-meta-list">
            <dt>TT Jobs</dt>
            <dd>{`${kpis.tt_jobs.length} (${tt.excluded_count} excl.)`}</dd>
            <dt>TT Performance (PC)</dt>
            <dd className="muted">
              {tt.pc !== null ? formatPercent(tt.pc) : formatBackendEnum(tt.pc_reason, "Not defined")}
            </dd>
            <dt>Availability / Quality</dt>
            <dd className="muted">{`${formatBackendEnum(tt.availability)} / ${formatBackendEnum(tt.quality)}`}</dd>
            <dt>Period (sim time)</dt>
            <dd>
              {`${formatSimTimeMs(meta.period.start_sim_ms)} → ${formatSimTimeMs(meta.period.end_sim_ms)}`}
            </dd>
          </dl>
        </section>

        {/* Card 3: Companions & D-140 4A TT Fuel */}
        <section className="an-card" aria-label="Companion metrics and TT fuel">
          <div className="an-card-head">
            <h2>Companions &amp; TT Fuel (4A)</h2>
            {isFastProfile && (
              <span className="an-badge amber">Fast mode — not representative</span>
            )}
          </div>
          <dl className="an-meta-list">
            <dt>Yard dwell so far</dt>
            <dd>
              {`${formatSeconds(companions.dwell_so_far_s)} (${companions.dwell_so_far_count} in yard)`}
            </dd>
            <dt>Truck turn time</dt>
            <dd>
              {companions.scripted_truck_turn_time_s !== null
                ? formatSeconds(companions.scripted_truck_turn_time_s)
                : `— (${companions.scripted_truck_turn_time_label})`}
            </dd>
            {fuelEntries.map(([key, rate]) => (
              <div key={key} style={{ display: "contents" }}>
                <dt>{`TT fuel (${formatFuelRateLabel(key)})`}</dt>
                <dd>
                  {`${rate.toFixed(1)} L/h`}
                  {isFastProfile ? " (not representative in fast mode)" : ""}
                </dd>
              </div>
            ))}
          </dl>
          <div className="an-definition">
            D-140 4A: Realistic TT fuel reference rates (~3.5 L/h driving, ~1.8 L/h stationary).
            {isFastProfile
              ? " Fast profile is active — fuel/timing figures are not representative."
              : ""}
          </div>
        </section>
      </div>

      {/* Wait Attribution (D-140 1B) & TT Buckets (B0-B7) */}
      <div className="an-grid-2">
        <section className="an-card" aria-label="Wait attribution breakdown">
          <div className="an-card-head">
            <h3>Wait Attribution by Causing Machine (D-140 1B)</h3>
            <span className="an-badge muted">{`Source: ${qc.wait_attribution_source}`}</span>
          </div>
          {qc.wait_by_cause.length === 0 ? (
            <div className="an-empty">No attributed waits recorded for this visit.</div>
          ) : (
            <>
              <WaitByCauseChart items={qc.wait_by_cause} />
              <div className="an-table-wrap">
                <table className="an-table">
                  <thead>
                    <tr>
                      <th>Causing Machine</th>
                      <th>Cause Kind</th>
                      <th>Wait Time</th>
                      <th>Moves</th>
                    </tr>
                  </thead>
                  <tbody>
                    {qc.wait_by_cause.map((item, idx) => (
                      <tr key={`${item.wait_cause_che ?? "null"}:${item.wait_cause_kind}:${idx}`}>
                        <td>
                          <strong>{formatWaitCauseChe(item.wait_cause_che)}</strong>
                        </td>
                        <td>
                          <span className="an-badge amber">
                            {formatWaitCauseKind(item.wait_cause_kind)}
                          </span>
                        </td>
                        <td>{formatSeconds(item.wait_s)}</td>
                        <td>{item.moves}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>

        <section className="an-card" aria-label="TT time buckets">
          <div className="an-card-head">
            <h3>TT Time Buckets (B0–B7)</h3>
            <span className="an-badge muted">B1/B2 unmeasured</span>
          </div>
          <TtBucketsChart buckets={kpis.tt_buckets} />
          <div className="an-table-wrap">
            <table className="an-table">
              <thead>
                <tr>
                  <th>Bucket</th>
                  <th>Label</th>
                  <th>Seconds</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {kpis.tt_buckets.map((bucket) => (
                  <tr key={bucket.code}>
                    <td>
                      <span
                        style={{
                          display: "inline-block",
                          width: 10,
                          height: 10,
                          borderRadius: 2,
                          marginRight: 6,
                          background: BUCKET_COLORS[bucket.code] ?? "#66706f",
                        }}
                      />
                      <code>{bucket.code}</code>
                    </td>
                    <td>{bucket.label}</td>
                    <td>{bucket.measured ? formatSeconds(bucket.seconds) : "—"}</td>
                    <td>
                      <span className={`an-badge ${bucket.measured ? "green" : "muted"}`}>
                        {bucket.measured ? "Measured" : "Not measured"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* QC Moves Table */}
      <section className="an-card" aria-label="QC moves breakdown">
        <div className="an-card-head">
          <h3>{`QC Moves (${kpis.qc_moves.length})`}</h3>
          <span className="muted" style={{ fontSize: 12 }}>
            Click any container to inspect its custody chain &amp; delays in Knowledge Graph
          </span>
        </div>
        {kpis.qc_moves.length === 0 ? (
          <div className="an-empty">No QC moves recorded for this visit.</div>
        ) : (
          <div className="an-table-wrap">
            <table className="an-table">
              <thead>
                <tr>
                  <th>Order / Leg</th>
                  <th>Container</th>
                  <th>Crane</th>
                  <th>Type</th>
                  <th>T_ideal</th>
                  <th>T_actual</th>
                  <th>P</th>
                  <th>Wait (1B)</th>
                  <th>Status / Segments</th>
                </tr>
              </thead>
              <tbody>
                {kpis.qc_moves.map((move, idx) => (
                  <QcMoveRow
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

      {/* TT Jobs Table */}
      <section className="an-card" aria-label="TT jobs breakdown">
        <div className="an-card-head">
          <h3>{`TT Jobs (${kpis.tt_jobs.length})`}</h3>
        </div>
        {kpis.tt_jobs.length === 0 ? (
          <div className="an-empty">No TT jobs recorded for this visit.</div>
        ) : (
          <div className="an-table-wrap">
            <table className="an-table">
              <thead>
                <tr>
                  <th>TT</th>
                  <th>Order / Leg</th>
                  <th>Idle Before (B3)</th>
                  <th>B4</th>
                  <th>B5</th>
                  <th>B6</th>
                  <th>B7</th>
                  <th>Net Cycle</th>
                  <th>Gross Cycle</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {kpis.tt_jobs.map((job, idx) => (
                  <tr
                    key={`${job.order_id ?? "x"}:${job.leg_id ?? idx}`}
                    className={job.excluded ? "is-excluded" : undefined}
                  >
                    <td>
                      <strong>{job.tt ?? "—"}</strong>
                    </td>
                    <td>
                      <code>{`#${job.order_id ?? "—"} / L${job.leg_id ?? "—"}`}</code>
                    </td>
                    <td>{formatSeconds(job.idle_before_s)}</td>
                    <td>{formatSeconds(job.b4_s)}</td>
                    <td>{formatSeconds(job.b5_s)}</td>
                    <td>{formatSeconds(job.b6_s)}</td>
                    <td>{formatSeconds(job.b7_s)}</td>
                    <td>{formatSeconds(job.net_cycle_s)}</td>
                    <td>{formatSeconds(job.gross_cycle_s)}</td>
                    <td>
                      {job.excluded ? (
                        <span className="an-badge muted">
                          {`Excluded${job.excluded_reason ? `: ${job.excluded_reason}` : ""}`}
                        </span>
                      ) : (
                        <span className="an-badge green">Scored</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* RTG OEE (KG and KPI iteration 2, slice S1). Tolerates payloads without rtg_oee / rtg_moves. */}
      <RtgOeePanel
        rtgOee={kpis.rtg_oee}
        rtgMoves={kpis.rtg_moves}
        onInspectContainerInKg={onInspectContainerInKg}
      />
    </div>
  );
}
