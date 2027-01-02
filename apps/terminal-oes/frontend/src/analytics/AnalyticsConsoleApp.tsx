import { useCallback, useEffect, useRef, useState } from "react";
import { AnalyticsKpiView } from "./AnalyticsKpiView";
import { buildQueryUrl, EtagJsonClient } from "./api";
import { currentRunEpoch, runStartedLabel } from "./format";
import { KnowledgeGraphView } from "./KnowledgeGraphView";
import type {
  AnalyticsConfig,
  AnalyticsTab,
  KgContainerCustodyResponse,
  KgContainerDelaysResponse,
  KgSubgraphResponse,
  KgSummaryResponse,
  KpisResponse,
  TimelineResponse,
  VisitsResponse,
} from "./types";
import { VisitTimelineView } from "./VisitTimelineView";

interface AnalyticsConsoleAppProps {
  config: AnalyticsConfig;
  fetchImpl?: typeof fetch;
}

interface ApiError {
  reason: string;
  message: string;
}

export function AnalyticsConsoleApp({ config, fetchImpl }: AnalyticsConsoleAppProps) {
  const clientRef = useRef<EtagJsonClient | null>(null);
  if (!clientRef.current) {
    clientRef.current = new EtagJsonClient(fetchImpl);
  }
  const client = clientRef.current;

  const [activeTab, setActiveTab] = useState<AnalyticsTab>(config.initialTab);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  const [selectedEpoch, setSelectedEpoch] = useState<string>("");
  const [selectedVisitId, setSelectedVisitId] = useState<number | null>(null);

  const [visits, setVisits] = useState<VisitsResponse | null>(null);
  const [visitsError, setVisitsError] = useState<ApiError | null>(null);

  const [kpis, setKpis] = useState<KpisResponse | null>(null);
  const [kpisLoading, setKpisLoading] = useState<boolean>(false);
  const [kpisError, setKpisError] = useState<ApiError | null>(null);

  const [timeline, setTimeline] = useState<TimelineResponse | null>(null);
  const [timelineLoading, setTimelineLoading] = useState<boolean>(false);
  const [timelineError, setTimelineError] = useState<ApiError | null>(null);

  const [kgSummary, setKgSummary] = useState<KgSummaryResponse | null>(null);
  const [kgSubgraph, setKgSubgraph] = useState<KgSubgraphResponse | null>(null);
  const [kgLoading, setKgLoading] = useState<boolean>(false);
  const [kgError, setKgError] = useState<ApiError | null>(null);

  const [scopeToVisit, setScopeToVisit] = useState<boolean>(true);
  const [includeExcluded, setIncludeExcluded] = useState<boolean>(false);
  const [selectedContainerId, setSelectedContainerId] = useState<number | null>(null);
  const [custody, setCustody] = useState<KgContainerCustodyResponse | null>(null);
  const [containerDelays, setContainerDelays] = useState<KgContainerDelaysResponse | null>(null);
  const [containerError, setContainerError] = useState<ApiError | null>(null);

  const activeAbortRef = useRef<AbortController | null>(null);

  const effectiveEpoch = selectedEpoch || visits?.reset_epoch || "";
  const currentEpoch = currentRunEpoch(visits, selectedEpoch);

  const applyVisitsData = useCallback((data: VisitsResponse) => {
    setVisitsError(null);
    setVisits(data);
    setSelectedVisitId((prev) => {
      if (prev !== null && data.visits.some((v) => v.carrier_visit_id === prev)) {
        return prev;
      }
      return data.visits[0]?.carrier_visit_id ?? null;
    });
  }, []);

  // Fetch visits list (also discovers reset_epoch & available epochs)
  const loadVisits = useCallback(
    async (signal: AbortSignal) => {
      const url = buildQueryUrl(config.urls.visits, {
        reset_epoch: selectedEpoch || undefined,
      });
      const res = await client.get<VisitsResponse>(url, signal);
      if (res.kind === "aborted" || signal.aborted) return;
      if (res.kind === "not_modified") {
        setVisitsError(null);
        if (res.data !== undefined) {
          applyVisitsData(res.data);
        }
        return;
      }
      if (res.kind === "error") {
        setVisitsError({ reason: res.reason, message: res.message });
        return;
      }
      applyVisitsData(res.data);
    },
    [applyVisitsData, client, config.urls.visits, selectedEpoch],
  );

  // Fetch KPIs for active visit
  const loadKpis = useCallback(
    async (signal: AbortSignal) => {
      if (selectedVisitId === null) {
        if (!signal.aborted) {
          setKpis(null);
          setKpisError(null);
          setKpisLoading(false);
        }
        return;
      }
      setKpisLoading(true);
      const url = buildQueryUrl(config.urls.kpis, {
        carrier_visit: selectedVisitId,
        reset_epoch: effectiveEpoch || undefined,
      });
      const res = await client.get<KpisResponse>(url, signal);
      if (res.kind === "aborted" || signal.aborted) return;
      setKpisLoading(false);
      if (res.kind === "not_modified") {
        setKpisError(null);
        if (res.data !== undefined) {
          setKpis(res.data);
        }
        return;
      }
      if (res.kind === "error") {
        setKpisError({ reason: res.reason, message: res.message });
        return;
      }
      setKpisError(null);
      setKpis(res.data);
    },
    [client, config.urls.kpis, selectedVisitId, effectiveEpoch],
  );

  // Fetch Visit Timeline
  const loadTimeline = useCallback(
    async (signal: AbortSignal) => {
      if (selectedVisitId === null) {
        if (!signal.aborted) {
          setTimeline(null);
          setTimelineError(null);
          setTimelineLoading(false);
        }
        return;
      }
      setTimelineLoading(true);
      const url = buildQueryUrl(`${config.urls.timelineBase}${selectedVisitId}/timeline.json`, {
        reset_epoch: effectiveEpoch || undefined,
      });
      const res = await client.get<TimelineResponse>(url, signal);
      if (res.kind === "aborted" || signal.aborted) return;
      setTimelineLoading(false);
      if (res.kind === "not_modified") {
        setTimelineError(null);
        if (res.data !== undefined) {
          setTimeline(res.data);
        }
        return;
      }
      if (res.kind === "error") {
        setTimelineError({ reason: res.reason, message: res.message });
        return;
      }
      setTimelineError(null);
      setTimeline(res.data);
    },
    [client, config.urls.timelineBase, selectedVisitId, effectiveEpoch],
  );

  // Fetch KG Summary + Subgraph
  const loadKg = useCallback(
    async (signal: AbortSignal) => {
      setKgLoading(true);
      const summaryUrl = buildQueryUrl(config.urls.kgSummary, {
        reset_epoch: effectiveEpoch || undefined,
      });
      const subgraphUrl = buildQueryUrl(config.urls.kgSubgraph, {
        reset_epoch: effectiveEpoch || undefined,
        carrier_visit: scopeToVisit && selectedVisitId !== null ? selectedVisitId : undefined,
        container: selectedContainerId ?? undefined,
        include_excluded: includeExcluded ? "true" : undefined,
      });

      const [sumRes, subRes] = await Promise.all([
        client.get<KgSummaryResponse>(summaryUrl, signal),
        client.get<KgSubgraphResponse>(subgraphUrl, signal),
      ]);
      if (sumRes.kind === "aborted" || subRes.kind === "aborted" || signal.aborted) return;
      setKgLoading(false);

      if (sumRes.kind === "error") {
        setKgError({ reason: sumRes.reason, message: sumRes.message });
        return;
      }
      if (subRes.kind === "error") {
        setKgError({ reason: subRes.reason, message: subRes.message });
        return;
      }

      setKgError(null);
      if (sumRes.kind === "ok") {
        setKgSummary(sumRes.data);
      } else if (sumRes.kind === "not_modified" && sumRes.data !== undefined) {
        setKgSummary(sumRes.data);
      }
      if (subRes.kind === "ok") {
        setKgSubgraph(subRes.data);
      } else if (subRes.kind === "not_modified" && subRes.data !== undefined) {
        setKgSubgraph(subRes.data);
      }
    },
    [
      client,
      config.urls.kgSummary,
      config.urls.kgSubgraph,
      effectiveEpoch,
      scopeToVisit,
      selectedVisitId,
      selectedContainerId,
      includeExcluded,
    ],
  );

  // Fetch KG Container Custody & Delays when a container is selected
  const loadKgContainer = useCallback(
    async (signal: AbortSignal) => {
      if (selectedContainerId === null) {
        if (!signal.aborted) {
          setCustody(null);
          setContainerDelays(null);
          setContainerError(null);
        }
        return;
      }
      const custodyUrl = buildQueryUrl(
        `${config.urls.kgContainersBase}${selectedContainerId}/custody.json`,
        { reset_epoch: effectiveEpoch || undefined },
      );
      const delaysUrl = buildQueryUrl(
        `${config.urls.kgContainersBase}${selectedContainerId}/delays.json`,
        {
          reset_epoch: effectiveEpoch || undefined,
          include_excluded: includeExcluded ? "true" : undefined,
        },
      );
      const [custRes, delRes] = await Promise.all([
        client.get<KgContainerCustodyResponse>(custodyUrl, signal),
        client.get<KgContainerDelaysResponse>(delaysUrl, signal),
      ]);
      if (custRes.kind === "aborted" || delRes.kind === "aborted" || signal.aborted) return;
      if (custRes.kind === "error") {
        setContainerError({ reason: custRes.reason, message: custRes.message });
        return;
      }
      if (delRes.kind === "error") {
        setContainerError({ reason: delRes.reason, message: delRes.message });
        return;
      }
      setContainerError(null);
      if (custRes.kind === "ok") {
        setCustody(custRes.data);
      } else if (custRes.kind === "not_modified" && custRes.data !== undefined) {
        setCustody(custRes.data);
      }
      if (delRes.kind === "ok") {
        setContainerDelays(delRes.data);
      } else if (delRes.kind === "not_modified" && delRes.data !== undefined) {
        setContainerDelays(delRes.data);
      }
    },
    [client, config.urls.kgContainersBase, selectedContainerId, effectiveEpoch, includeExcluded],
  );

  const runRefreshCycle = useCallback(
    async (signal: AbortSignal) => {
      await loadVisits(signal);
      if (signal.aborted) return;
      if (activeTab === "kpis") {
        await loadKpis(signal);
      } else if (activeTab === "timeline") {
        await loadTimeline(signal);
      } else {
        await Promise.all([loadKg(signal), loadKgContainer(signal)]);
      }
    },
    [activeTab, loadVisits, loadKpis, loadTimeline, loadKg, loadKgContainer],
  );

  // Trigger fetch whenever dependencies or manual refreshTick change
  useEffect(() => {
    activeAbortRef.current?.abort();
    const controller = new AbortController();
    activeAbortRef.current = controller;
    void runRefreshCycle(controller.signal);
    return () => {
      controller.abort();
    };
  }, [runRefreshCycle, refreshTick]);

  // Auto-refresh interval
  useEffect(() => {
    if (!autoRefresh || config.pollMs <= 0) return;
    const id = window.setInterval(() => {
      setRefreshTick((t) => t + 1);
    }, config.pollMs);
    return () => window.clearInterval(id);
  }, [autoRefresh, config.pollMs]);

  function handleManualRefresh() {
    // Ticking refreshTick re-runs the effect; effect cleanup aborts any in-flight request.
    setRefreshTick((t) => t + 1);
  }

  function handleInspectContainerInKg(containerVisitId: number) {
    setSelectedContainerId(containerVisitId);
    setActiveTab("kg");
  }

  return (
    <div className="an-shell">
      <div className="an-toolbar">
        <div className="an-title-group">
          <h1>Analytics &amp; Knowledge Graph</h1>
          <div className="an-subtitle">
            Read-only Historian KPIs (D-134 / D-140) &amp; Neo4j Knowledge Graph (D-133)
          </div>
        </div>

        <div className="an-tabs" role="tablist" aria-label="Analytics console views">
          <button
            type="button"
            role="tab"
            className="an-tab"
            aria-selected={activeTab === "kpis"}
            onClick={() => setActiveTab("kpis")}
          >
            Ops KPIs
          </button>
          <button
            type="button"
            role="tab"
            className="an-tab"
            aria-selected={activeTab === "timeline"}
            onClick={() => setActiveTab("timeline")}
          >
            Visit Timeline
          </button>
          <button
            type="button"
            role="tab"
            className="an-tab"
            aria-selected={activeTab === "kg"}
            onClick={() => setActiveTab("kg")}
          >
            Knowledge Graph
          </button>
        </div>

        <div className="an-controls">
          <label className="an-field">
            Run
            <select
              aria-label="Run"
              title={effectiveEpoch ? "Reset epoch: " + effectiveEpoch : undefined}
              value={selectedEpoch}
              onChange={(e) => setSelectedEpoch(e.target.value)}
            >
              <option value="" title={currentEpoch ? "Reset epoch: " + currentEpoch : undefined}>
                {currentEpoch ? runStartedLabel(visits, currentEpoch, currentEpoch) : "Current run"}
              </option>
              {(visits?.epochs ?? []).map((ep) => (
                <option key={ep} value={ep} title={"Reset epoch: " + ep}>
                  {runStartedLabel(visits, ep, currentEpoch)}
                </option>
              ))}
            </select>
          </label>

          <label className="an-field">
            Visit
            <select
              aria-label="Carrier visit"
              value={selectedVisitId ?? ""}
              onChange={(e) => {
                const parsed = Number.parseInt(e.target.value, 10);
                setSelectedVisitId(Number.isInteger(parsed) ? parsed : null);
              }}
            >
              {(visits?.visits ?? []).length === 0 ? (
                <option value="">No visits</option>
              ) : (
                (visits?.visits ?? []).map((v) => (
                  <option key={v.carrier_visit_id} value={v.carrier_visit_id}>
                    {`${v.label}${v.site_code ? ` (${v.site_code})` : ""}${v.last_status ? ` · ${v.last_status}` : ""}`}
                  </option>
                ))
              )}
            </select>
          </label>

          <label className="an-field" style={{ cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
            />
            Auto-refresh
          </label>

          <button type="button" onClick={handleManualRefresh}>
            Refresh
          </button>
        </div>
      </div>

      {visitsError && activeTab !== "kg" && (
        <div className="an-banner error" role="alert" data-testid="historian-unavailable-banner">
          <div>
            <strong>
              {visitsError.reason === "historian_unavailable"
                ? "Historian unavailable"
                : "Could not load visits"}
            </strong>
            <div>{visitsError.message}</div>
          </div>
        </div>
      )}

      {activeTab === "kpis" && (
        <AnalyticsKpiView
          kpis={kpis}
          loading={kpisLoading}
          error={kpisError}
          onInspectContainerInKg={handleInspectContainerInKg}
        />
      )}

      {activeTab === "timeline" && (
        <VisitTimelineView
          timeline={timeline}
          loading={timelineLoading}
          error={timelineError}
        />
      )}

      {activeTab === "kg" && (
        <KnowledgeGraphView
          summaryRunLabel={kgSummary ? runStartedLabel(visits, kgSummary.reset_epoch, currentEpoch) : undefined}
          summary={kgSummary}
          subgraph={kgSubgraph}
          custody={custody}
          containerDelays={containerDelays}
          loading={kgLoading}
          error={kgError}
          containerError={containerError}
          scopeToVisit={scopeToVisit}
          onToggleScopeToVisit={setScopeToVisit}
          includeExcluded={includeExcluded}
          onToggleIncludeExcluded={setIncludeExcluded}
          selectedContainerId={selectedContainerId}
          onSelectContainerId={setSelectedContainerId}
        />
      )}
    </div>
  );
}
