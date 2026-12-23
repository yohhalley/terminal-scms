import { useMemo, useState } from "react";
import { formatDurationMs, formatSimTimeMs } from "./format";
import type { TimelineResponse } from "./types";

interface VisitTimelineViewProps {
  timeline: TimelineResponse | null;
  loading: boolean;
  error: { reason: string; message: string } | null;
}

export function VisitTimelineView({ timeline, loading, error }: VisitTimelineViewProps) {
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [search, setSearch] = useState<string>("");

  const entries = timeline?.entries ?? [];
  const kinds = useMemo(() => {
    const set = new Set<string>();
    for (const e of entries) set.add(e.kind);
    return Array.from(set).sort();
  }, [entries]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return entries.filter((entry) => {
      if (kindFilter !== "all" && entry.kind !== kindFilter) return false;
      if (!q) return true;
      const haystack = [
        entry.kind,
        entry.name ?? "",
        entry.entity_type ?? "",
        entry.entity_id !== null ? String(entry.entity_id) : "",
        entry.order_id !== null ? String(entry.order_id) : "",
        entry.che_id !== null ? String(entry.che_id) : "",
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [entries, kindFilter, search]);

  const timeBounds = useMemo(() => {
    let minMs = Number.POSITIVE_INFINITY;
    let maxMs = Number.NEGATIVE_INFINITY;
    for (const e of filtered) {
      if (typeof e.sim_time_ms === "number") {
        if (e.sim_time_ms < minMs) minMs = e.sim_time_ms;
        if (e.sim_time_ms > maxMs) maxMs = e.sim_time_ms;
      }
      if (typeof e.end_sim_time_ms === "number" && e.end_sim_time_ms > maxMs) {
        maxMs = e.end_sim_time_ms;
      }
    }
    if (!Number.isFinite(minMs) || !Number.isFinite(maxMs)) return null;
    return { minMs, maxMs: Math.max(maxMs, minMs + 1000) };
  }, [filtered]);

  if (error) {
    return (
      <div className="an-banner error" role="alert">
        <div>
          <strong>Timeline unavailable</strong>
          <div>{error.message}</div>
        </div>
      </div>
    );
  }

  if (loading && !timeline) {
    return <div className="an-empty">Loading visit timeline...</div>;
  }

  if (!timeline) {
    return (
      <div className="an-banner info" role="status">
        <div>
          <strong>No carrier visit selected</strong>
          <div>Select a carrier visit above to inspect its Historian event and state timeline.</div>
        </div>
      </div>
    );
  }

  const spanPreview = filtered.filter((e) => typeof e.sim_time_ms === "number").slice(0, 40);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <section className="an-card">
        <div className="an-card-head">
          <h2>{`Visit #${timeline.carrier_visit_id} Timeline (${filtered.length} / ${entries.length})`}</h2>
          <div className="an-controls">
            <label className="an-field">
              Kind
              <select value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}>
                <option value="all">All kinds ({entries.length})</option>
                {kinds.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
            </label>
            <label className="an-field">
              Filter
              <input
                type="text"
                placeholder="Name, order, CHE..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </label>
          </div>
        </div>

        {timeBounds && spanPreview.length > 0 && (
          <div className="an-svg-wrap">
            <svg
              role="img"
              aria-label="Visit timeline spans and events"
              viewBox={`0 0 720 ${Math.max(56, spanPreview.length * 16 + 24)}`}
              width="100%"
              height={Math.max(56, spanPreview.length * 16 + 24)}
              style={{ display: "block" }}
            >
              <text x={150} y={14} fontSize={10} fill="#66706f">
                {formatSimTimeMs(timeBounds.minMs)}
              </text>
              <text x={710} y={14} textAnchor="end" fontSize={10} fill="#66706f">
                {formatSimTimeMs(timeBounds.maxMs)}
              </text>
              {spanPreview.map((entry, idx) => {
                const y = 22 + idx * 16;
                const span = timeBounds.maxMs - timeBounds.minMs;
                const startX = 150 + (((entry.sim_time_ms ?? timeBounds.minMs) - timeBounds.minMs) / span) * 555;
                const endMs = entry.end_sim_time_ms ?? entry.sim_time_ms ?? timeBounds.minMs;
                const width = Math.max(5, ((endMs - (entry.sim_time_ms ?? timeBounds.minMs)) / span) * 555);
                const label = `${entry.name ?? entry.kind}${entry.order_id ? ` #${entry.order_id}` : ""}`;
                return (
                  <g key={idx}>
                    <text x={0} y={y + 10} fontSize={10} fill="#394441">
                      {label.length > 22 ? `${label.slice(0, 21)}…` : label}
                    </text>
                    <rect
                      x={startX}
                      y={y + 1}
                      width={width}
                      height={11}
                      rx={2}
                      fill={entry.end_sim_time_ms !== null ? "#2d678c" : "#147d64"}
                    >
                      <title>
                        {`${entry.kind}: ${entry.name ?? ""} (${formatSimTimeMs(entry.sim_time_ms)})`}
                      </title>
                    </rect>
                  </g>
                );
              })}
            </svg>
          </div>
        )}

        {filtered.length === 0 ? (
          <div className="an-empty">No timeline entries match the current filter.</div>
        ) : (
          <div className="an-table-wrap">
            <table className="an-table">
              <thead>
                <tr>
                  <th>Sim Time</th>
                  <th>Duration</th>
                  <th>Kind</th>
                  <th>Name</th>
                  <th>Entity</th>
                  <th>CHE</th>
                  <th>Order / Leg</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((entry, idx) => {
                  const durMs =
                    entry.sim_time_ms !== null &&
                    entry.end_sim_time_ms !== null &&
                    entry.end_sim_time_ms >= entry.sim_time_ms
                      ? entry.end_sim_time_ms - entry.sim_time_ms
                      : null;
                  return (
                    <tr key={idx}>
                      <td>
                        <code>{formatSimTimeMs(entry.sim_time_ms)}</code>
                      </td>
                      <td>{formatDurationMs(durMs)}</td>
                      <td>
                        <span className="an-badge muted">{entry.kind}</span>
                      </td>
                      <td>{entry.name ?? "—"}</td>
                      <td>
                        {entry.entity_type
                          ? `${entry.entity_type}${entry.entity_id !== null ? ` #${entry.entity_id}` : ""}`
                          : "—"}
                      </td>
                      <td>{entry.che_id !== null ? `CHE #${entry.che_id}` : "—"}</td>
                      <td>
                        {entry.order_id !== null
                          ? `#${entry.order_id}${entry.leg_id !== null ? ` / L${entry.leg_id}` : ""}`
                          : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
