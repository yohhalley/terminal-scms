"""Plan 1 UNS Explorer cache: writes (subscriber process) and reads (views).

Design v0.2 `376afa8` §3. Writers: `record_live_message`, `apply_retained_scan`,
`mark_subscriber_started`, `heartbeat`; only `run_uns_explorer_subscriber`
calls them. Readers: `build_snapshot`, `topic_messages`; gunicorn only reads.
Nothing here touches MQTT.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta, timezone as dt_timezone

from django.conf import settings
import logging

from django.db import DatabaseError, transaction
from django.db.models import Count, Max
from django.utils import timezone

from execution import sparkplug
from execution.models import EquipmentState, ScenarioResetEpoch

from .decoding import (
    MAX_SPARKPLUG_ID_CHARS,
    KIND_SPARKPLUG,
    Decoded,
    clean_epoch,
    raw_document,
    topic_key,
    STATUS_RESET_CLEAR,
    STATUS_UNDECODABLE,
    decode_message,
)
from .models import UnsExplorerState, UnsMessage, UnsSparkplugEntity, UnsTopic
from .policy import POLICY_NOT_RETAINED, POLICY_UNKNOWN, policy_for

logger = logging.getLogger(__name__)

__all__ = [
    "UnsExplorerState", "UnsMessage", "UnsSparkplugEntity", "UnsTopic",
    "apply_retained_scan", "build_snapshot", "explorer_state", "heartbeat",
    "mark_subscriber_started", "record_live_message", "topic_messages",
]

# Flags a topic can carry. `anomalies_only` keeps topics with any flag.
FLAG_POLICY_VIOLATION = "policy_violation"
FLAG_LIVE_RETAIN_VIOLATION = "live_retain_violation"
FLAG_RETAINED_UNCLASSIFIED = "retained_unclassified"
FLAG_UNDECODABLE = "undecodable"
FLAG_EPOCH_MISMATCH = "epoch_mismatch"
FLAG_PRE_RESET_UNMARKED = "pre_reset_unmarked"
FLAG_PAYLOAD_TRUNCATED = "payload_truncated"
FLAG_NOT_OBSERVED = "not_observed"
FLAG_TOPIC_TRUNCATED = "topic_truncated"

# Counters that set `truncated: true`. Ring-buffer drops are by design and are
# reported in `truncated_counts` as `ring_messages_dropped` only.
TRUNCATING_COUNTERS = ("topics_evicted", "topics_rejected", "payloads_truncated")


def iso(value):
    if value is None:
        return None
    return value.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Writer side (subscriber process only)
# ---------------------------------------------------------------------------


def explorer_state() -> UnsExplorerState:
    state, _ = UnsExplorerState.objects.get_or_create(pk=1)
    return state


def mark_subscriber_started(at=None):
    at = at or timezone.now()
    UnsExplorerState.objects.update_or_create(
        pk=1,
        defaults={"subscriber_started_at": at, "heartbeat_at": at, "connected": False, "truncated_counts": {}},
    )
    return at


def heartbeat(connected: bool, at=None):
    at = at or timezone.now()
    explorer_state()
    UnsExplorerState.objects.filter(pk=1).update(heartbeat_at=at, connected=bool(connected))


def _bump(counter: str, amount: int = 1):
    if amount <= 0:
        return
    with transaction.atomic():
        explorer_state()
        state = UnsExplorerState.objects.select_for_update().get(pk=1)
        counts = dict(state.truncated_counts or {})
        counts[counter] = int(counts.get(counter, 0)) + amount
        state.truncated_counts = counts
        state.save(update_fields=["truncated_counts"])


def _stored_flags(row: UnsTopic) -> list[str]:
    policy, _ = policy_for(row.topic)
    flags = []
    if row.retained and policy == POLICY_NOT_RETAINED:
        flags.append(FLAG_POLICY_VIOLATION)
    if row.last_retain_flag and policy == POLICY_NOT_RETAINED:
        flags.append(FLAG_LIVE_RETAIN_VIOLATION)
    if row.retained and policy == POLICY_UNKNOWN and row.topic.startswith(("scms/", "spBv1.0/")):
        flags.append(FLAG_RETAINED_UNCLASSIFIED)
    if getattr(row, "topic_truncated", False):
        flags.append(FLAG_TOPIC_TRUNCATED)
    if STATUS_UNDECODABLE in (row.last_decode_status, row.retained_decode_status if row.retained else ""):
        flags.append(FLAG_UNDECODABLE)
    return flags


def _make_room() -> bool:
    """Evict per §3.6: oldest non-retained, normal before flagged; never retained."""
    cap = int(settings.UNS_EXPLORER_MAX_TOPICS)
    if UnsTopic.objects.count() < cap:
        return True
    victim = UnsTopic.objects.filter(retained=False).order_by("anomaly", "last_seen_at", "id").first()
    if victim is None:
        return False
    victim.delete()
    _bump("topics_evicted")
    return True


def _metric_bdseq(document):
    for metric in (document or {}).get("metrics", []) if isinstance(document, dict) else []:
        if metric.get("name") == "bdSeq":
            return str(metric.get("value"))
    return ""


def _record_sparkplug(topic: str, decoded, received_at):
    try:
        parts = sparkplug.parse_topic(topic)
    except Exception:  # noqa: BLE001
        return
    if decoded.decode_status != "ok" or decoded.payload_truncated:
        return
    ids = (parts["group_id"], parts["node_id"], parts["device_id"])
    if any(len(value) > MAX_SPARKPLUG_ID_CHARS or "\x00" in value for value in ids):
        logger.warning("UNS Explorer: Sparkplug ids too long or with NUL; birth/data state not tracked.")
        return
    entity, _ = UnsSparkplugEntity.objects.get_or_create(
        group_id=parts["group_id"], node_id=parts["node_id"], device_id=parts["device_id"],
    )
    message_type = parts["message_type"]
    document = decoded.document
    entry = {
        "message_type": message_type,
        "received_at": iso(received_at),
        "seq": document.get("seq"),
        "timestamp": document.get("timestamp"),
        "metrics": document.get("metrics", []),
    }
    if message_type in ("NBIRTH", "DBIRTH"):
        entity.last_birth = entry
        entity.last_birth_at = received_at
        entity.birth_bdseq = _metric_bdseq(document)
        entity.online = True
    elif message_type == "NDEATH":
        bdseq = _metric_bdseq(document)
        if not bdseq or not entity.birth_bdseq or bdseq == entity.birth_bdseq:
            entity.online = False
        entity.last_death_at = received_at
    elif message_type == "DDEATH":
        entity.online = False
        entity.last_death_at = received_at
    elif message_type in ("NDATA", "DDATA"):
        entity.last_data = entry
        entity.last_data_at = received_at
    else:  # NCMD / DCMD are shown as topics only.
        return
    entity.save()


def _raw_fallback(decoded, payload: bytes):
    """Store a payload the DB refused as undecodable base64 (never dropped)."""
    document = raw_document(bytes(payload or b"")[: int(settings.UNS_EXPLORER_MAX_PAYLOAD_BYTES)])
    return Decoded(decoded.kind, STATUS_UNDECODABLE, document, decoded.payload_size,
                   decoded.payload_size > int(settings.UNS_EXPLORER_MAX_PAYLOAD_BYTES), None)


def _store_live(topic, key, topic_truncated, decoded, *, qos, retain, received_at):
    row = UnsTopic.objects.select_for_update().filter(topic=key).first()
    if row is None:
        if not _make_room():
            _bump("topics_rejected")
            return None
        row = UnsTopic(topic=key, kind=decoded.kind, first_seen_at=received_at)
    row.kind = decoded.kind
    row.topic_truncated = topic_truncated
    if row.first_seen_at is None:
        row.first_seen_at = received_at
    row.last_seen_at = received_at
    row.message_count += 1
    row.last_payload = decoded.document
    row.last_payload_size = decoded.payload_size
    row.last_payload_truncated = decoded.payload_truncated
    row.last_decode_status = decoded.decode_status
    row.last_reset_epoch = clean_epoch(decoded.reset_epoch)
    row.last_qos = qos
    row.last_retain_flag = bool(retain)
    row.anomaly = bool(_stored_flags(row))
    row.save()
    UnsMessage.objects.create(
        topic=row, received_at=received_at, qos=qos, retain=bool(retain),
        payload=decoded.document, payload_size=decoded.payload_size,
        payload_truncated=decoded.payload_truncated, decode_status=decoded.decode_status,
        reset_epoch=clean_epoch(decoded.reset_epoch),
    )
    ring = int(settings.UNS_EXPLORER_MESSAGES_PER_TOPIC)
    stale_ids = list(row.messages.order_by("-id").values_list("id", flat=True)[ring:])
    if stale_ids:
        UnsMessage.objects.filter(id__in=stale_ids).delete()
        _bump("ring_messages_dropped", len(stale_ids))
    if decoded.payload_truncated:
        _bump("payloads_truncated")
    if decoded.kind == KIND_SPARKPLUG and not topic_truncated:
        _record_sparkplug(topic, decoded, received_at)
    return row


def record_live_message(topic: str, payload: bytes, *, qos: int = 0, retain: bool = False, received_at=None):
    """Store one live delivery (ring buffer, last payload, Sparkplug state).

    QA M-2 on #185: each message is written in its own savepoint. If the DB
    still refuses it, it is stored again as undecodable base64 instead of
    being dropped, and later messages are unaffected.
    """
    received_at = received_at or timezone.now()
    key, topic_truncated = topic_key(topic)
    decoded = decode_message(topic, payload)
    try:
        with transaction.atomic():
            return _store_live(topic, key, topic_truncated, decoded, qos=qos, retain=retain, received_at=received_at)
    except DatabaseError:
        logger.warning("UNS Explorer: storing %r as undecodable after a DB error.", key[:200], exc_info=True)
    with transaction.atomic():
        return _store_live(topic, key, topic_truncated, _raw_fallback(decoded, payload),
                           qos=qos, retain=retain, received_at=received_at)


def _store_retained(key, topic_truncated, decoded, scanned_at):
    row = UnsTopic.objects.select_for_update().filter(topic=key).first()
    if row is None:
        _make_room()  # retained topics are never rejected
        row = UnsTopic(topic=key, kind=decoded.kind)
    if not row.retained or row.retained_payload != decoded.document:
        row.retained_since = scanned_at
    row.topic_truncated = topic_truncated
    row.retained = True
    row.retained_payload = decoded.document
    row.retained_payload_size = decoded.payload_size
    row.retained_payload_truncated = decoded.payload_truncated
    row.retained_decode_status = decoded.decode_status
    row.retained_reset_epoch = clean_epoch(decoded.reset_epoch)
    row.retained_checked_at = scanned_at
    row.anomaly = bool(_stored_flags(row))
    row.save()
    return row


def apply_retained_scan(messages: dict, *, scanned_at=None):
    """Replace the retained set with one *successful* cold scan's result (§3.2).

    `messages` maps topic -> (payload bytes, qos) for deliveries that arrived
    with retain=1 on the scan's fresh subscription. Zero-byte payloads are
    clears. Every topic missing from the scan becomes `retained: false`.
    Callers must not pass the result of a failed scan (QA M-1 on #185;
    `UnsExplorerSubscriber.collect_retained` raises `ScanFailed` instead).
    Each topic is written in its own savepoint (QA M-2): a topic the DB
    refuses is stored as undecodable base64, and if even that fails it keeps
    its previous retained state instead of rolling back the whole scan.
    """
    scanned_at = scanned_at or timezone.now()
    seen_ids = set()
    kept_keys = set()
    with transaction.atomic():
        for topic, (payload, _qos) in messages.items():
            if not payload:
                continue
            key, topic_truncated = topic_key(topic)
            decoded = decode_message(topic, payload)
            row = None
            for attempt in (decoded, None):
                try:
                    with transaction.atomic():
                        row = _store_retained(key, topic_truncated, attempt or _raw_fallback(decoded, payload), scanned_at)
                    break
                except DatabaseError:
                    logger.warning("UNS Explorer: retained topic %r refused by the DB.", key[:200], exc_info=True)
            if row is None:
                kept_keys.add(key)
                continue
            seen_ids.add(row.pk)
        stale = UnsTopic.objects.select_for_update().filter(retained=True).exclude(pk__in=seen_ids)
        if kept_keys:
            stale = stale.exclude(topic__in=kept_keys)
        for row in stale:
            row.retained = False
            row.retained_payload = None
            row.retained_payload_size = None
            row.retained_payload_truncated = False
            row.retained_decode_status = ""
            row.retained_reset_epoch = ""
            row.retained_since = None
            row.retained_checked_at = scanned_at
            row.anomaly = bool(_stored_flags(row))
            row.save()
        UnsTopic.objects.exclude(pk__in=seen_ids).update(retained_checked_at=scanned_at)
        explorer_state()
        UnsExplorerState.objects.filter(pk=1).update(last_retained_scan_at=scanned_at)
    return len(seen_ids)


# ---------------------------------------------------------------------------
# Reader side (gunicorn views; read-only)
# ---------------------------------------------------------------------------

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"", "0", "false", "no", "off"}


class FilterError(ValueError):
    pass


def _bool_param(params, name):
    raw = str(params.get(name, "")).strip().lower()
    if raw in TRUE_VALUES:
        return True
    if raw in FALSE_VALUES:
        return False
    raise FilterError(f"{name} must be one of 1/0, true/false, yes/no, on/off.")


def normalize_filters(params) -> dict:
    return {
        "prefix": str(params.get("prefix", "")).strip(),
        "retained_only": _bool_param(params, "retained_only"),
        "reset_epoch": str(params.get("reset_epoch", "")).strip(),
        "anomalies_only": _bool_param(params, "anomalies_only"),
    }


@dataclass
class Snapshot:
    status: int
    payload: dict | None
    etag: str | None


def _epoch():
    row = ScenarioResetEpoch.objects.order_by("-pk").first()
    if row is None or not row.epoch:
        return None, None
    return row.epoch, row.created_at


def _is_stale(state, now):
    if state is None or state.heartbeat_at is None:
        return True
    limit = timedelta(seconds=float(settings.UNS_EXPLORER_HEARTBEAT_STALE_SECONDS))
    return (not state.connected) or (now - state.heartbeat_at > limit)


def _truncated(counts):
    return any(int((counts or {}).get(key, 0)) > 0 for key in TRUNCATING_COUNTERS)


def _che_lookup():
    by_device, by_name = {}, {}
    for che in EquipmentState.objects.order_by("pk").values("tos_che_id", "name", "sparkplug_device_id"):
        identity = {"tos_che_id": che["tos_che_id"], "name": che["name"], "sparkplug_device_id": che["sparkplug_device_id"]}
        if che["sparkplug_device_id"]:
            by_device.setdefault(che["sparkplug_device_id"], identity)
        by_name.setdefault(che["name"], identity)
    return by_device, by_name


def _merge_metrics(birth, data):
    merged, order = {}, []
    for source in (birth, data):
        for metric in (source or {}).get("metrics", []):
            key = metric.get("name") or f"alias:{metric.get('alias')}"
            if key not in merged:
                order.append(key)
            merged[key] = metric
    return [merged[key] for key in order]


def _sparkplug_block(row, entities, started):
    try:
        parts = sparkplug.parse_topic(row.topic)
    except Exception:  # noqa: BLE001
        return None
    entity = entities.get((parts["group_id"], parts["node_id"], parts["device_id"]))
    node = entities.get((parts["group_id"], parts["node_id"], ""))
    document = row.last_payload if isinstance(row.last_payload, dict) and "metrics" in row.last_payload else {}
    observed = False
    online = False
    last_birth = last_data = None
    if entity is not None:
        times = [t for t in (entity.last_birth_at, entity.last_data_at, entity.last_death_at) if t is not None]
        observed = bool(started and any(t >= started for t in times))
        online = entity.online and (node.online if (node is not None and parts["device_id"]) else True)
        last_birth, last_data = entity.last_birth, entity.last_data
    elif row.last_seen_at and started and row.last_seen_at >= started:
        observed = True  # e.g. an NCMD/DCMD seen live
    return {
        "message_type": parts["message_type"],
        "group_id": parts["group_id"],
        "node_id": parts["node_id"],
        "device_id": parts["device_id"],
        "seq": document.get("seq"),
        "timestamp": document.get("timestamp"),
        "observed": observed,
        "online": online if observed else False,
        "last_birth": last_birth,
        "last_data": last_data,
        "metrics": _merge_metrics(last_birth, last_data),
    }


def _epoch_status(row, current, since):
    has_payload = (row.retained and row.retained_payload is not None) or row.last_payload is not None
    if not has_payload:
        return "none", None
    epoch = (row.retained_reset_epoch if row.retained else row.last_reset_epoch) or None
    if epoch:
        return ("match" if epoch == current else "mismatch"), epoch
    received = row.retained_since if row.retained else row.last_seen_at
    if since is not None and received is not None and received < since:
        return "pre_reset_unmarked", None
    return "epoch_unknown", None


def _topic_row(row, *, current, since, started, entities, ches):
    policy, rule = policy_for(row.topic)
    epoch_status, epoch = _epoch_status(row, current, since)
    flags = _stored_flags(row)
    if epoch_status == "mismatch":
        flags.append(FLAG_EPOCH_MISMATCH)
    if epoch_status == "pre_reset_unmarked":
        flags.append(FLAG_PRE_RESET_UNMARKED)
    use_last = row.last_payload is not None or not row.retained
    truncated = row.last_payload_truncated if use_last else row.retained_payload_truncated
    if truncated:
        flags.append(FLAG_PAYLOAD_TRUNCATED)
    sparkplug_block = _sparkplug_block(row, entities, started) if row.kind == KIND_SPARKPLUG else None
    if sparkplug_block is not None and not sparkplug_block["observed"]:
        flags.append(FLAG_NOT_OBSERVED)
    che = None
    if sparkplug_block and sparkplug_block["device_id"]:
        device = sparkplug_block["device_id"]
        che = ches[0].get(device) or ches[1].get(device)
    decode_status = row.last_decode_status if row.last_decode_status else row.retained_decode_status
    if not decode_status and row.last_payload is None and row.message_count:
        decode_status = STATUS_RESET_CLEAR
    return {
        "topic": row.topic,
        "kind": row.kind,
        "retained": row.retained,
        "retained_checked_at": iso(row.retained_checked_at),
        "retained_payload": row.retained_payload if row.retained else None,
        "last_payload": row.last_payload,
        "last_qos": row.last_qos,
        "message_count": row.message_count,
        "first_seen_at": iso(row.first_seen_at),
        "last_seen_at": iso(row.last_seen_at),
        "observed_before_restart": bool(started and row.last_seen_at and row.last_seen_at < started),
        "decode_status": decode_status or None,
        "payload_truncated": bool(truncated),
        "payload_size": row.last_payload_size if use_last else row.retained_payload_size,
        "policy": policy,
        "policy_rule": rule,
        "reset_epoch": epoch,
        "epoch_status": epoch_status,
        "flags": flags,
        "che": che,
        "sparkplug": sparkplug_block,
    }


def build_snapshot(params, *, now=None) -> Snapshot:
    """§3.5 / §3.7. Raises FilterError on a bad filter value."""
    now = now or timezone.now()
    filters = normalize_filters(params)
    state = UnsExplorerState.objects.filter(pk=1).first()
    stale = _is_stale(state, now)
    topics = UnsTopic.objects.all()
    if filters["prefix"]:
        topics = topics.filter(topic__startswith=filters["prefix"])
    if filters["retained_only"]:
        topics = topics.filter(retained=True)
    generation = UnsTopic.objects.aggregate(count=Count("id"), updated=Max("updated_at"), seen=Max("last_seen_at"))
    if stale and not generation["count"]:
        return Snapshot(503, {"reason": "broker_unavailable"}, None)
    current, since = _epoch()
    started = state.subscriber_started_at if state else None
    scan_at = state.last_retained_scan_at if state else None
    counts = dict(state.truncated_counts or {}) if state else {}
    warming = (not stale) and (scan_at is None or (started is not None and scan_at < started))
    etag_source = json.dumps([
        filters, iso(generation["updated"]), iso(generation["seen"]), generation["count"],
        iso(scan_at), current, iso(since), stale, iso(started), warming, counts,
    ], sort_keys=True)
    etag = '"uns-' + hashlib.sha256(etag_source.encode()).hexdigest()[:32] + '"'
    entities = {(e.group_id, e.node_id, e.device_id): e for e in UnsSparkplugEntity.objects.all()}
    ches = _che_lookup()
    rows = []
    for row in topics.order_by("topic"):
        data = _topic_row(row, current=current, since=since, started=started, entities=entities, ches=ches)
        if filters["reset_epoch"] and data["reset_epoch"] != filters["reset_epoch"]:
            continue
        if filters["anomalies_only"] and not data["flags"]:
            continue
        rows.append(data)
    payload = {
        "generated_at": iso(now),
        "broker": {
            "connected": bool(state and state.connected and not stale),
            "stale": stale,
            "heartbeat_at": iso(state.heartbeat_at) if state else None,
            "subscriber_started_at": iso(started),
            "retained_scan_at": iso(scan_at),
        },
        "warming": warming,
        "current_reset_epoch": current,
        "current_reset_epoch_since": iso(since),
        "truncated": _truncated(counts),
        "truncated_counts": counts,
        "topics": rows,
    }
    return Snapshot(200, payload, etag)



def topic_messages(topic: str, limit: int):
    row = UnsTopic.objects.filter(topic=topic_key(topic)[0]).first()
    if row is None:
        return None
    started = UnsExplorerState.objects.filter(pk=1).values_list("subscriber_started_at", flat=True).first()
    messages = []
    for message in row.messages.order_by("-id")[:limit]:
        messages.append({
            "received_at": iso(message.received_at),
            "qos": message.qos,
            "retain": message.retain,
            "payload": message.payload,
            "payload_size": message.payload_size,
            "payload_truncated": message.payload_truncated,
            "decode_status": message.decode_status,
            "reset_epoch": message.reset_epoch or None,
            "observed_before_restart": bool(started and message.received_at < started),
        })
    return {"topic": row.topic, "limit": limit, "ring_size": int(settings.UNS_EXPLORER_MESSAGES_PER_TOPIC), "messages": messages}
