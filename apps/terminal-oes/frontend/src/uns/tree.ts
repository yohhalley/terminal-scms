import type { UnsFilters, UnsQuickFilter, UnsTopic } from "./types";

export const DEFAULT_FILTERS: UnsFilters = {
  search: "",
  prefix: "",
  retainedOnly: false,
  anomaliesOnly: false,
  resetEpoch: "",
  quick: "all",
};

const VALID_QUICK: Set<UnsQuickFilter> = new Set([
  "all",
  "epoch_mismatch",
  "pre_reset_unmarked",
  "policy_violation",
  "unclassified",
  "undecodable",
  "not_observed",
]);

export function readFiltersFromSearch(searchStr: string): UnsFilters {
  const params = new URLSearchParams(searchStr);
  const rawQuick = (params.get("quick") || "all") as UnsQuickFilter;
  return {
    search: params.get("q") || "",
    prefix: params.get("prefix") || "",
    retainedOnly: params.get("retained_only") === "1" || params.get("retained_only") === "true",
    anomaliesOnly: params.get("anomalies_only") === "1" || params.get("anomalies_only") === "true",
    resetEpoch: params.get("reset_epoch") || "",
    quick: VALID_QUICK.has(rawQuick) ? rawQuick : "all",
  };
}

export function writeFiltersToSearch(filters: UnsFilters): string {
  const params = new URLSearchParams();
  if (filters.search.trim()) params.set("q", filters.search.trim());
  if (filters.prefix.trim()) params.set("prefix", filters.prefix.trim());
  if (filters.retainedOnly) params.set("retained_only", "1");
  if (filters.anomaliesOnly) params.set("anomalies_only", "1");
  if (filters.resetEpoch.trim()) params.set("reset_epoch", filters.resetEpoch.trim());
  if (filters.quick !== "all") params.set("quick", filters.quick);
  const qs = params.toString();
  return qs ? "?" + qs : "";
}

export function buildSnapshotUrl(baseUrl: string, filters: UnsFilters): string {
  const params = new URLSearchParams();
  if (filters.prefix.trim()) params.set("prefix", filters.prefix.trim());
  if (filters.retainedOnly) params.set("retained_only", "1");
  if (filters.anomaliesOnly) params.set("anomalies_only", "1");
  if (filters.resetEpoch.trim()) params.set("reset_epoch", filters.resetEpoch.trim());
  const qs = params.toString();
  if (!qs) return baseUrl;
  return baseUrl.includes("?") ? baseUrl + "&" + qs : baseUrl + "?" + qs;
}

export function matchesQuickFilter(topic: UnsTopic, quick: UnsQuickFilter): boolean {
  switch (quick) {
    case "all":
      return true;
    case "epoch_mismatch":
      return topic.epoch_status === "mismatch" || topic.flags.includes("epoch_mismatch");
    case "pre_reset_unmarked":
      return topic.epoch_status === "pre_reset_unmarked" || topic.flags.includes("pre_reset_unmarked");
    case "policy_violation":
      return topic.flags.includes("policy_violation") || topic.flags.includes("live_retain_violation");
    case "unclassified":
      return topic.policy === "unknown" || topic.flags.includes("retained_unclassified");
    case "undecodable":
      return topic.decode_status === "undecodable" || topic.flags.includes("undecodable");
    case "not_observed":
      return (topic.sparkplug !== null && !topic.sparkplug.observed) || topic.flags.includes("not_observed");
  }
}

export function filterTopicsClientSide(topics: UnsTopic[], filters: UnsFilters): UnsTopic[] {
  const needle = filters.search.trim().toLowerCase();
  return topics.filter((t) => {
    if (!matchesQuickFilter(t, filters.quick)) return false;
    if (!needle) return true;
    if (t.topic.toLowerCase().includes(needle)) return true;
    if (t.policy_rule && t.policy_rule.toLowerCase().includes(needle)) return true;
    if (t.che && (t.che.name.toLowerCase().includes(needle) || t.che.sparkplug_device_id.toLowerCase().includes(needle))) {
      return true;
    }
    if (t.flags.some((f) => f.toLowerCase().includes(needle))) return true;
    return false;
  });
}

export interface TopicTreeNode {
  id: string;
  segment: string;
  depth: number;
  children: TopicTreeNode[];
  topic: UnsTopic | null;
  topicCount: number;
  retainedCount: number;
  anomalyCount: number;
}

export function buildTopicTree(topics: UnsTopic[]): TopicTreeNode[] {
  const rootMap = new Map<string, TopicTreeNode>();

  function getOrCreate(
    map: Map<string, TopicTreeNode>,
    id: string,
    segment: string,
    depth: number,
  ): TopicTreeNode {
    let node = map.get(id);
    if (!node) {
      node = {
        id,
        segment,
        depth,
        children: [],
        topic: null,
        topicCount: 0,
        retainedCount: 0,
        anomalyCount: 0,
      };
      map.set(id, node);
    }
    return node;
  }

  const childMaps = new WeakMap<TopicTreeNode, Map<string, TopicTreeNode>>();

  for (const topic of topics) {
    const segments = topic.topic.split("/");
    let currentMap = rootMap;
    let pathSoFar = "";
    const pathNodes: TopicTreeNode[] = [];

    for (let i = 0; i < segments.length; i++) {
      const seg = segments[i] || "(empty)";
      pathSoFar = i === 0 ? seg : pathSoFar + "/" + seg;
      const node = getOrCreate(currentMap, pathSoFar, seg, i);
      pathNodes.push(node);
      if (i < segments.length - 1) {
        let nextMap = childMaps.get(node);
        if (!nextMap) {
          nextMap = new Map();
          childMaps.set(node, nextMap);
        }
        currentMap = nextMap;
      } else {
        node.topic = topic;
      }
    }

    const isAnomaly = topic.flags.length > 0;
    for (const n of pathNodes) {
      n.topicCount += 1;
      if (topic.retained) n.retainedCount += 1;
      if (isAnomaly) n.anomalyCount += 1;
    }
  }

  function finalize(map: Map<string, TopicTreeNode>): TopicTreeNode[] {
    const nodes = Array.from(map.values()).sort((a, b) => a.segment.localeCompare(b.segment));
    for (const n of nodes) {
      const cMap = childMaps.get(n);
      if (cMap) {
        n.children = finalize(cMap);
      }
    }
    return nodes;
  }

  return finalize(rootMap);
}

export function collectGroupIds(nodes: TopicTreeNode[], out: string[] = []): string[] {
  for (const n of nodes) {
    if (n.children.length > 0) {
      out.push(n.id);
      collectGroupIds(n.children, out);
    }
  }
  return out;
}

const SCMS_EQUIP_RE = /\/oes\/equipment\/(\d+)\//;

export function findRelatedCheTopics(selected: UnsTopic, allTopics: UnsTopic[]): UnsTopic[] {
  const related: UnsTopic[] = [];
  if (selected.che) {
    const cheId = selected.che.tos_che_id;
    const token = "/oes/equipment/" + String(cheId) + "/";
    for (const t of allTopics) {
      if (t.topic === selected.topic) continue;
      if (t.topic.includes(token) || (t.che && t.che.tos_che_id === cheId)) {
        related.push(t);
      }
    }
    return related;
  }
  const match = SCMS_EQUIP_RE.exec(selected.topic);
  if (match) {
    const cheId = Number(match[1]);
    for (const t of allTopics) {
      if (t.topic === selected.topic) continue;
      if ((t.che && t.che.tos_che_id === cheId) || t.topic.includes("/oes/equipment/" + String(cheId) + "/")) {
        related.push(t);
      }
    }
  }
  return related;
}
