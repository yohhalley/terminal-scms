import { describe, expect, it } from "vitest";
import {
  buildSnapshotUrl,
  buildTopicTree,
  collectGroupIds,
  DEFAULT_FILTERS,
  filterTopicsClientSide,
  findRelatedCheTopics,
  readFiltersFromSearch,
  writeFiltersToSearch,
} from "./tree";
import type { UnsTopic } from "./types";

function makeTopic(overrides: Partial<UnsTopic> & { topic: string }): UnsTopic {
  return {
    kind: "scms",
    retained: false,
    retained_checked_at: "2026-12-23T11:00:00Z",
    retained_payload: null,
    last_payload: { status: "OK" },
    last_qos: 1,
    message_count: 1,
    first_seen_at: "2026-12-23T10:55:00Z",
    last_seen_at: "2026-12-23T11:00:00Z",
    observed_before_restart: false,
    decode_status: "ok",
    payload_truncated: false,
    payload_size: 24,
    policy: "not_retained_expected",
    policy_rule: "scms.oes.equipment.state_changed",
    reset_epoch: "ep-1",
    epoch_status: "match",
    flags: [],
    che: null,
    sparkplug: null,
    ...overrides,
  };
}

describe("UNS tree & filters", () => {
  it("builds hierarchical tree across scms/v2, legacy scms/v1, and spBv1.0 roots with counts", () => {
    const topics: UnsTopic[] = [
      makeTopic({ topic: "scms/v2/demo/site1/oes/equipment/4/state-changed", retained: false }),
      makeTopic({ topic: "scms/v2/demo/site1/tos/orders/12/state", retained: true, policy: "retained_expected" }),
      makeTopic({ topic: "scms/v1/legacy/event", kind: "scms_legacy", policy: "unknown", flags: ["retained_unclassified"], retained: true }),
      makeTopic({ topic: "spBv1.0/STATE/TERMINAL-OES", kind: "sparkplug_host_state", retained: true, policy: "retained_expected" }),
    ];
    const tree = buildTopicTree(topics);
    expect(tree.map((n) => n.segment)).toEqual(["scms", "spBv1.0"]);
    expect(tree[0].topicCount).toBe(3);
    expect(tree[0].retainedCount).toBe(2);
    expect(tree[0].anomalyCount).toBe(1);
    expect(tree[0].children.map((n) => n.segment)).toEqual(["v1", "v2"]);
    expect(tree[1].topicCount).toBe(1);
    expect(tree[1].retainedCount).toBe(1);
    expect(collectGroupIds(tree)).toContain("scms/v2");
  });

  it("builds server-side snapshot URL with normalized filter params", () => {
    expect(buildSnapshotUrl("/uns/api/snapshot.json", DEFAULT_FILTERS)).toBe("/uns/api/snapshot.json");
    const url = buildSnapshotUrl("/uns/api/snapshot.json", {
      ...DEFAULT_FILTERS,
      prefix: "scms/v2/",
      retainedOnly: true,
      anomaliesOnly: true,
      resetEpoch: "ep-99",
    });
    expect(url).toBe("/uns/api/snapshot.json?prefix=scms%2Fv2%2F&retained_only=1&anomalies_only=1&reset_epoch=ep-99");
  });

  it("round-trips filters through URL search params", () => {
    const filters = {
      search: "QC-1",
      prefix: "spBv1.0/",
      retainedOnly: true,
      anomaliesOnly: false,
      resetEpoch: "ep-2",
      quick: "policy_violation" as const,
    };
    const qs = writeFiltersToSearch(filters);
    expect(readFiltersFromSearch(qs)).toEqual(filters);
  });

  it("filters client-side by search text and quick anomaly presets", () => {
    const topics = [
      makeTopic({ topic: "scms/v2/e/s/tos/orders/1/released", flags: ["policy_violation"], retained: true }),
      makeTopic({ topic: "scms/v2/e/s/custom/foo", policy: "unknown", flags: ["retained_unclassified"] }),
      makeTopic({ topic: "spBv1.0/g/DDATA/n/QC-1", che: { tos_che_id: 7, name: "QC-01", sparkplug_device_id: "QC-1" }, epoch_status: "pre_reset_unmarked", flags: ["pre_reset_unmarked"] }),
    ];
    expect(filterTopicsClientSide(topics, { ...DEFAULT_FILTERS, search: "QC-01", quick: "earlier_runs" })).toHaveLength(1);
    expect(filterTopicsClientSide(topics, { ...DEFAULT_FILTERS, quick: "policy_violation" })).toHaveLength(1);
    expect(filterTopicsClientSide(topics, { ...DEFAULT_FILTERS, quick: "unclassified" })).toHaveLength(1);
    expect(filterTopicsClientSide(topics, { ...DEFAULT_FILTERS, quick: "earlier_runs" }).map((t) => t.topic)).toEqual(["spBv1.0/g/DDATA/n/QC-1"]);
    expect(filterTopicsClientSide(topics, { ...DEFAULT_FILTERS, search: "QC-01" })).toHaveLength(0);
  });

  it("links Sparkplug CHE topics with scms/v2 equipment topics bidirectionally", () => {
    const spTopic = makeTopic({
      topic: "spBv1.0/SCMS/DDATA/SIM/QC-1",
      kind: "sparkplug",
      che: { tos_che_id: 4, name: "QC-01", sparkplug_device_id: "QC-1" },
    });
    const scmsTopic = makeTopic({
      topic: "scms/v2/demo/site1/oes/equipment/4/state-changed",
      kind: "scms",
    });
    const otherTopic = makeTopic({ topic: "scms/v2/demo/site1/oes/equipment/9/state-changed" });
    const all = [spTopic, scmsTopic, otherTopic];
    expect(findRelatedCheTopics(spTopic, all).map((t) => t.topic)).toEqual([scmsTopic.topic]);
    expect(findRelatedCheTopics(scmsTopic, all).map((t) => t.topic)).toEqual([spTopic.topic]);
  });
});
