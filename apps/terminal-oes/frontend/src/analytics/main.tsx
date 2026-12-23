import { createRoot } from "react-dom/client";
import { AnalyticsConsoleApp } from "./AnalyticsConsoleApp";
import type { AnalyticsConfig } from "./types";

function readConfig(): AnalyticsConfig {
  const el = document.getElementById("analytics-console-config");
  if (!el || !el.textContent) {
    return {
      initialTab: "kpis",
      urls: {
        visits: "/analytics/api/visits.json",
        kpis: "/analytics/api/kpis.json",
        timelineBase: "/analytics/api/visits/",
        kgSummary: "/analytics/api/graph/summary.json",
        kgSubgraph: "/analytics/api/graph/subgraph.json",
        kgContainersBase: "/analytics/api/graph/containers/",
      },
      pollMs: 5000,
    };
  }
  return JSON.parse(el.textContent) as AnalyticsConfig;
}

function mount(): void {
  const rootEl = document.getElementById("analytics-console-root");
  if (!rootEl) return;
  const config = readConfig();
  createRoot(rootEl).render(<AnalyticsConsoleApp config={config} />);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mount, { once: true });
} else {
  mount();
}
