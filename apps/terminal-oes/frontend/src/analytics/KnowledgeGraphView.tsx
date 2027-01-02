import { useMemo, useState } from "react";
import {
  formatDurationMs,
  formatSimTimeMs,
  formatWaitCauseChe,
  formatWaitCauseKind,
  kgDelayWaitLabel,
  nodeDisplayName,
} from "./format";
import type {
  KgContainerCustodyResponse,
  KgContainerDelaysResponse,
  KgEdge,
  KgNode,
  KgSubgraphResponse,
  KgSummaryResponse,
} from "./types";

interface KnowledgeGraphViewProps {
  summary: KgSummaryResponse | null;
  summaryRunLabel?: string;
  subgraph: KgSubgraphResponse | null;
  custody: KgContainerCustodyResponse | null;
  containerDelays: KgContainerDelaysResponse | null;
  loading: boolean;
  error: { reason: string; message: string } | null;
  containerError: { reason: string; message: string } | null;
  scopeToVisit: boolean;
  onToggleScopeToVisit: (val: boolean) => void;
  includeExcluded: boolean;
  onToggleIncludeExcluded: (val: boolean) => void;
  selectedContainerId: number | null;
  onSelectContainerId: (id: number | null) => void;
}

const LABEL_ORDER = [
  "Vessel",
  "Visit",
  "Process",
  "ProcessStep",
  "Container",
  "Move",
  "CHE",
  "Delay",
] as const;

const LABEL_COLORS: Record<string, string> = {
  Vessel: "#202927",
  Visit: "#2d678c",
  Process: "#4c6ef5",
  ProcessStep: "#6c5ce7",
  Container: "#147d64",
  Move: "#0f9d8a",
  CHE: "#b76a13",
  Delay: "#b23a3a",
};

interface PositionedNode {
  node: KgNode;
  x: number;
  y: number;
}

function layoutSubgraph(nodes: KgNode[]): {
  positioned: Map<string, PositionedNode>;
  width: number;
  height: number;
} {
  const byLabel = new Map<string, KgNode[]>();
  for (const node of nodes) {
    const list = byLabel.get(node.label) ?? [];
    list.push(node);
    byLabel.set(node.label, list);
  }

  const orderedLabels = [
    ...LABEL_ORDER.filter((l) => byLabel.has(l)),
    ...Array.from(byLabel.keys()).filter((l) => !(LABEL_ORDER as readonly string[]).includes(l)).sort(),
  ];

  const colSpacing = 155;
  const rowSpacing = 54;
  const padX = 84;
  const padY = 48;

  let maxRows = 1;
  for (const label of orderedLabels) {
    const count = byLabel.get(label)?.length ?? 0;
    if (count > maxRows) maxRows = count;
  }

  const width = Math.max(760, padX * 2 + Math.max(0, orderedLabels.length - 1) * colSpacing);
  const height = Math.max(380, padY * 2 + Math.max(0, maxRows - 1) * rowSpacing);
  const positioned = new Map<string, PositionedNode>();

  orderedLabels.forEach((label, colIdx) => {
    const group = byLabel.get(label) ?? [];
    const x = padX + colIdx * colSpacing;
    const totalGroupHeight = Math.max(0, (group.length - 1) * rowSpacing);
    const startY = (height - totalGroupHeight) / 2;
    group.forEach((node, rowIdx) => {
      positioned.set(node.key, {
        node,
        x,
        y: startY + rowIdx * rowSpacing,
      });
    });
  });

  return { positioned, width, height };
}

export function KnowledgeGraphView({
  summary,
  summaryRunLabel,
  subgraph,
  custody,
  containerDelays,
  loading,
  error,
  containerError,
  scopeToVisit,
  onToggleScopeToVisit,
  includeExcluded,
  onToggleIncludeExcluded,
  selectedContainerId,
  onSelectContainerId,
}: KnowledgeGraphViewProps) {
  const [search, setSearch] = useState("");
  const [activeLabels, setActiveLabels] = useState<Set<string>>(() => new Set());
  const [selectedNodeKey, setSelectedNodeKey] = useState<string | null>(null);
  const [containerInput, setContainerInput] = useState<string>(
    selectedContainerId !== null ? String(selectedContainerId) : "",
  );

  const allNodes = subgraph?.nodes ?? [];
  const allEdges = subgraph?.edges ?? [];

  const visibleNodes = useMemo(() => {
    const q = search.trim().toLowerCase();
    return allNodes.filter((node) => {
      if (activeLabels.size > 0 && !activeLabels.has(node.label)) return false;
      if (!q) return true;
      const text = `${node.label} ${node.key} ${nodeDisplayName(node)} ${JSON.stringify(node)}`.toLowerCase();
      return text.includes(q);
    });
  }, [allNodes, activeLabels, search]);

  const visibleNodeKeys = useMemo(() => new Set(visibleNodes.map((n) => n.key)), [visibleNodes]);

  const visibleEdges = useMemo(
    () => allEdges.filter((e) => visibleNodeKeys.has(e.source) && visibleNodeKeys.has(e.target)),
    [allEdges, visibleNodeKeys],
  );

  const layout = useMemo(() => layoutSubgraph(visibleNodes), [visibleNodes]);

  const nodeByKey = useMemo(() => {
    const map = new Map<string, KgNode>();
    for (const n of allNodes) map.set(n.key, n);
    return map;
  }, [allNodes]);

  const selectedNode: KgNode | null = useMemo(() => {
    if (selectedNodeKey && nodeByKey.has(selectedNodeKey)) {
      return nodeByKey.get(selectedNodeKey) ?? null;
    }
    return visibleNodes[0] ?? null;
  }, [selectedNodeKey, nodeByKey, visibleNodes]);

  const incomingEdges: KgEdge[] = useMemo(
    () => (selectedNode ? allEdges.filter((e) => e.target === selectedNode.key) : []),
    [allEdges, selectedNode],
  );

  const outgoingEdges: KgEdge[] = useMemo(
    () => (selectedNode ? allEdges.filter((e) => e.source === selectedNode.key) : []),
    [allEdges, selectedNode],
  );

  function toggleLabel(label: string) {
    setActiveLabels((prev) => {
      const next = new Set(prev);
      if (next.has(label)) next.delete(label);
      else next.add(label);
      return next;
    });
  }

  function handleSelectNode(node: KgNode) {
    setSelectedNodeKey(node.key);
    if (node.label === "Container" && typeof node.container_visit_id === "number") {
      setContainerInput(String(node.container_visit_id));
      onSelectContainerId(node.container_visit_id);
    }
  }

  function handleApplyContainer() {
    const trimmed = containerInput.trim();
    if (!trimmed) {
      onSelectContainerId(null);
      return;
    }
    const parsed = Number.parseInt(trimmed, 10);
    if (Number.isInteger(parsed) && parsed > 0) {
      onSelectContainerId(parsed);
    }
  }

  if (error) {
    return (
      <div className="an-banner error" role="alert" data-testid="kg-unavailable-banner">
        <div>
          <strong>
            {error.reason === "kg_unavailable"
              ? "Knowledge Graph (Neo4j) unavailable"
              : "Knowledge Graph error"}
          </strong>
          <div>{error.message}</div>
        </div>
      </div>
    );
  }

  if (loading && !summary && !subgraph) {
    return <div className="an-empty">Loading Knowledge Graph from Neo4j...</div>;
  }

  const labelCounts = summary?.counts ?? {};
  const availableLabels = Array.from(
    new Set([...Object.keys(labelCounts), ...allNodes.map((n) => n.label)]),
  ).sort((a, b) => {
    const ia = (LABEL_ORDER as readonly string[]).indexOf(a);
    const ib = (LABEL_ORDER as readonly string[]).indexOf(b);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Summary & Top Causes */}
      {summary && (
        <div className="an-grid-2">
          <section className="an-card" aria-label="Knowledge graph summary">
            <div className="an-card-head">
              <h2>Knowledge Graph Summary</h2>
              <span className="an-badge blue" title={"Reset epoch: " + summary.reset_epoch}>
                {summaryRunLabel ?? "Run started: unknown"}
              </span>
            </div>
            <div className="an-kpi-row">
              <div>
                <div className="an-kpi-big" data-testid="kg-node-count">
                  {summary.node_count}
                </div>
                <div className="an-kpi-sub">Nodes</div>
              </div>
              <div style={{ borderLeft: "1px solid var(--line)", paddingLeft: 14 }}>
                <div className="an-kpi-big" data-testid="kg-edge-count">
                  {summary.edge_count}
                </div>
                <div className="an-kpi-sub">Edges</div>
              </div>
              <div style={{ borderLeft: "1px solid var(--line)", paddingLeft: 14 }}>
                <div className="an-kpi-big" style={{ fontSize: 22 }}>
                  {formatDurationMs(summary.total_real_delay_ms)}
                </div>
                <div className="an-kpi-sub">
                  {`${summary.real_delay_count} real / ${summary.excluded_delay_count} excl. delays`}
                </div>
              </div>
            </div>
            <div className="an-chip-row" aria-label="Filter by node label">
              {availableLabels.map((label) => {
                const active = activeLabels.has(label);
                return (
                  <button
                    key={label}
                    type="button"
                    className="an-chip"
                    aria-pressed={active}
                    onClick={() => toggleLabel(label)}
                  >
                    <span
                      style={{
                        display: "inline-block",
                        width: 8,
                        height: 8,
                        borderRadius: "50%",
                        marginRight: 5,
                        background: LABEL_COLORS[label] ?? "#66706f",
                      }}
                    />
                    {`${label} (${labelCounts[label] ?? 0})`}
                  </button>
                );
              })}
              {activeLabels.size > 0 && (
                <button
                  type="button"
                  className="an-link-btn"
                  onClick={() => setActiveLabels(new Set())}
                >
                  Clear labels
                </button>
              )}
            </div>
          </section>

          <section className="an-card" aria-label="Top delay causes in Knowledge Graph">
            <div className="an-card-head">
              <h3>Top Delay Causes</h3>
              <span className="an-badge muted">{`${summary.top_causes.length} causes`}</span>
            </div>
            {summary.top_causes.length === 0 ? (
              <div className="an-empty">No real delays projected in this run.</div>
            ) : (
              <div className="an-table-wrap">
                <table className="an-table">
                  <thead>
                    <tr>
                      <th>Cause</th>
                      <th>Category</th>
                      <th>Causing CHE</th>
                      <th>Count</th>
                      <th>Total Duration</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.top_causes.slice(0, 8).map((c, idx) => (
                      <tr key={idx}>
                        <td>
                          {formatWaitCauseKind(c.cause)}
                          {kgDelayWaitLabel(c) && (
                            <span className="an-badge muted" style={{ marginLeft: 6 }}>
                              {kgDelayWaitLabel(c)}
                            </span>
                          )}
                        </td>
                        <td>
                          <span className="an-badge muted">{c.category ? formatWaitCauseKind(c.category) : "—"}</span>
                        </td>
                        <td>{formatWaitCauseChe(c.wait_cause_che_name)}</td>
                        <td>{c.count}</td>
                        <td>
                          <strong>{formatDurationMs(c.total_duration_ms)}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}

      {/* Subgraph Filter Bar */}
      <section className="an-card" aria-label="Knowledge graph explorer">
        <div className="an-card-head">
          <h2>Subgraph Explorer</h2>
          <div className="an-controls">
            <label className="an-field">
              Search
              <input
                type="text"
                placeholder="Node name, CHE, container..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </label>
            <label className="an-field">
              Container ID
              <input
                type="number"
                min={1}
                placeholder="e.g. 101"
                value={containerInput}
                onChange={(e) => setContainerInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleApplyContainer();
                }}
              />
            </label>
            <button type="button" onClick={handleApplyContainer}>
              Inspect container
            </button>
            {selectedContainerId !== null && (
              <button
                type="button"
                onClick={() => {
                  setContainerInput("");
                  onSelectContainerId(null);
                }}
              >
                Clear container
              </button>
            )}
            <label className="an-field" style={{ cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={scopeToVisit}
                onChange={(e) => onToggleScopeToVisit(e.target.checked)}
              />
              Scope to selected visit
            </label>
            <label className="an-field" style={{ cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={includeExcluded}
                onChange={(e) => onToggleIncludeExcluded(e.target.checked)}
              />
              Include excluded delays
            </label>
          </div>
        </div>

        {subgraph?.truncated && (
          <div className="an-banner warn" role="status">
            <div>
              <strong>Subgraph truncated</strong>
              <div>
                Showing up to {subgraph.max_nodes} nodes and {subgraph.max_edges} edges. Filter by
                carrier visit or container ID to inspect a smaller neighborhood.
              </div>
            </div>
          </div>
        )}

        <div className="an-kg-workspace">
          {/* Interactive SVG Graph */}
          <div>
            {visibleNodes.length === 0 ? (
              <div className="an-empty">No graph nodes match the current filters.</div>
            ) : (
              <div className="an-svg-wrap">
                <svg
                  className="an-kg-svg"
                  role="img"
                  aria-label="Knowledge Graph subgraph visualization"
                  viewBox={`0 0 ${layout.width} ${layout.height}`}
                >
                  <defs>
                    <marker
                      id="kg-arrow"
                      viewBox="0 0 10 10"
                      refX="9"
                      refY="5"
                      markerWidth="6"
                      markerHeight="6"
                      orient="auto-start-reverse"
                    >
                      <path d="M 0 1 L 10 5 L 0 9 z" fill="#8b9794" />
                    </marker>
                  </defs>

                  {/* Edges */}
                  {visibleEdges.map((edge, idx) => {
                    const src = layout.positioned.get(edge.source);
                    const tgt = layout.positioned.get(edge.target);
                    if (!src || !tgt) return null;
                    const highlighted =
                      selectedNode &&
                      (edge.source === selectedNode.key || edge.target === selectedNode.key);
                    const midX = (src.x + tgt.x) / 2;
                    const midY = (src.y + tgt.y) / 2;
                    return (
                      <g key={`${edge.source}:${edge.type}:${edge.target}:${idx}`}>
                        <line
                          x1={src.x}
                          y1={src.y}
                          x2={tgt.x}
                          y2={tgt.y}
                          stroke={highlighted ? "#147d64" : "#b8c3bf"}
                          strokeWidth={highlighted ? 2.2 : 1.1}
                          opacity={highlighted ? 0.95 : 0.6}
                          markerEnd="url(#kg-arrow)"
                        />
                        {highlighted && (
                          <text
                            x={midX}
                            y={midY - 4}
                            textAnchor="middle"
                            fontSize={9}
                            fontWeight={600}
                            fill="#18201f"
                          >
                            {edge.type}
                          </text>
                        )}
                      </g>
                    );
                  })}

                  {/* Nodes */}
                  {visibleNodes.map((node) => {
                    const pos = layout.positioned.get(node.key);
                    if (!pos) return null;
                    const isSelected = selectedNode?.key === node.key;
                    const fill = LABEL_COLORS[node.label] ?? "#495452";
                    const name = nodeDisplayName(node);
                    return (
                      <g
                        key={node.key}
                        transform={`translate(${pos.x}, ${pos.y})`}
                        style={{ cursor: "pointer" }}
                        onClick={() => handleSelectNode(node)}
                      >
                        <circle
                          r={isSelected ? 16 : 12}
                          fill={fill}
                          stroke={isSelected ? "#18201f" : "#ffffff"}
                          strokeWidth={isSelected ? 3 : 1.5}
                        />
                        <text
                          y={26}
                          textAnchor="middle"
                          fontSize={10}
                          fontWeight={isSelected ? 700 : 500}
                          fill="#18201f"
                        >
                          {name.length > 18 ? `${name.slice(0, 17)}…` : name}
                        </text>
                        <text y={3} textAnchor="middle" fontSize={8} fontWeight={700} fill="#fff">
                          {node.label.slice(0, 2).toUpperCase()}
                        </text>
                        <title>{`${node.label}: ${name} (${node.key})`}</title>
                      </g>
                    );
                  })}
                </svg>
              </div>
            )}
          </div>

          {/* Node & Neighborhood Inspector */}
          <aside className="an-card" style={{ margin: 0 }} aria-label="Selected node inspector">
            <div className="an-card-head">
              <h3>Node Inspector</h3>
              {selectedNode && (
                <span className="an-badge blue">{selectedNode.label}</span>
              )}
            </div>
            {!selectedNode ? (
              <div className="an-empty">Click any node in the graph to inspect its properties and hops.</div>
            ) : (
              <>
                <div>
                  <strong>{nodeDisplayName(selectedNode)}</strong>
                  <div className="muted" style={{ fontSize: 11, wordBreak: "break-all" }}>
                    <code>{selectedNode.key}</code>
                  </div>
                </div>

                <div className="an-table-wrap">
                  <table className="an-table">
                    <tbody>
                      {Object.entries(selectedNode)
                        .filter(([k]) => k !== "key" && k !== "label")
                        .map(([k, v]) => (
                          <tr key={k}>
                            <th>{k}</th>
                            <td>
                              <code>{typeof v === "object" ? JSON.stringify(v) : String(v ?? "—")}</code>
                            </td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>

                <div>
                  <strong style={{ fontSize: 12 }}>
                    {`Outgoing (${outgoingEdges.length})`}
                  </strong>
                  {outgoingEdges.length === 0 ? (
                    <div className="muted" style={{ fontSize: 12 }}>None</div>
                  ) : (
                    <ul className="an-rel-list" style={{ marginTop: 4 }}>
                      {outgoingEdges.map((edge, idx) => {
                        const target = nodeByKey.get(edge.target);
                        return (
                          <li key={idx} className="an-rel-item">
                            <span className="an-badge muted">{edge.type}</span>
                            <span>→</span>
                            {target ? (
                              <button
                                type="button"
                                className="an-link-btn"
                                onClick={() => handleSelectNode(target)}
                              >
                                {`${target.label}: ${nodeDisplayName(target)}`}
                              </button>
                            ) : (
                              <code>{edge.target}</code>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>

                <div>
                  <strong style={{ fontSize: 12 }}>
                    {`Incoming (${incomingEdges.length})`}
                  </strong>
                  {incomingEdges.length === 0 ? (
                    <div className="muted" style={{ fontSize: 12 }}>None</div>
                  ) : (
                    <ul className="an-rel-list" style={{ marginTop: 4 }}>
                      {incomingEdges.map((edge, idx) => {
                        const source = nodeByKey.get(edge.source);
                        return (
                          <li key={idx} className="an-rel-item">
                            {source ? (
                              <button
                                type="button"
                                className="an-link-btn"
                                onClick={() => handleSelectNode(source)}
                              >
                                {`${source.label}: ${nodeDisplayName(source)}`}
                              </button>
                            ) : (
                              <code>{edge.source}</code>
                            )}
                            <span>→</span>
                            <span className="an-badge muted">{edge.type}</span>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </>
            )}
          </aside>
        </div>
      </section>

      {/* Container Custody & Delays Inspector */}
      {selectedContainerId !== null && (
        <div className="an-grid-2" data-testid="kg-container-detail">
          {containerError ? (
            <div className="an-banner warn" role="alert" style={{ gridColumn: "1 / -1" }}>
              <div>
                <strong>{`Container #${selectedContainerId} lookup failed`}</strong>
                <div>{containerError.message}</div>
              </div>
            </div>
          ) : (
            <>
              <section className="an-card" aria-label="Container custody chain">
                <div className="an-card-head">
                  <h3>{`Container #${selectedContainerId} Custody Chain`}</h3>
                  {custody && (
                    custody.current_che ? (
                      <span className="an-badge green" data-testid="kg-custody-location-badge">
                        {`AT_CHE: ${nodeDisplayName(custody.current_che)}`}
                      </span>
                    ) : (
                      <span className="an-badge blue" data-testid="kg-custody-location-badge">
                        {custody.container.yard_position_id !== null &&
                        custody.container.yard_position_id !== undefined &&
                        String(custody.container.yard_position_id).trim() !== ""
                          ? `In yard: ${String(custody.container.yard_position_id)}`
                          : typeof custody.container.status === "string" && custody.container.status
                            ? `Grounded (${custody.container.status})`
                            : "Grounded"}
                      </span>
                    )
                  )}
                </div>
                {!custody ? (
                  <div className="an-empty">Loading container custody chain...</div>
                ) : (
                  <>
                    <dl className="an-meta-list">
                      <dt>Container</dt>
                      <dd>{nodeDisplayName(custody.container)}</dd>
                      <dt>Visit / Vessel</dt>
                      <dd>
                        {`${custody.visit ? nodeDisplayName(custody.visit) : "—"} / ${custody.vessel ? nodeDisplayName(custody.vessel) : "—"}`}
                      </dd>
                      <dt>Current location</dt>
                      <dd data-testid="kg-custody-current-location">
                        {custody.current_che
                          ? `On CHE (${nodeDisplayName(custody.current_che)})`
                          : custody.container.yard_position_id !== null &&
                              custody.container.yard_position_id !== undefined &&
                              String(custody.container.yard_position_id).trim() !== ""
                            ? `Yard position ${String(custody.container.yard_position_id)}`
                            : "Grounded (yard position not recorded)"}
                      </dd>
                      <dt>Status / Last event</dt>
                      <dd>
                        {`${typeof custody.container.status === "string" && custody.container.status ? custody.container.status : "—"} · ${typeof custody.container.last_event === "string" && custody.container.last_event ? custody.container.last_event : "—"}`}
                      </dd>
                    </dl>
                    {custody.moves.length === 0 ? (
                      <div className="an-empty">No custody moves projected for this container.</div>
                    ) : (
                      <div className="an-table-wrap">
                        <table className="an-table">
                          <thead>
                            <tr>
                              <th>Sim Time</th>
                              <th>Process / Step</th>
                              <th>From CHE</th>
                              <th>To CHE</th>
                              <th>Leg</th>
                            </tr>
                          </thead>
                          <tbody>
                            {custody.moves.map((m) => (
                              <tr key={m.key}>
                                <td>
                                  <code>{formatSimTimeMs(m.sim_time_ms)}</code>
                                </td>
                                <td>
                                  {`${m.process_type || "—"} · ${m.process_step || m.step_kind || "—"}`}
                                </td>
                                <td>{m.from_che_name || "—"}</td>
                                <td>{m.to_che_name || "—"}</td>
                                <td>{m.leg_id ?? "—"}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </>
                )}
              </section>

              <section className="an-card" aria-label="Container delays">
                <div className="an-card-head">
                  <h3>{`Container #${selectedContainerId} Delays`}</h3>
                  {containerDelays && (
                    <span className="an-badge amber">
                      {`${formatDurationMs(containerDelays.total_delay_ms)} (${containerDelays.real_delay_count} real / ${containerDelays.excluded_count} excl.)`}
                    </span>
                  )}
                </div>
                {!containerDelays ? (
                  <div className="an-empty">Loading container delays...</div>
                ) : containerDelays.delays.length === 0 ? (
                  <div className="an-empty">No delays recorded for this container.</div>
                ) : (
                  <div className="an-table-wrap">
                    <table className="an-table">
                      <thead>
                        <tr>
                          <th>Cause</th>
                          <th>Owned By (CHE)</th>
                          <th>Causing CHE</th>
                          <th>Step</th>
                          <th>Duration</th>
                          <th>Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {containerDelays.delays.map((d) => (
                          <tr key={d.key} className={d.excluded ? "is-excluded" : undefined}>
                            <td>
                              {formatWaitCauseKind(d.wait_cause_kind ?? d.cause)}
                              {kgDelayWaitLabel(d) && (
                                <span className="an-badge muted" style={{ marginLeft: 6 }}>
                                  {kgDelayWaitLabel(d)}
                                </span>
                              )}
                            </td>
                            <td>{d.owner_che_name || "—"}</td>
                            <td>{formatWaitCauseChe(d.wait_cause_che_name)}</td>
                            <td>{d.process_step || "—"}</td>
                            <td>
                              <strong>{formatDurationMs(d.duration_ms)}</strong>
                            </td>
                            <td>
                              {d.excluded ? (
                                <span className="an-badge muted">Excluded</span>
                              ) : (
                                <span className="an-badge red">Real</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      )}
    </div>
  );
}
