import type { UnsDecodeStatus, UnsEpochStatus, UnsPolicy, UnsSparkplugMetric } from "./types";

export function formatIsoUtc(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC");
}

// Browser local time, in the same date-and-time layout as formatIsoUtc.
export function formatIsoLocal(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " "
    + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
}

function shortTimeZoneName(d: Date): string {
  const name = (locale?: string) =>
    new Intl.DateTimeFormat(locale, { timeZoneName: "short" })
      .formatToParts(d)
      .find((part) => part.type === "timeZoneName")?.value ?? "";
  const local = name();
  // Some browser locales show an offset (en-US: GMT+1). Prefer a named short label
  // such as CET or PST when another common locale provides one.
  if (local && !/^(GMT|UTC)[+-]/.test(local)) return local;
  for (const locale of ["en-GB", "en-US"]) {
    const candidate = name(locale);
    if (candidate && !/^(GMT|UTC)[+-]/.test(candidate)) return candidate;
  }
  return local;
}

export function formatIsoLocalWithZone(iso: string | null | undefined): string {
  const text = formatIsoLocal(iso);
  if (!iso || Number.isNaN(new Date(iso).getTime())) return text;
  const zone = shortTimeZoneName(new Date(iso));
  return zone ? text + " " + zone : text;
}

export function formatAge(iso: string | null | undefined, nowMs: number = Date.now()): string {
  if (!iso) return "never";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return "—";
  const diffSec = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (diffSec < 60) return diffSec + "s ago";
  const min = Math.floor(diffSec / 60);
  if (min < 60) return min + "m ago";
  const hr = Math.floor(min / 60);
  if (hr < 48) return hr + "h " + (min % 60) + "m ago";
  return Math.floor(hr / 24) + "d ago";
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KiB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MiB";
}

export function formatPayload(payload: unknown, pretty: boolean): string {
  if (payload === null || payload === undefined) return "null";
  if (typeof payload === "string") return payload;
  try {
    return pretty ? JSON.stringify(payload, null, 2) : JSON.stringify(payload);
  } catch {
    return String(payload);
  }
}

export function formatMetricName(metric: UnsSparkplugMetric): string {
  if (metric.name && metric.name.length > 0) return metric.name;
  if (metric.alias !== undefined && metric.alias !== null) return "(alias " + String(metric.alias) + ")";
  return "(unnamed)";
}

export function formatMetricValue(metric: UnsSparkplugMetric): string {
  if (metric.is_null) return "null";
  if (typeof metric.value_text === "string" && metric.value_text.length > 0) {
    return metric.value_text;
  }
  if (metric.value === null || metric.value === undefined) return "null";
  if (typeof metric.value === "object") {
    try {
      return JSON.stringify(metric.value);
    } catch {
      return String(metric.value);
    }
  }
  const suffix = metric.value_encoding ? " [" + metric.value_encoding + "]" : "";
  return String(metric.value) + suffix;
}

export function policyLabel(policy: UnsPolicy): string {
  switch (policy) {
    case "retained_expected":
      return "Retained expected";
    case "not_retained_expected":
      return "Not retained";
    case "unknown":
    default:
      return "Unclassified";
  }
}

export function policyTone(policy: UnsPolicy): "retained" | "transient" | "warn" {
  switch (policy) {
    case "retained_expected":
      return "retained";
    case "not_retained_expected":
      return "transient";
    case "unknown":
    default:
      return "warn";
  }
}

export function epochStatusLabel(status: UnsEpochStatus): string {
  switch (status) {
    case "match":
      return "Current epoch";
    case "mismatch":
      return "Epoch mismatch";
    case "pre_reset_unmarked":
      return "Pre-reset unmarked";
    case "epoch_unknown":
      return "Epoch unknown";
    case "none":
    default:
      return "None";
  }
}

export function decodeStatusLabel(status: UnsDecodeStatus): string {
  switch (status) {
    case "ok":
      return "Decoded";
    case "unknown_schema":
      return "Unknown schema";
    case "undecodable":
      return "Undecodable";
    case "reset_clear":
      return "Cleared (0-byte)";
    default:
      return "—";
  }
}

const FLAG_META: Record<string, { label: string; tone: "err" | "warn" | "info" }> = {
  policy_violation: { label: "Policy violation", tone: "err" },
  live_retain_violation: { label: "Live retain violation", tone: "err" },
  retained_unclassified: { label: "Retained unclassified", tone: "warn" },
  undecodable: { label: "Undecodable", tone: "err" },
  epoch_mismatch: { label: "Epoch mismatch", tone: "err" },
  pre_reset_unmarked: { label: "Pre-reset unmarked", tone: "warn" },
  payload_truncated: { label: "Payload truncated", tone: "warn" },
  not_observed: { label: "Not observed", tone: "warn" },
  topic_truncated: { label: "Topic truncated (>1024)", tone: "warn" },
};

export function flagMeta(flag: string): { label: string; tone: "err" | "warn" | "info" } {
  return FLAG_META[flag] || { label: flag, tone: "info" };
}
