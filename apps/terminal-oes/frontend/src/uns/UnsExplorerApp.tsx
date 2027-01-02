import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPoller, type FailureReason, type Poller } from "../poller";
import { flagMeta, formatAge, formatIsoLocalWithZone, formatIsoUtc, policyLabel, policyTone } from "./format";
import { PayloadInspector } from "./PayloadInspector";
import {
  buildSnapshotUrl,
  buildTopicTree,
  collectGroupIds,
  DEFAULT_FILTERS,
  filterTopicsClientSide,
  isEarlierRunTopic,
  readFiltersFromSearch,
  writeFiltersToSearch,
  type TopicTreeNode,
} from "./tree";
import {
  isTopicTruncated,
  isUnsSnapshot,
  type UnsExplorerConfig,
  type UnsFilters,
  type UnsQuickFilter,
  type UnsSnapshot,
  type UnsTopic,
} from "./types";

export interface UnsExplorerAppProps {
  config: UnsExplorerConfig;
  fetchImpl?: typeof fetch;
  syncUrl?: boolean;
  initialSearch?: string;
}

type ConnectionError =
  | null
  | { kind: "broker_unavailable" }
  | { kind: "session_expired" }
  | { kind: "error"; message: string };

const QUICK_FILTERS: { id: UnsQuickFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "earlier_runs", label: "Earlier runs" },
  { id: "policy_violation", label: "Policy violations" },
  { id: "unclassified", label: "Unclassified" },
  { id: "undecodable", label: "Undecodable" },
  { id: "offline", label: "Offline / death" },
  { id: "not_observed", label: "Not observed" },
];

function TopicRow({
  topic,
  selected,
  depth,
  flat,
  nowMs,
  onSelect,
}: {
  topic: UnsTopic;
  selected: boolean;
  depth: number;
  flat: boolean;
  nowMs: number;
  onSelect: (topicName: string) => void;
}) {
  const truncatedTopic = isTopicTruncated(topic);
  const unobserved = topic.sparkplug !== null && !topic.sparkplug.observed;
  const pTone = policyTone(topic.policy);
  const displayName = flat ? topic.topic : topic.topic.split("/").pop() || topic.topic;
  const padLeft = flat ? 12 : 12 + depth * 14;

  return (
    <button
      type="button"
      className={"uns-topic-row" + (selected ? " selected" : "") + (unobserved ? " unobserved" : "")}
      style={{ paddingLeft: padLeft + "px" }}
      aria-pressed={selected}
      data-topic={topic.topic}
      onClick={() => onSelect(topic.topic)}
    >
      <div className="uns-topic-top">
        <span className="uns-topic-name">{displayName}</span>
        <span className={"uns-badge " + (topic.retained ? "uns-badge-retained" : "uns-badge-transient")}>
          {topic.retained ? "Retained" : "Transient"}
        </span>
        <span className={"uns-badge uns-badge-" + pTone}>{policyLabel(topic.policy)}</span>
        {truncatedTopic && (
          <span className="uns-badge uns-badge-warn" title="Topic exceeded 1024 characters and was truncated">
            Topic truncated
          </span>
        )}
        {topic.che && (
          <span className="uns-badge uns-badge-info" title={"CHE #" + topic.che.tos_che_id}>
            CHE: {topic.che.name}
          </span>
        )}
        {unobserved && (
          <span className="uns-badge uns-badge-warn">Not observed</span>
        )}
        {isEarlierRunTopic(topic) && (
          <span className="uns-badge uns-badge-warn">Earlier run</span>
        )}
        {topic.flags.filter((f) => f !== "topic_truncated" && f !== "not_observed" && f !== "epoch_mismatch" && f !== "pre_reset_unmarked").map((flag) => {
          const meta = flagMeta(flag);
          return (
            <span key={flag} className={"uns-badge uns-badge-" + meta.tone}>
              {meta.label}
            </span>
          );
        })}
      </div>
      <div className="uns-topic-meta">
        {!flat && <span>{topic.topic}</span>}
        <span>Msgs: {topic.message_count}</span>
        <span>Last seen: {formatAge(topic.last_seen_at, nowMs)}</span>
      </div>
    </button>
  );
}

function TreeBranch({
  node,
  collapsed,
  selectedTopic,
  nowMs,
  onToggle,
  onSelect,
}: {
  node: TopicTreeNode;
  collapsed: Set<string>;
  selectedTopic: string | null;
  nowMs: number;
  onToggle: (id: string) => void;
  onSelect: (topicName: string) => void;
}) {
  const hasChildren = node.children.length > 0;
  const isCollapsed = collapsed.has(node.id);

  return (
    <div>
      {hasChildren && (
        <button
          type="button"
          className="uns-group-row"
          style={{ paddingLeft: 10 + node.depth * 14 + "px" }}
          aria-expanded={!isCollapsed}
          onClick={() => onToggle(node.id)}
        >
          <span aria-hidden="true">{isCollapsed ? "▸" : "▾"}</span>
          <span>{node.segment}</span>
          <span className="uns-group-counts">
            <span>{node.topicCount}</span>
            {node.retainedCount > 0 && <span title="Retained topics">{node.retainedCount} ret</span>}
            {node.anomalyCount > 0 && <span className="danger" title="Flagged topics">{node.anomalyCount} flag</span>}
          </span>
        </button>
      )}
      {node.topic && (
        <TopicRow
          topic={node.topic}
          selected={selectedTopic === node.topic.topic}
          depth={node.depth}
          flat={false}
          nowMs={nowMs}
          onSelect={onSelect}
        />
      )}
      {hasChildren && !isCollapsed && node.children.map((child) => (
        <TreeBranch
          key={child.id}
          node={child}
          collapsed={collapsed}
          selectedTopic={selectedTopic}
          nowMs={nowMs}
          onToggle={onToggle}
          onSelect={onSelect}
        />
      ))}
    </div>
  );
}

// Stable default fetch (walkthrough finding 13, D-151). A default parameter of
// `window.fetch.bind(window)` created a new function on every render, so the
// inspector's history effect restarted and aborted on each snapshot refresh and
// "Recent messages" never left "Loading". This wrapper keeps one identity and
// still calls the current `window.fetch`.
const defaultFetch: typeof fetch = (input, init) => window.fetch(input, init);

export function UnsExplorerApp({
  config,
  fetchImpl = defaultFetch,
  syncUrl = true,
  initialSearch,
}: UnsExplorerAppProps) {
  const [filters, setFilters] = useState<UnsFilters>(() =>
    readFiltersFromSearch(initialSearch !== undefined ? initialSearch : window.location.search),
  );
  const [snapshot, setSnapshot] = useState<UnsSnapshot | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [paused, setPaused] = useState<boolean>(false);
  const [connError, setConnError] = useState<ConnectionError>(null);
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null);
  const [selectedTopicName, setSelectedTopicName] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"tree" | "flat">("tree");
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(() => filters.resetEpoch.trim() !== "");
  const pollerRef = useRef<Poller | null>(null);
  const [runFilterSync, setRunFilterSync] = useState<{ pending: boolean; seen: boolean; current: string | null }>(
    () => ({ pending: filters.resetEpoch.trim() !== "", seen: false, current: null }),
  );

  // Compare with the current run reported by the server, which is available even
  // when server-side filters return no topics.
  if (snapshot) {
    const current = snapshot.current_reset_epoch;
    const runChanged = runFilterSync.seen && runFilterSync.current !== current;
    if (!runFilterSync.seen || runChanged || runFilterSync.pending) {
      setRunFilterSync({ pending: false, seen: true, current });
      if (runFilterSync.pending || (runChanged && filters.resetEpoch.trim() !== "")) {
        const entered = filters.resetEpoch.trim();
        const quick = entered && entered !== current
          ? "earlier_runs"
          : filters.quick === "earlier_runs" ? "all" : filters.quick;
        if (quick !== filters.quick) setFilters((f) => ({ ...f, quick }));
      }
    }
  }

  // Sync filters to browser URL query string
  useEffect(() => {
    if (!syncUrl) return;
    const nextSearch = writeFiltersToSearch(filters);
    const nextUrl = window.location.pathname + nextSearch + window.location.hash;
    if (window.location.search !== nextSearch) {
      window.history.replaceState(null, "", nextUrl);
    }
  }, [filters, syncUrl]);

  const snapshotUrl = useMemo(
    () => buildSnapshotUrl(config.snapshot_url, filters),
    [config.snapshot_url, filters.prefix, filters.retainedOnly, filters.anomaliesOnly, filters.resetEpoch],
  );

  useEffect(() => {
    const poller = createPoller<UnsSnapshot>({
      url: snapshotUrl,
      fetch: fetchImpl,
      setTimeout: (fn, ms) => window.setTimeout(fn, ms),
      clearTimeout: (id) => window.clearTimeout(id as number),
      isHidden: () => document.hidden,
      intervalMs: config.interval_ms || 2000,
      validate: isUnsSnapshot,
      onPayload: (payload) => {
        setSnapshot(payload);
        setLoading(false);
        setConnError(null);
        setLastCheckedAt(new Date().toISOString());
      },
      onNotModified: () => {
        setLoading(false);
        // A 304 means the server answered normally again: clear any earlier error banner.
        setConnError(null);
        setLastCheckedAt(new Date().toISOString());
      },
      onFailure: (reason: FailureReason, status: number | null) => {
        setLoading(false);
        if (reason === "redirect") {
          setConnError({ kind: "session_expired" });
        } else if (reason === "http" && status === 503) {
          setSnapshot(null);
          setConnError({ kind: "broker_unavailable" });
        } else {
          const detail = status ? "HTTP " + status : reason;
          setConnError({ kind: "error", message: "Could not refresh UNS snapshot (" + detail + ")." });
        }
      },
    });
    pollerRef.current = poller;

    const onVis = () => poller.onVisibilityChange();
    document.addEventListener("visibilitychange", onVis);
    if (!paused) {
      void poller.start();
    }
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      poller.stop();
      if (pollerRef.current === poller) pollerRef.current = null;
    };
  }, [snapshotUrl, fetchImpl, config.interval_ms, paused]);

  const handleManualRefresh = useCallback(() => {
    const p = pollerRef.current;
    if (!p) return;
    if (paused) {
      // One-shot refresh while paused: start -> poll -> stop
      void p.start().finally(() => {
        if (pollerRef.current === p) p.stop();
      });
    } else {
      void p.poll();
    }
  }, [paused]);

  const allTopics = snapshot ? snapshot.topics : [];
  const visibleTopics = useMemo(() => filterTopicsClientSide(allTopics, filters), [allTopics, filters]);
  const treeNodes = useMemo(() => buildTopicTree(visibleTopics), [visibleTopics]);

  const foundTopic = useMemo(
    () => allTopics.find((t) => t.topic === selectedTopicName) || null,
    [allTopics, selectedTopicName],
  );

  const showEarlierRuns = filters.quick === "earlier_runs";
  // Search and anomaly filters keep the selection; only a change of run view clears it.
  const selectionOutOfView = foundTopic !== null && isEarlierRunTopic(foundTopic) !== showEarlierRuns;
  const selectedTopic = selectionOutOfView ? null : foundTopic;
  // Wait until any automatic run-view switch has been applied.
  const autoSwitching = snapshot !== null && (runFilterSync.pending || !runFilterSync.seen || runFilterSync.current !== snapshot.current_reset_epoch);
  if (selectionOutOfView && !autoSwitching) {
    setSelectedTopicName(null);
  }

  const selectRelatedTopic = (topicName: string) => {
    const target = allTopics.find((t) => t.topic === topicName);
    if (target && isEarlierRunTopic(target) !== showEarlierRuns) {
      setFilters((f) => ({ ...f, quick: isEarlierRunTopic(target) ? "earlier_runs" : "all" }));
    }
    setSelectedTopicName(topicName);
  };
  const counts = useMemo(() => {
    let total = 0;
    let retained = 0;
    let anomalies = 0;
    let earlierRuns = 0;
    for (const t of allTopics) {
      const earlier = isEarlierRunTopic(t);
      if (earlier) earlierRuns += 1;
      if (earlier !== showEarlierRuns) continue;
      total += 1;
      if (t.retained) retained += 1;
      if (t.flags.length > 0) anomalies += 1;
    }
    return { total, retained, anomalies, earlierRuns };
  }, [allTopics, showEarlierRuns]);

  const hasActiveFilters =
    filters.search.trim() !== "" ||
    filters.prefix.trim() !== "" ||
    filters.retainedOnly ||
    filters.anomaliesOnly ||
    filters.resetEpoch.trim() !== "" ||
    filters.quick !== "all";

  const toggleGroup = useCallback((id: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const expandAll = useCallback(() => setCollapsed(new Set()), []);
  const collapseAll = useCallback(() => setCollapsed(new Set(collectGroupIds(treeNodes))), [treeNodes]);

  const isStale = Boolean(snapshot && snapshot.broker.stale);
  const nowMs = snapshot ? Date.parse(snapshot.generated_at) || Date.now() : Date.now();

  return (
    <div className="uns-shell">
      <section className="uns-header" aria-label="UNS Explorer status">
        <h1>UNS Explorer</h1>
        <span className="uns-readonly-pill">Read-only</span>
        {snapshot && (
          <span className={"uns-badge " + (snapshot.broker.connected && !snapshot.broker.stale ? "uns-badge-retained" : "uns-badge-warn")}>
            {snapshot.broker.connected && !snapshot.broker.stale ? "Broker connected" : "Broker stale"}
          </span>
        )}
        {paused && (
          <span className="uns-badge uns-badge-info">Paused</span>
        )}
        <div className="uns-meta-strip">
          {snapshot && (
            <span
              data-testid="current-run-started"
              title={snapshot.current_reset_epoch ? "Reset epoch: " + snapshot.current_reset_epoch : undefined}
            >
              {snapshot.current_reset_epoch_since
                ? "Run started " + formatIsoLocalWithZone(snapshot.current_reset_epoch_since)
                : snapshot.current_reset_epoch ? "Run start time unavailable" : "No run recorded"}
            </span>
          )}
          <span>Topics: <strong>{counts.total}</strong> ({counts.retained} retained, {counts.anomalies} flagged)</span>
          <span>Snapshot: <strong>{formatIsoUtc(snapshot?.generated_at || lastCheckedAt)}</strong></span>
          <div className="uns-controls">
            <button type="button" onClick={() => setPaused((p) => !p)}>
              {paused ? "Resume" : "Pause"}
            </button>
            <button type="button" onClick={handleManualRefresh}>Refresh</button>
          </div>
        </div>
      </section>

      {/* BrokerStatusBanner */}
      {connError?.kind === "session_expired" && (
        <div className="uns-banner uns-banner-err" role="alert" data-testid="session-expired-banner">
          Session expired — your OES login is no longer active. Sign in again to resume live UNS updates.
        </div>
      )}
      {connError?.kind === "broker_unavailable" && (
        <div className="uns-banner uns-banner-err" role="alert" data-testid="broker-offline-banner">
          Broker unavailable (503) — the UNS subscriber is offline and no cached topics exist yet.
        </div>
      )}
      {connError?.kind === "error" && (
        <div className="uns-banner uns-banner-err" role="alert">
          {connError.message}
        </div>
      )}
      {snapshot?.warming && (
        <div className="uns-banner uns-banner-info" role="status" data-testid="warming-banner">
          Warming up — waiting for the first cold retained scan to finish before retain flags are authoritative.
        </div>
      )}
      {isStale && snapshot && (
        <div className="uns-banner uns-banner-warn" role="alert" data-testid="stale-banner">
          Broker disconnected / stale cache — showing last observed topics (last heartbeat: {formatIsoUtc(snapshot.broker.heartbeat_at)}).
        </div>
      )}
      {snapshot?.truncated && (
        <div className="uns-banner uns-banner-warn" role="status" data-testid="truncated-banner">
          Cache cap reached — some data was truncated or evicted:
          {Object.entries(snapshot.truncated_counts)
            .filter(([, n]) => n > 0)
            .map(([k, n]) => " " + k + "=" + n)
            .join(",")}
        </div>
      )}

      {/* FilterBar */}
      <section className="uns-filters" aria-label="UNS topic filters">
        <div className="uns-filter-row">
          <div className="uns-filter-field">
            <label htmlFor="uns-search">Search topics / CHE / flags</label>
            <input
              id="uns-search"
              type="search"
              placeholder="e.g. orders, QC-1, violation"
              value={filters.search}
              onChange={(e) => setFilters((f) => ({ ...f, search: e.target.value }))}
            />
          </div>
          <div className="uns-filter-field">
            <label htmlFor="uns-prefix">Topic prefix (server)</label>
            <input
              id="uns-prefix"
              type="text"
              placeholder="e.g. scms/v2/ or spBv1.0/"
              value={filters.prefix}
              onChange={(e) => setFilters((f) => ({ ...f, prefix: e.target.value }))}
            />
          </div>
          <label className="uns-check">
            <input
              type="checkbox"
              checked={filters.retainedOnly}
              onChange={(e) => setFilters((f) => ({ ...f, retainedOnly: e.target.checked }))}
            />
            Retained only
          </label>
          <label className="uns-check">
            <input
              type="checkbox"
              checked={filters.anomaliesOnly}
              onChange={(e) => setFilters((f) => ({ ...f, anomaliesOnly: e.target.checked }))}
            />
            Anomalies only
          </label>
          {hasActiveFilters && (
            <button type="button" onClick={() => {
              setFilters(DEFAULT_FILTERS);
              setRunFilterSync((s) => ({ ...s, pending: false }));
            }}>
              Clear filters
            </button>
          )}
        </div>
        <div className="uns-presets" role="group" aria-label="Quick anomaly filters">
          {QUICK_FILTERS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className="uns-pill-btn"
              aria-pressed={filters.quick === preset.id}
              onClick={() => setFilters((f) => ({
                ...f,
                quick: preset.id === "earlier_runs" && f.quick === "earlier_runs" ? "all" : preset.id,
              }))}
            >
              {preset.id === "earlier_runs" ? "Earlier runs (" + counts.earlierRuns + ")" : preset.label}
            </button>
          ))}
        </div>
        <details className="uns-advanced-filters" style={{ marginTop: 8 }} open={advancedOpen} onToggle={(e) => setAdvancedOpen(e.currentTarget.open)}>
          <summary>Advanced options</summary>
          <div className="uns-filter-field" style={{ marginTop: 8, maxWidth: 360 }}>
            <label htmlFor="uns-epoch">Reset epoch (server)</label>
            <input
              id="uns-epoch"
              type="text"
              placeholder="exact reset_epoch"
              value={filters.resetEpoch}
              onChange={(e) => {
                const resetEpoch = e.target.value;
                setFilters((f) => {
                  if (!resetEpoch.trim()) {
                    return { ...f, resetEpoch, quick: f.quick === "earlier_runs" ? "all" : f.quick };
                  }
                  return { ...f, resetEpoch };
                });
                setRunFilterSync((s) => ({ ...s, pending: resetEpoch.trim() !== "" }));
              }}
            />
          </div>
        </details>
      </section>

      {/* Workspace: TopicTree + PayloadInspector */}
      <div className={"uns-workspace" + (isStale ? " uns-stale" : "")} data-testid="uns-workspace">
        <section className="uns-tree-pane" aria-label="Topic tree">
          <div className="uns-pane-head">
            <h2>Topics ({visibleTopics.length}{visibleTopics.length !== counts.total ? " / " + counts.total : ""})</h2>
            <div className="uns-pane-actions">
              <button
                type="button"
                aria-pressed={viewMode === "tree"}
                onClick={() => setViewMode("tree")}
              >
                Tree
              </button>
              <button
                type="button"
                aria-pressed={viewMode === "flat"}
                onClick={() => setViewMode("flat")}
              >
                Flat
              </button>
              {viewMode === "tree" && (
                <>
                  <button type="button" onClick={expandAll}>Expand all</button>
                  <button type="button" onClick={collapseAll}>Collapse all</button>
                </>
              )}
            </div>
          </div>
          <div className="uns-tree-list" data-testid="topic-tree-list">
            {loading && !snapshot && !connError ? (
              <div className="uns-empty">Loading UNS topics…</div>
            ) : connError?.kind === "broker_unavailable" ? (
              <div className="uns-empty">Broker offline and no cached topics are available.</div>
            ) : visibleTopics.length === 0 ? (
              <div className="uns-empty">
                {allTopics.length === 0
                  ? "No topics observed on the broker yet."
                  : "No topics match the current filters."}
              </div>
            ) : viewMode === "flat" ? (
              visibleTopics.map((topic) => (
                <TopicRow
                  key={topic.topic}
                  topic={topic}
                  selected={selectedTopicName === topic.topic}
                  depth={0}
                  flat={true}
                  nowMs={nowMs}
                  onSelect={setSelectedTopicName}
                />
              ))
            ) : (
              treeNodes.map((node) => (
                <TreeBranch
                  key={node.id}
                  node={node}
                  collapsed={collapsed}
                  selectedTopic={selectedTopicName}
                  nowMs={nowMs}
                  onToggle={toggleGroup}
                  onSelect={setSelectedTopicName}
                />
              ))
            )}
          </div>
        </section>

        <PayloadInspector
          topic={selectedTopic}
          allTopics={allTopics}
          messagesUrl={config.messages_url}
          subscriberStartedAt={snapshot?.broker.subscriber_started_at || null}
          fetchImpl={fetchImpl}
          onSelectTopic={selectRelatedTopic}
        />
      </div>
    </div>
  );
}
