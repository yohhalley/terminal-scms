import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalyticsConsoleApp } from "./AnalyticsConsoleApp";
import type { AnalyticsConfig } from "./types";

// Knowledge Graph search-first screen (demo feedback, PR D).
// Fixtures follow Archer's #245 search proxy (5c1e911) and the neighbourhood contract.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const CONFIG: AnalyticsConfig = {
  initialTab: "kg",
  urls: {
    visits: "/analytics/api/visits.json",
    kpis: "/analytics/api/kpis.json",
    timelineBase: "/analytics/api/visits/",
    kgSummary: "/analytics/api/graph/summary.json",
    kgSubgraph: "/analytics/api/graph/subgraph.json",
    kgContainersBase: "/analytics/api/graph/containers/",
  },
  pollMs: 60000,
};

const NUM = "QZXU1234568";

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}

type Handler = (url: string) => Response | Promise<Response>;

function makeFetch(handler: Handler) {
  const calls: string[] = [];
  const impl = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    calls.push(url);
    if (url.includes("/analytics/api/visits.json")) {
      return json({ reset_epoch: "E1", available_epochs: ["E1"], visits: [] });
    }
    if (url.includes("/graph/summary.json")) {
      return json({
        reset_epoch: "E1",
        node_count: 5,
        edge_count: 4,
        counts: {},
        real_delay_count: 0,
        excluded_delay_count: 0,
        total_real_delay_ms: 0,
        top_causes: [],
      });
    }
    if (url.includes("/graph/subgraph.json")) {
      return json({ reset_epoch: "E1", nodes: [], edges: [], truncated: false, max_nodes: 100, max_edges: 200 });
    }
    return handler(url);
  });
  return { impl: impl as unknown as typeof fetch, calls };
}

function match(cid: number, carrier: number | null, status: string, number = NUM) {
  return {
    key: `E1:container:${cid}`,
    container_number: number,
    container_visit_ids: [cid],
    carrier_visit_ids: carrier === null ? [] : [carrier],
    status,
  };
}

function searchResponse(matches: unknown[], truncated = false, query = NUM) {
  return json({ reset_epoch: "E1", query, truncated, matches });
}

const LIMITS = { max_nodes: 50, max_depth: 2, max_edges: 300, hard_max_nodes: 150 };

function containerNode(cid: number, number: string | undefined, status = "InYard") {
  const node: Record<string, unknown> = {
    key: `E1:container:${cid}`,
    label: "Container",
    reset_epoch: "E1",
    container_visit_id: cid,
    carrier_visit_id: 7,
    status,
  };
  if (number !== undefined) node.container_number = number;
  return node;
}

function page1(extra: Record<string, unknown> = {}) {
  return {
    reset_epoch: "E1",
    root: "E1:container:123",
    depth: 1,
    nodes: [
      containerNode(123, NUM),
      { key: "E1:che:2", label: "CHE", reset_epoch: "E1", che_id: 2, che_name: "TT01" },
      { key: "E1:visit:7", label: "Visit", reset_epoch: "E1", carrier_visit_id: 7, visit_code: "V007" },
    ],
    edges: [
      { source: "E1:container:123", target: "E1:che:2", type: "OWNED_BY" },
      { source: "E1:container:123", target: "E1:visit:7", type: "ARRIVES_ON" },
    ],
    truncated: false,
    edges_truncated: false,
    next_cursor: null,
    limits: LIMITS,
    ...extra,
  };
}

function renderKg(handler: Handler) {
  const f = makeFetch(handler);
  render(<AnalyticsConsoleApp config={CONFIG} fetchImpl={f.impl} />);
  return f;
}

async function searchBox(): Promise<HTMLInputElement> {
  return (await screen.findByLabelText("Container number")) as HTMLInputElement;
}

async function submitSearch(value: string) {
  const input = await searchBox();
  fireEvent.change(input, { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
}

function graphCalls(calls: string[]) {
  return calls.filter((u) => u.includes("/analytics/api/graph/"));
}

describe("KG search-first — opening the page", () => {
  it("shows only the container-number search box and loads no graph on open", async () => {
    const f = renderKg(() => json({}, 500));
    await searchBox();
    await new Promise((r) => setTimeout(r, 50));
    expect(f.calls.some((u) => u.includes("/graph/subgraph.json"))).toBe(false);
    expect(f.calls.some((u) => u.includes("/graph/summary.json"))).toBe(false);
    expect(graphCalls(f.calls)).toEqual([]);
    expect(screen.queryByRole("region", { name: "Knowledge graph summary" })).toBeNull();
    expect(screen.queryByLabelText("Knowledge Graph subgraph visualization")).toBeNull();
    expect(screen.queryByLabelText(/container id/i)).toBeNull();
    expect(screen.queryByText(/Scope to selected visit/)).toBeNull();
  });
});

describe("KG search-first — input normalisation and validation", () => {
  it("normalises case and whitespace before searching", async () => {
    const f = renderKg((url) => {
      if (url.includes("/graph/search.json")) return searchResponse([match(123, 7, "InYard")]);
      if (url.includes("/graph/neighbourhood.json")) return json(page1());
      return json({}, 404);
    });
    await submitSearch("  qzxu 1234\u00a0568 ");
    await waitFor(() => {
      expect(f.calls.some((u) => u.includes("/graph/search.json"))).toBe(true);
    });
    const call = f.calls.find((u) => u.includes("/graph/search.json"))!;
    expect(new URL(call, "http://x").searchParams.get("container_number")).toBe(NUM);
  });

  it.each(["123", "E1:container:123", "QZXU123456", "QZXU12345678", "QZX12345678", "QZXU-1234568", ""])(
    "rejects %j with an inline message and does not call the API",
    async (bad) => {
      const f = renderKg(() => json({}, 500));
      await submitSearch(bad);
      const msg = await screen.findByTestId("kg-search-validation");
      expect(msg.textContent).toBe("Enter a container number: 4 letters followed by 7 digits, for example ABCU1234567.");
      expect(f.calls.some((u) => u.includes("/graph/search.json"))).toBe(false);
      expect(f.calls.some((u) => u.includes("/graph/neighbourhood.json"))).toBe(false);
    },
  );
});

describe("KG search-first — search results", () => {
  it("opens the neighbourhood automatically when there is exactly one match", async () => {
    const f = renderKg((url) => {
      if (url.includes("/graph/search.json")) return searchResponse([match(123, 7, "InYard")]);
      if (url.includes("/graph/neighbourhood.json")) return json(page1());
      return json({}, 404);
    });
    await submitSearch(NUM);
    await screen.findByLabelText("Knowledge Graph neighbourhood");
    const nb = f.calls.find((u) => u.includes("/graph/neighbourhood.json"))!;
    const params = new URL(nb, "http://x").searchParams;
    expect(params.get("node")).toBe("E1:container:123");
    expect(params.get("depth")).toBe("1");
    expect(params.has("max_nodes")).toBe(false);
    expect(params.has("cursor")).toBe(false);
  });

  it("lists several matches by container number, status and carrier visit, without internal ids", async () => {
    renderKg((url) => {
      if (url.includes("/graph/search.json")) {
        return searchResponse([match(2, null, "Discharged"), match(123, 7, "InYard")]);
      }
      return json({}, 404);
    });
    await submitSearch(NUM);
    const list = await screen.findByTestId("kg-search-results");
    const items = within(list).getAllByTestId("kg-search-match");
    expect(items).toHaveLength(2);
    expect(items[0].querySelector("span")?.textContent).toBe(`${NUM} · Discharged · Carrier visit unknown`);
    expect(items[1].querySelector("span")?.textContent).toBe(`${NUM} · InYard · Carrier visit name unavailable`);
    expect(list.textContent).not.toContain("E1:container");
    expect(screen.queryByLabelText("Knowledge Graph neighbourhood")).toBeNull();
  });

  it("opens the chosen match's neighbourhood from a multi-match list", async () => {
    const f = renderKg((url) => {
      if (url.includes("/graph/search.json")) {
        return searchResponse([match(2, null, "Discharged"), match(123, 7, "InYard")]);
      }
      if (url.includes("/graph/neighbourhood.json")) return json(page1());
      return json({}, 404);
    });
    await submitSearch(NUM);
    const list = await screen.findByTestId("kg-search-results");
    fireEvent.click(within(list).getAllByRole("button", { name: "Show neighbourhood" })[1]);
    await screen.findByLabelText("Knowledge Graph neighbourhood");
    const nb = f.calls.find((u) => u.includes("/graph/neighbourhood.json"))!;
    expect(new URL(nb, "http://x").searchParams.get("node")).toBe("E1:container:123");
  });

  it("shows 'No container found for <number>' when there are no matches", async () => {
    renderKg((url) => {
      if (url.includes("/graph/search.json")) return searchResponse([], false, "ABCD7654321");
      return json({}, 404);
    });
    await submitSearch("abcd7654321");
    const none = await screen.findByTestId("kg-search-empty");
    expect(none.textContent).toBe("No container found for ABCD7654321");
  });

  it("shows a friendly message when the Knowledge Graph is unavailable", async () => {
    renderKg((url) => {
      if (url.includes("/graph/search.json")) {
        return json({ error: "Knowledge graph is not available.", reason: "kg_unavailable" }, 503);
      }
      return json({}, 404);
    });
    await submitSearch(NUM);
    const err = await screen.findByTestId("kg-search-error");
    expect(err.textContent).toBe("The Knowledge Graph is unavailable right now. Try again later.");
  });
});

describe("KG search-first — neighbourhood", () => {
  async function openSingle(handler: Handler) {
    const f = renderKg((url) => {
      if (url.includes("/graph/search.json")) return searchResponse([match(123, 7, "InYard")]);
      return handler(url);
    });
    await submitSearch(NUM);
    await screen.findByLabelText("Knowledge Graph neighbourhood");
    return f;
  }

  it("labels nodes by name, shows 'Container (no number)' for containers without a number, and never shows internal ids", async () => {
    await openSingle((url) => {
      if (!url.includes("/graph/neighbourhood.json")) return json({}, 404);
      const p = page1();
      p.nodes.push(containerNode(456, ""));
      p.nodes.push(containerNode(789, undefined));
      p.nodes.push({ key: "E1:move:31", label: "Move", reset_epoch: "E1", leg_id: 31 });
      return json(p);
    });
    const graph = await screen.findByLabelText("Knowledge Graph neighbourhood");
    const labels = Array.from(graph.querySelectorAll("[data-testid='kg-node-label']")).map((el) => el.textContent);
    expect(labels).toContain(NUM);
    expect(labels).toContain("TT01");
    expect(labels).toContain("V007");
    expect(labels.filter((l) => l === "Container (no number)")).toHaveLength(2);
    expect(labels).toContain("Move");
    for (const l of labels) {
      expect(l).not.toMatch(/#|E1:|\b(456|789|31|123)\b/);
    }
    const view = screen.getByTestId("kg-search-view");
    expect(view.textContent).not.toMatch(/epoch/i);
    expect(view.textContent).not.toContain("E1:container");
  });

  it("offers depth 2 and requests it without sending max_nodes", async () => {
    const f = await openSingle((url) => {
      if (url.includes("/graph/neighbourhood.json")) return json(page1());
      return json({}, 404);
    });
    fireEvent.click(screen.getByRole("button", { name: "Depth 2" }));
    await waitFor(() => {
      const calls = f.calls.filter((u) => u.includes("/graph/neighbourhood.json"));
      expect(calls.some((u) => new URL(u, "http://x").searchParams.get("depth") === "2")).toBe(true);
    });
    for (const u of f.calls.filter((x) => x.includes("/graph/neighbourhood.json"))) {
      expect(new URL(u, "http://x").searchParams.has("max_nodes")).toBe(false);
    }
  });

  it("shows truncation notes and appends later pages through Load more", async () => {
    const f = await openSingle((url) => {
      if (!url.includes("/graph/neighbourhood.json")) return json({}, 404);
      const params = new URL(url, "http://x").searchParams;
      if (params.get("cursor") === "cur:2") {
        return json({
          ...page1(),
          nodes: [{ key: "E1:che:9", label: "CHE", reset_epoch: "E1", che_id: 9, che_name: "RTG02" }],
          edges: [{ source: "E1:container:123", target: "E1:che:9", type: "MOVED_BY" }],
          truncated: false,
          next_cursor: null,
        });
      }
      return json(page1({ truncated: true, edges_truncated: true, next_cursor: "cur:2" }));
    });
    const note = await screen.findByTestId("kg-nb-truncated");
    expect(note.textContent).toBe("Showing 3 nodes, more available");
    expect(screen.getByTestId("kg-nb-edges-truncated").textContent).toBe("Some links not shown");
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await screen.findByText("RTG02");
    const more = f.calls.filter((u) => u.includes("cursor="));
    expect(more).toHaveLength(1);
    expect(new URL(more[0], "http://x").searchParams.get("cursor")).toBe("cur:2");
    const graph = screen.getByLabelText("Knowledge Graph neighbourhood");
    const labels = Array.from(graph.querySelectorAll("[data-testid='kg-node-label']")).map((el) => el.textContent);
    expect(labels.filter((l) => l === NUM)).toHaveLength(1);
    expect(labels).toHaveLength(4);
    expect(screen.queryByTestId("kg-nb-truncated")).toBeNull();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it.each([
    [404, "node_not_found", "This container is no longer in the Knowledge Graph. Search again."],
    [400, "invalid_cursor", "Could not load more of this neighbourhood. Search again."],
    [400, "invalid_node", "Could not open this container's neighbourhood. Search again."],
    [503, "kg_unavailable", "The Knowledge Graph is unavailable right now. Try again later."],
  ])("shows a friendly message for %i %s", async (status, reason, text) => {
    renderKg((url) => {
      if (url.includes("/graph/search.json")) return searchResponse([match(123, 7, "InYard")]);
      if (url.includes("/graph/neighbourhood.json")) return json({ error: "Upstream.", reason }, status as number);
      return json({}, 404);
    });
    await submitSearch(NUM);
    const err = await screen.findByTestId("kg-nb-error");
    expect(err.textContent).toBe(text);
    expect(err.textContent).not.toMatch(/epoch/i);
  });
});
