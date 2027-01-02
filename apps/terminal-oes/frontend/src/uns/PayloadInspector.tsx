import { useCallback, useEffect, useRef, useState } from "react";
import {
  decodeStatusLabel,
  epochStatusLabel,
  flagMeta,
  formatBytes,
  formatIsoUtc,
  formatMetricName,
  formatMetricValue,
  formatPayload,
  policyLabel,
  policyTone,
} from "./format";
import { findRelatedCheTopics, isEarlierRunTopic } from "./tree";
import {
  isTopicTruncated,
  type UnsSparkplugBlock,
  type UnsSparkplugMetric,
  type UnsTopic,
  type UnsTopicMessagesResponse,
} from "./types";

interface PayloadInspectorProps {
  topic: UnsTopic | null;
  allTopics: UnsTopic[];
  messagesUrl: string;
  subscriberStartedAt: string | null;
  fetchImpl: typeof fetch;
  onSelectTopic: (topicName: string) => void;
}

type MessagesState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "loaded"; data: UnsTopicMessagesResponse }
  | { status: "not-found" }
  | { status: "error"; message: string };

function MetricTable({ metrics, emptyText }: { metrics: UnsSparkplugMetric[]; emptyText: string }) {
  if (!metrics || metrics.length === 0) {
    return <p className="muted" style={{ margin: "4px 0" }}>{emptyText}</p>;
  }
  return (
    <table className="uns-table">
      <thead>
        <tr>
          <th>Metric</th>
          <th>Type</th>
          <th>Value</th>
        </tr>
      </thead>
      <tbody>
        {metrics.map((m, idx) => (
          <tr key={(m.name || "") + ":" + String(m.alias ?? idx)}>
            <td><code>{formatMetricName(m)}</code></td>
            <td>{m.datatype !== undefined && m.datatype !== null ? String(m.datatype) : "—"}</td>
            <td><code>{formatMetricValue(m)}</code></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function SparkplugBirthDataView({ sp }: { sp: UnsSparkplugBlock }) {
  const birthLabel = sp.last_birth?.message_type || (sp.device_id ? "DBIRTH" : "NBIRTH");
  const dataLabel = sp.last_data?.message_type || (sp.device_id ? "DDATA" : "NDATA");
  return (
    <section className="uns-card" aria-label="Sparkplug birth and data state" data-testid="sparkplug-panel">
      <div className="uns-card-head">
        <h3>Sparkplug B State</h3>
        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
          {!sp.observed ? (
            <span className="uns-badge uns-badge-warn" role="status">Not observed since subscriber start</span>
          ) : (
            <span className={"uns-badge " + (sp.online ? "uns-badge-retained" : "uns-badge-err")}>
              {sp.online ? "Online" : "Offline"}
            </span>
          )}
          <span className="uns-badge uns-badge-info">{sp.message_type}</span>
        </div>
      </div>
      {!sp.observed && (
        <div className="uns-banner uns-banner-warn" style={{ marginBottom: "10px", borderRadius: "3px" }} role="status">
          Not observed since subscriber start — no birth or data message has arrived yet. The explorer is read-only and never sends NCMD rebirth requests.
        </div>
      )}
      <div className="uns-kv-grid" style={{ marginBottom: "10px" }}>
        <div className="uns-kv"><span>Group</span><strong>{sp.group_id}</strong></div>
        <div className="uns-kv"><span>Node</span><strong>{sp.node_id}</strong></div>
        <div className="uns-kv"><span>Device</span><strong>{sp.device_id || "— (Node)"}</strong></div>
        <div className="uns-kv"><span>Seq</span><strong>{sp.seq !== null ? String(sp.seq) : "—"}</strong></div>
      </div>
      <div style={{ display: "grid", gap: "10px" }}>
        <div data-testid="sparkplug-birth-section">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "4px" }}>
            <strong>Last {birthLabel}</strong>
            <span className="muted" style={{ fontSize: "12px" }}>
              {sp.last_birth ? formatIsoUtc(sp.last_birth.received_at) : "No birth observed"}
            </span>
          </div>
          <MetricTable
            metrics={sp.last_birth?.metrics || []}
            emptyText={"No " + birthLabel + " metrics observed since subscriber start."}
          />
        </div>
        <div data-testid="sparkplug-data-section">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "4px" }}>
            <strong>Last {dataLabel}</strong>
            <span className="muted" style={{ fontSize: "12px" }}>
              {sp.last_data ? formatIsoUtc(sp.last_data.received_at) : "No data observed"}
            </span>
          </div>
          <MetricTable
            metrics={sp.last_data?.metrics || []}
            emptyText={"No " + dataLabel + " metrics observed since subscriber start."}
          />
        </div>
        {sp.metrics && sp.metrics.length > 0 && (
          <details>
            <summary>Merged current metrics ({sp.metrics.length})</summary>
            <div style={{ marginTop: "6px" }}>
              <MetricTable metrics={sp.metrics} emptyText="No merged metrics." />
            </div>
          </details>
        )}
      </div>
    </section>
  );
}

export function PayloadInspector({
  topic,
  allTopics,
  messagesUrl,
  subscriberStartedAt,
  fetchImpl,
  onSelectTopic,
}: PayloadInspectorProps) {
  const [prettyRetained, setPrettyRetained] = useState(true);
  const [prettyLast, setPrettyLast] = useState(true);
  const [messagesState, setMessagesState] = useState<MessagesState>({ status: "idle" });
  // One controller shared by the topic-change effect and the manual Refresh history
  // button: a re-click, a topic change or unmount aborts the in-flight history fetch
  // so a slow older answer can never overwrite the current topic's view (QA PR #188 m-2).
  const historyController = useRef<AbortController | null>(null);

  const loadMessages = useCallback(
    async (topicName: string, signal?: AbortSignal) => {
      setMessagesState({ status: "loading" });
      const sep = messagesUrl.includes("?") ? "&" : "?";
      const url = messagesUrl + sep + "topic=" + encodeURIComponent(topicName) + "&limit=20";
      try {
        const res = await fetchImpl(url, {
          credentials: "same-origin",
          cache: "no-store",
          redirect: "manual",
          headers: { Accept: "application/json" },
          signal,
        });
        if (signal?.aborted) return;
        if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400)) {
          setMessagesState({ status: "error", message: "Session expired — sign in again to load message history." });
          return;
        }
        if (res.status === 404) {
          setMessagesState({ status: "not-found" });
          return;
        }
        if (!res.ok) {
          setMessagesState({ status: "error", message: "Failed to load messages (HTTP " + res.status + ")." });
          return;
        }
        const data = (await res.json()) as UnsTopicMessagesResponse;
        if (signal?.aborted) return;
        setMessagesState({ status: "loaded", data });
      } catch {
        if (signal?.aborted) return;
        setMessagesState({ status: "error", message: "Network error loading message history." });
      }
    },
    [fetchImpl, messagesUrl],
  );

  const startHistoryLoad = useCallback(
    (topicName: string) => {
      historyController.current?.abort();
      const controller = new AbortController();
      historyController.current = controller;
      void loadMessages(topicName, controller.signal);
    },
    [loadMessages],
  );

  useEffect(() => {
    if (!topic) {
      historyController.current?.abort();
      historyController.current = null;
      setMessagesState({ status: "idle" });
      return;
    }
    startHistoryLoad(topic.topic);
    return () => {
      historyController.current?.abort();
    };
  }, [topic?.topic, startHistoryLoad]);

  if (!topic) {
    return (
      <section className="uns-inspector" aria-label="Topic inspector">
        <div className="uns-pane-head"><h2>Topic Inspector</h2></div>
        <div className="uns-empty">Select a topic from the tree to inspect its retained payload, last live message, Sparkplug state, and recent history.</div>
      </section>
    );
  }

  const truncatedTopic = isTopicTruncated(topic);
  const relatedCheTopics = findRelatedCheTopics(topic, allTopics);
  const pTone = policyTone(topic.policy);

  return (
    <section className="uns-inspector" aria-label="Topic inspector" data-testid="topic-inspector">
      <div className="uns-pane-head">
        <h2>Topic Inspector</h2>
        <span className="muted">{topic.kind}</span>
      </div>
      <div className="uns-inspector-body">
        <div>
          <h3 className="uns-topic-title">{topic.topic}</h3>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "8px" }}>
            <span className={"uns-badge " + (topic.retained ? "uns-badge-retained" : "uns-badge-transient")}>
              {topic.retained ? "Retained" : "Non-retained"}
            </span>
            <span className={"uns-badge uns-badge-" + pTone}>{policyLabel(topic.policy)}</span>
            {truncatedTopic && (
              <span className="uns-badge uns-badge-warn" data-testid="topic-truncated-badge">
                Topic truncated (&gt;1024 chars)
              </span>
            )}
            {isEarlierRunTopic(topic) && (
              <span className="uns-badge uns-badge-warn">Earlier run</span>
            )}
            {topic.flags.filter((f) => f !== "topic_truncated" && f !== "epoch_mismatch" && f !== "pre_reset_unmarked").map((flag) => {
              const meta = flagMeta(flag);
              return (
                <span key={flag} className={"uns-badge uns-badge-" + meta.tone}>
                  {meta.label}
                </span>
              );
            })}
          </div>
          {truncatedTopic && (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: "12px" }}>
              Broker topic exceeded 1024 characters and was truncated with a stable hash suffix by the UNS subscriber.
            </p>
          )}
        </div>

        <div className="uns-kv-grid">
          <div className="uns-kv"><span>Policy rule</span><strong>{topic.policy_rule || "unclassified"}</strong></div>
          <div className="uns-kv"><span>Last QoS</span><strong>{topic.last_qos !== null ? "QoS " + topic.last_qos : "—"}</strong></div>
          <div className="uns-kv"><span>Observed msgs</span><strong>{topic.message_count}</strong></div>
          <div className="uns-kv"><span>First seen</span><strong>{formatIsoUtc(topic.first_seen_at)}</strong></div>
          <div className="uns-kv"><span>Last seen</span><strong>{formatIsoUtc(topic.last_seen_at)}</strong></div>
          <div className="uns-kv"><span>Decode status</span><strong>{decodeStatusLabel(topic.decode_status)}</strong></div>
          <div className="uns-kv"><span>Payload size</span><strong>{formatBytes(topic.payload_size)}{topic.payload_truncated ? " (truncated)" : ""}</strong></div>
        </div>

        <details key={topic.topic} className="uns-inspector-technical" style={{ marginTop: 8 }}>
          <summary>Technical details</summary>
          <div className="uns-kv-grid" style={{ marginTop: 8 }}>
            <div className="uns-kv"><span>Reset epoch</span><strong>{topic.reset_epoch || "none"} ({epochStatusLabel(topic.epoch_status)})</strong></div>
          </div>
        </details>

        {(topic.che || relatedCheTopics.length > 0) && (
          <section className="uns-card" aria-label="CHE identity" data-testid="che-identity-panel">
            <div className="uns-card-head"><h3>CHE Identity</h3></div>
            {topic.che && (
              <div className="uns-kv-grid">
                <div className="uns-kv"><span>Name</span><strong>{topic.che.name}</strong></div>
                <div className="uns-kv"><span>TOS CHE ID</span><strong>{topic.che.tos_che_id}</strong></div>
                <div className="uns-kv"><span>Sparkplug device</span><strong>{topic.che.sparkplug_device_id || "—"}</strong></div>
              </div>
            )}
            {relatedCheTopics.length > 0 && (
              <div style={{ marginTop: topic.che ? "8px" : "0" }}>
                <span className="muted" style={{ fontSize: "12px" }}>Related CHE topics ({relatedCheTopics.length}):</span>
                <div className="uns-related-list">
                  {relatedCheTopics.map((rel) => (
                    <button
                      key={rel.topic}
                      type="button"
                      className="uns-related-btn"
                      onClick={() => onSelectTopic(rel.topic)}
                    >
                      {rel.topic}
                      {isEarlierRunTopic(rel) && <> <span className="uns-badge uns-badge-warn">Earlier run</span></>}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </section>
        )}

        {/* Retained Payload Pane (always separate from Last Message Pane) */}
        <section className="uns-card" aria-label="Retained payload" data-testid="retained-payload-pane">
          <div className="uns-card-head">
            <h3>Retained Payload</h3>
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <span className="muted" style={{ fontSize: "12px" }}>
                Checked: {formatIsoUtc(topic.retained_checked_at)}
              </span>
              {topic.retained && (
                <button type="button" onClick={() => setPrettyRetained((v) => !v)}>
                  {prettyRetained ? "Raw" : "Pretty"}
                </button>
              )}
            </div>
          </div>
          {topic.retained ? (
            <pre className="uns-pre">{formatPayload(topic.retained_payload, prettyRetained)}</pre>
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              Not retained as of {formatIsoUtc(topic.retained_checked_at)}.
            </p>
          )}
        </section>

        {/* Last Live Message Pane (always separate from Retained Payload Pane) */}
        <section className="uns-card" aria-label="Last observed message" data-testid="last-payload-pane">
          <div className="uns-card-head">
            <h3>Last Observed Message</h3>
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              {topic.observed_before_restart ? (
                <span className="uns-badge uns-badge-warn">Observed before restart</span>
              ) : subscriberStartedAt ? (
                <span className="muted" style={{ fontSize: "12px" }}>
                  Seen since {formatIsoUtc(subscriberStartedAt)}
                </span>
              ) : null}
              {topic.last_payload !== null && (
                <button type="button" onClick={() => setPrettyLast((v) => !v)}>
                  {prettyLast ? "Raw" : "Pretty"}
                </button>
              )}
            </div>
          </div>
          {topic.decode_status === "undecodable" && (
            <div className="uns-banner uns-banner-err" style={{ marginBottom: "8px", borderRadius: "3px" }} role="alert">
              Payload could not be decoded; showing preserved raw bytes (base64).
            </div>
          )}
          {topic.payload_truncated && (
            <div className="uns-banner uns-banner-warn" style={{ marginBottom: "8px", borderRadius: "3px" }} role="status">
              Payload exceeded the 64 KiB cap and was stored truncated ({formatBytes(topic.payload_size)} original).
            </div>
          )}
          {topic.last_payload !== null ? (
            <pre className="uns-pre">{formatPayload(topic.last_payload, prettyLast)}</pre>
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              No live message observed yet (retained-scan entry only or cleared).
            </p>
          )}
        </section>

        {topic.sparkplug && <SparkplugBirthDataView sp={topic.sparkplug} />}

        {/* Recent Messages Ring Buffer */}
        <section className="uns-card" aria-label="Recent messages" data-testid="recent-messages-panel">
          <div className="uns-card-head">
            <h3>Recent Messages (Ring Buffer)</h3>
            <button type="button" onClick={() => startHistoryLoad(topic.topic)}>
              Refresh history
            </button>
          </div>
          {messagesState.status === "loading" && <p className="muted" style={{ margin: 0 }}>Loading recent messages…</p>}
          {messagesState.status === "not-found" && (
            <p className="muted" style={{ margin: 0 }} role="status">
              No message history available for this topic (404 — not in ring buffer).
            </p>
          )}
          {messagesState.status === "error" && (
            <p className="danger" style={{ margin: 0 }} role="alert">{messagesState.message}</p>
          )}
          {messagesState.status === "loaded" && (
            messagesState.data.messages.length === 0 ? (
              <p className="muted" style={{ margin: 0 }}>Ring buffer is empty for this topic (0 messages).</p>
            ) : (
              <div>
                <p className="muted" style={{ margin: "0 0 8px", fontSize: "12px" }}>
                  Showing {messagesState.data.messages.length} of ring size {messagesState.data.ring_size} (newest first).
                </p>
                {messagesState.data.messages.map((msg, idx) => (
                  <div className="uns-msg-item" key={msg.received_at + "-" + idx}>
                    <div className="uns-msg-head">
                      <strong title={msg.reset_epoch ? "Reset epoch: " + msg.reset_epoch : undefined}>{formatIsoUtc(msg.received_at)}</strong>
                      <span className="uns-badge uns-badge-transient">QoS {msg.qos}</span>
                      {msg.retain && <span className="uns-badge uns-badge-retained">retain=1</span>}
                      {msg.observed_before_restart && <span className="uns-badge uns-badge-warn">before restart</span>}
                      {msg.decode_status === "undecodable" && <span className="uns-badge uns-badge-err">undecodable</span>}
                    </div>
                    <pre className="uns-pre" style={{ maxHeight: "140px" }}>{formatPayload(msg.payload, true)}</pre>
                  </div>
                ))}
              </div>
            )
          )}
        </section>
      </div>
    </section>
  );
}
