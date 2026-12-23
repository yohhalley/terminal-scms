import { createRoot } from "react-dom/client";
import { UnsExplorerApp } from "./UnsExplorerApp";
import type { UnsExplorerConfig } from "./types";

function readConfig(): UnsExplorerConfig {
  const el = document.getElementById("uns-explorer-config");
  if (el && el.textContent) {
    try {
      const parsed = JSON.parse(el.textContent) as Partial<UnsExplorerConfig>;
      return {
        snapshot_url: parsed.snapshot_url || "/uns/api/snapshot.json",
        messages_url: parsed.messages_url || "/uns/api/topics/messages.json",
        interval_ms: typeof parsed.interval_ms === "number" ? parsed.interval_ms : 2000,
      };
    } catch {
      // fall through to defaults
    }
  }
  return {
    snapshot_url: "/uns/api/snapshot.json",
    messages_url: "/uns/api/topics/messages.json",
    interval_ms: 2000,
  };
}

function mount() {
  const rootEl = document.getElementById("uns-explorer-root");
  if (!rootEl) return;
  createRoot(rootEl).render(<UnsExplorerApp config={readConfig()} />);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mount, { once: true });
} else {
  mount();
}
