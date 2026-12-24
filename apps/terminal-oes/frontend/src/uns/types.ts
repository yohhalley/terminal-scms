// Plan 1 UNS Explorer frontend types (aligned with apps/terminal-oes/uns_explorer/services.py).

export type UnsTopicKind = "scms" | "scms_legacy" | "sparkplug" | "sparkplug_host_state" | string;
export type UnsPolicy = "retained_expected" | "not_retained_expected" | "unknown";
export type UnsEpochStatus = "match" | "mismatch" | "pre_reset_unmarked" | "epoch_unknown" | "none";
export type UnsDecodeStatus = "ok" | "unknown_schema" | "undecodable" | "reset_clear" | null;

export interface UnsBrokerStatus {
  connected: boolean;
  stale: boolean;
  heartbeat_at: string | null;
  subscriber_started_at: string | null;
  retained_scan_at: string | null;
}

export interface UnsCheIdentity {
  tos_che_id: number;
  name: string;
  sparkplug_device_id: string;
}

export interface UnsSparkplugMetric {
  name?: string;
  alias?: number | string | null;
  datatype?: string | number | null;
  timestamp?: number | null;
  is_null?: boolean;
  value?: unknown;
  value_text?: string;
  value_encoding?: string;
}

export interface UnsSparkplugEntry {
  message_type?: string;
  received_at: string | null;
  seq?: number | null;
  timestamp?: number | null;
  metrics: UnsSparkplugMetric[];
}

export interface UnsSparkplugBlock {
  message_type: string;
  group_id: string;
  node_id: string;
  device_id: string;
  seq: number | null;
  timestamp: number | null;
  observed: boolean;
  online: boolean;
  last_birth: UnsSparkplugEntry | null;
  last_data: UnsSparkplugEntry | null;
  metrics: UnsSparkplugMetric[];
}

export interface UnsTopic {
  topic: string;
  kind: UnsTopicKind;
  retained: boolean;
  retained_checked_at: string | null;
  retained_payload: unknown;
  last_payload: unknown;
  last_qos: number | null;
  message_count: number;
  first_seen_at: string | null;
  last_seen_at: string | null;
  observed_before_restart: boolean;
  decode_status: UnsDecodeStatus;
  payload_truncated: boolean;
  payload_size: number | null;
  policy: UnsPolicy;
  policy_rule: string | null;
  reset_epoch: string | null;
  epoch_status: UnsEpochStatus;
  flags: string[];
  topic_truncated?: boolean;
  che: UnsCheIdentity | null;
  sparkplug: UnsSparkplugBlock | null;
}

export interface UnsSnapshot {
  generated_at: string;
  broker: UnsBrokerStatus;
  warming: boolean;
  current_reset_epoch: string | null;
  current_reset_epoch_since: string | null;
  truncated: boolean;
  truncated_counts: Record<string, number>;
  topics: UnsTopic[];
}

export interface UnsTopicMessage {
  received_at: string;
  qos: number;
  retain: boolean;
  payload: unknown;
  payload_size: number | null;
  payload_truncated: boolean;
  decode_status: UnsDecodeStatus;
  reset_epoch: string | null;
  observed_before_restart: boolean;
}

export interface UnsTopicMessagesResponse {
  topic: string;
  limit: number;
  ring_size: number;
  messages: UnsTopicMessage[];
}

export interface UnsExplorerConfig {
  snapshot_url: string;
  messages_url: string;
  interval_ms: number;
}

export type UnsQuickFilter =
  | "all"
  | "epoch_mismatch"
  | "pre_reset_unmarked"
  | "policy_violation"
  | "unclassified"
  | "undecodable"
  | "offline"
  | "not_observed";

export interface UnsFilters {
  search: string;
  prefix: string;
  retainedOnly: boolean;
  anomaliesOnly: boolean;
  resetEpoch: string;
  quick: UnsQuickFilter;
}

export function isTopicTruncated(topic: UnsTopic): boolean {
  return Boolean(topic.topic_truncated) || topic.flags.includes("topic_truncated");
}

export function isUnsSnapshot(payload: unknown): payload is UnsSnapshot {
  if (!payload || typeof payload !== "object") return false;
  const obj = payload as Record<string, unknown>;
  if (typeof obj.generated_at !== "string") return false;
  if (!obj.broker || typeof obj.broker !== "object") return false;
  const broker = obj.broker as Record<string, unknown>;
  if (typeof broker.connected !== "boolean" || typeof broker.stale !== "boolean") return false;
  if (typeof obj.warming !== "boolean") return false;
  if (typeof obj.truncated !== "boolean") return false;
  if (!Array.isArray(obj.topics)) return false;
  return true;
}
