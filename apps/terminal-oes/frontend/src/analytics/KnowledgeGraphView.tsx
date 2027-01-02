import { useEffect, useMemo, useRef, useState } from "react";
import { buildQueryUrl, EtagJsonClient } from "./api";
import type { KgEdge, KgNode, VisitItem } from "./types";

// Search-first Knowledge Graph (demo feedback, PR D).
// Nothing is loaded until the user searches by container number. Results come from
// the login-protected OES proxy (/analytics/api/graph/search.json, #245) and the
// bounded neighbourhood (/analytics/api/graph/neighbourhood.json, pending backend PR).

export interface KnowledgeGraphViewProps {
  fetchImpl?: typeof fetch;
  /** Selected run, sent as reset_epoch. Never displayed. */
  resetEpoch?: string;
  /** Used only to name carrier visits in the match list. */
  visits?: VisitItem[];
}

export interface KgSearchMatch {
  key: string;
  container_number: string;
  container_visit_ids: number[];
  carrier_visit_ids: number[];
  status: string;
}

export interface KgSearchResponse {
  reset_epoch: string;
  query: string;
  truncated: boolean;
  matches: KgSearchMatch[];
}

export interface KgNeighbourhoodResponse {
  reset_epoch: string;
  root: string;
  depth: number;
  nodes: KgNode[];
  edges: KgEdge[];
  truncated: boolean;
  edges_truncated: boolean;
  next_cursor: string | null;
  limits: { max_nodes: number; max_depth: number; max_edges: number; hard_max_nodes: number };
}

const SEARCH_URL = "/analytics/api/graph/search.json";
const NEIGHBOURHOOD_URL = "/analytics/api/graph/neighbourhood.json";
const CONTAINER_NUMBER_RE = /^[A-Z]{4}[0-9]{7}$/;
export const VALIDATION_MESSAGE =
  "Enter a container number: 4 letters followed by 7 digits, for example ABCU1234567.";
const UNAVAILABLE_MESSAGE = "The Knowledge Graph is unavailable right now. Try again later.";

/** Uppercase and drop all whitespace, matching the search API. */
export function normaliseContainerNumber(raw: string): string {
  return raw.replace(/\s+/g, "").toUpperCase();
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Visible node label. Never falls back to an internal id or the node key.
 * Containers show their container number, or "Container (no number)".
 */
export function kgNodeLabel(node: KgNode): string {
  if (node.label === "Container") {
    return text(node.container_number) || "Container (no number)";
  }
  const candidates = [
    node.che_name,
    node.vessel_name,
    node.visit_code,
    node.entity_code,
    node.step_kind,
    node.process_type,
    node.cause,
    node.name,
  ];
  for (const c of candidates) {
    if (text(c)) return text(c);
  }
  return node.label || "Node";
}

function searchErrorMessage(status: number, reason: string): string {
  if (status === 503 || reason === "kg_unavailable") return UNAVAILABLE_MESSAGE;
  if (reason === "invalid_container_number") return VALIDATION_MESSAGE;
  return "Could not search the Knowledge Graph. Try again.";
}

function neighbourhoodErrorMessage(status: number, reason: string, loadingMore: boolean): string {
  if (status === 503 || reason === "kg_unavailable") return UNAVAILABLE_MESSAGE;
  if (status === 404 || reason === "node_not_found") {
    return "This container is no longer in the Knowledge Graph. Search again.";
  }
  if (loadingMore || reason === "invalid_cursor") {
    return "Could not load more of this neighbourhood. Search again.";
  }
  return "Could not open this container's neighbourhood. Search again.";
}

const LABEL_ORDER = ["Vessel", "Visit", "Process", "ProcessStep", "Container", "Move", "CHE", "Delay"] as const;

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

function layoutNodes(nodes: KgNode[]): { positioned: Map<string, PositionedNode>; width: number; height: number } {
  const byLabel = new Map<string, KgNode[]>();
  for (const node of nodes) {
    const list = byLabel.get(node.label) ?? [];
    list.push(node);
    byLabel.set(node.label, list);
  }
  const ordered = [
    ...LABEL_ORDER.filter((l) => byLabel.has(l)),
    ...Array.from(byLabel.keys())
      .filter((l) => !(LABEL_ORDER as readonly string[]).includes(l))
      .sort(),
  ];
  const colSpacing = 155;
  const rowSpacing = 54;
  const padX = 84;
  const padY = 48;
  let maxRows = 1;
  for (const label of ordered) maxRows = Math.max(maxRows, byLabel.get(label)?.length ?? 0);
  const width = Math.max(760, padX * 2 + Math.max(0, ordered.length - 1) * colSpacing);
  const height = Math.max(380, padY * 2 + Math.max(0, maxRows - 1) * rowSpacing);
  const positioned = new Map<string, PositionedNode>();
  ordered.forEach((label, colIdx) => {
    const group = byLabel.get(label) ?? [];
    const x = padX + colIdx * colSpacing;
    const startY = (height - Math.max(0, (group.length - 1) * rowSpacing)) / 2;
    group.forEach((node, rowIdx) => positioned.set(node.key, { node, x, y: startY + rowIdx * rowSpacing }));
  });
  return { positioned, width, height };
}

interface Neighbourhood {
  root: string;
  key: string;
  depth: 1 | 2;
  nodes: KgNode[];
  edges: KgEdge[];
  truncated: boolean;
  edgesTruncated: boolean;
  nextCursor: string | null;
}

export function KnowledgeGraphView({ fetchImpl, resetEpoch, visits }: KnowledgeGraphViewProps) {
  const clientRef = useRef<EtagJsonClient | null>(null);
  if (!clientRef.current) clientRef.current = new EtagJsonClient(fetchImpl);
  const client = clientRef.current;
  const abortRef = useRef<AbortController | null>(null);

  const [input, setInput] = useState("");
  const [validation, setValidation] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchedNumber, setSearchedNumber] = useState<string | null>(null);
  const [matches, setMatches] = useState<KgSearchMatch[] | null>(null);
  const [searchTruncated, setSearchTruncated] = useState(false);

  const [nb, setNb] = useState<Neighbourhood | null>(null);
  const [nbLoading, setNbLoading] = useState(false);
  const [nbError, setNbError] = useState<string | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);

  function freshSignal(): AbortSignal {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    return controller.signal;
  }

  async function loadNeighbourhood(
    key: string,
    depth: 1 | 2,
    cursor: string | null,
    previous: Neighbourhood | null,
  ) {
    const signal = freshSignal();
    setNbLoading(true);
    setNbError(null);
    if (!cursor) setNb(null);
    const url = buildQueryUrl(NEIGHBOURHOOD_URL, {
      node: key,
      depth,
      cursor: cursor ?? undefined,
      reset_epoch: resetEpoch || undefined,
    });
    const res = await client.get<KgNeighbourhoodResponse>(url, signal);
    if (res.kind === "aborted" || signal.aborted) return;
    setNbLoading(false);
    if (res.kind === "error") {
      setNbError(neighbourhoodErrorMessage(res.status, res.reason, cursor !== null));
      if (cursor && previous) setNb(previous);
      return;
    }
    if (res.kind !== "ok" && res.data === undefined) return;
    const data = res.data as KgNeighbourhoodResponse;
    const base = cursor && previous ? previous : null;
    const nodes = base ? [...base.nodes] : [];
    const seen = new Set(nodes.map((n) => n.key));
    for (const n of data.nodes ?? []) {
      if (!seen.has(n.key)) {
        seen.add(n.key);
        nodes.push(n);
      }
    }
    const edges = base ? [...base.edges] : [];
    const edgeSeen = new Set(edges.map((e) => `${e.source}|${e.type}|${e.target}`));
    for (const e of data.edges ?? []) {
      const id = `${e.source}|${e.type}|${e.target}`;
      if (!edgeSeen.has(id)) {
        edgeSeen.add(id);
        edges.push(e);
      }
    }
    setNb({
      root: data.root,
      key,
      depth,
      nodes,
      edges,
      truncated: Boolean(data.truncated),
      edgesTruncated: Boolean(data.edges_truncated),
      nextCursor: data.next_cursor ?? null,
    });
  }

  async function runSearch() {
    const number = normaliseContainerNumber(input);
    if (!CONTAINER_NUMBER_RE.test(number)) {
      setValidation(VALIDATION_MESSAGE);
      return;
    }
    setValidation(null);
    const signal = freshSignal();
    setSearching(true);
    setSearchError(null);
    setMatches(null);
    setSearchedNumber(number);
    setNb(null);
    setNbError(null);
    const url = buildQueryUrl(SEARCH_URL, {
      container_number: number,
      reset_epoch: resetEpoch || undefined,
    });
    const res = await client.get<KgSearchResponse>(url, signal);
    if (res.kind === "aborted" || signal.aborted) return;
    setSearching(false);
    if (res.kind === "error") {
      setSearchError(searchErrorMessage(res.status, res.reason));
      return;
    }
    if (res.kind !== "ok" && res.data === undefined) return;
    const data = res.data as KgSearchResponse;
    const found = Array.isArray(data.matches) ? data.matches : [];
    setMatches(found);
    setSearchTruncated(Boolean(data.truncated));
    if (found.length === 1) {
      void loadNeighbourhood(found[0].key, 1, null, null);
    }
  }

  function carrierVisitText(match: KgSearchMatch): string {
    const ids = match.carrier_visit_ids ?? [];
    if (ids.length === 0) return "Carrier visit unknown";
    const names = ids
      .map((id) => visits?.find((v) => v.carrier_visit_id === id)?.label)
      .filter((l): l is string => typeof l === "string" && l.trim().length > 0);
    return names.length > 0 ? names.join(", ") : "Carrier visit name unavailable";
  }

  const layout = useMemo(() => layoutNodes(nb?.nodes ?? []), [nb]);

  return (
    <div data-testid="kg-search-view" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <section className="an-card" aria-label="Knowledge Graph container search">
        <div className="an-card-head">
          <h2>Knowledge Graph</h2>
        </div>
        <form
          className="an-controls"
          onSubmit={(e) => {
            e.preventDefault();
            void runSearch();
          }}
        >
          <label className="an-field">
            Container number
            <input
              type="text"
              autoComplete="off"
              spellCheck={false}
              placeholder="e.g. ABCU1234567"
              value={input}
              aria-invalid={validation ? true : undefined}
              aria-describedby={validation ? "kg-search-validation" : undefined}
              onChange={(e) => {
                setInput(e.target.value);
                if (validation) setValidation(null);
              }}
            />
          </label>
          <button type="submit">Search</button>
        </form>
        {validation && (
          <div id="kg-search-validation" className="an-banner warn" role="alert" data-testid="kg-search-validation">
            {validation}
          </div>
        )}
        {!searchedNumber && !validation && (
          <div className="an-empty">Search for a container number to see it in the Knowledge Graph.</div>
        )}
        {searching && <div className="an-empty">Searching…</div>}
        {searchError && (
          <div className="an-banner error" role="alert" data-testid="kg-search-error">
            {searchError}
          </div>
        )}
        {matches && matches.length === 0 && searchedNumber && (
          <div className="an-empty" data-testid="kg-search-empty">
            {`No container found for ${searchedNumber}`}
          </div>
        )}
        {matches && matches.length > 1 && (
          <div data-testid="kg-search-results">
            <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
              {matches.map((m) => (
                <li
                  key={m.key}
                  data-testid="kg-search-match"
                  style={{ display: "flex", gap: 10, alignItems: "center", padding: "4px 0" }}
                >
                  <span>
                    {`${text(m.container_number) || "Container (no number)"} · ${text(m.status) || "Status unknown"} · ${carrierVisitText(m)}`}
                  </span>
                  <button type="button" onClick={() => void loadNeighbourhood(m.key, 1, null, null)}>
                    Show neighbourhood
                  </button>
                </li>
              ))}
            </ul>
            {searchTruncated && (
              <div className="muted" role="status">
                More matches exist than are shown here.
              </div>
            )}
          </div>
        )}
      </section>

      {nbError && (
        <div className="an-banner error" role="alert" data-testid="kg-nb-error">
          {nbError}
        </div>
      )}
      {nbLoading && !nb && <div className="an-empty">Loading neighbourhood…</div>}

      {nb && (
        <section className="an-card" aria-label="Container neighbourhood">
          <div className="an-card-head">
            <h2>Neighbourhood</h2>
            <div className="an-controls" role="group" aria-label="Neighbourhood depth">
              {([1, 2] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  aria-pressed={nb.depth === d}
                  onClick={() => {
                    if (nb.depth !== d) void loadNeighbourhood(nb.key, d, null, null);
                  }}
                >
                  {`Depth ${d}`}
                </button>
              ))}
            </div>
          </div>
          {nb.truncated && (
            <div className="an-banner warn" role="status" data-testid="kg-nb-truncated">
              {`Showing ${nb.nodes.length} nodes, more available`}
            </div>
          )}
          {nb.edgesTruncated && (
            <div className="an-banner warn" role="status" data-testid="kg-nb-edges-truncated">
              Some links not shown
            </div>
          )}
          <div className="an-svg-wrap">
            <svg
              className="an-kg-svg"
              role="img"
              aria-label="Knowledge Graph neighbourhood"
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
              {nb.edges.map((edge, idx) => {
                const src = layout.positioned.get(edge.source);
                const tgt = layout.positioned.get(edge.target);
                if (!src || !tgt) return null;
                const touchesRoot = edge.source === nb.root || edge.target === nb.root;
                return (
                  <g key={`${edge.source}|${edge.type}|${edge.target}|${idx}`}>
                    <line
                      x1={src.x}
                      y1={src.y}
                      x2={tgt.x}
                      y2={tgt.y}
                      stroke={touchesRoot ? "#147d64" : "#b8c3bf"}
                      strokeWidth={touchesRoot ? 2.2 : 1.1}
                      opacity={touchesRoot ? 0.95 : 0.6}
                      markerEnd="url(#kg-arrow)"
                    />
                    {touchesRoot && (
                      <text
                        x={(src.x + tgt.x) / 2}
                        y={(src.y + tgt.y) / 2 - 4}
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
              {nb.nodes.map((node) => {
                const pos = layout.positioned.get(node.key);
                if (!pos) return null;
                const isRoot = node.key === nb.root;
                const name = kgNodeLabel(node);
                return (
                  <g key={node.key} transform={`translate(${pos.x}, ${pos.y})`}>
                    <circle
                      r={isRoot ? 16 : 12}
                      fill={LABEL_COLORS[node.label] ?? "#495452"}
                      stroke={isRoot ? "#18201f" : "#ffffff"}
                      strokeWidth={isRoot ? 3 : 1.5}
                    />
                    <text
                      y={26}
                      textAnchor="middle"
                      fontSize={10}
                      fontWeight={isRoot ? 700 : 500}
                      fill="#18201f"
                      data-testid="kg-node-label"
                    >
                      {name.length > 22 ? `${name.slice(0, 21)}…` : name}
                    </text>
                    <text y={3} textAnchor="middle" fontSize={8} fontWeight={700} fill="#fff">
                      {node.label.slice(0, 2).toUpperCase()}
                    </text>
                    <title>{`${node.label}: ${name}`}</title>
                  </g>
                );
              })}
            </svg>
          </div>
          {nb.nextCursor && (
            <div style={{ marginTop: 10 }}>
              <button
                type="button"
                disabled={nbLoading}
                onClick={() => void loadNeighbourhood(nb.key, nb.depth, nb.nextCursor, nb)}
              >
                Load more
              </button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

