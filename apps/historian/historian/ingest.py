"""Message parsing and transactional deduplicated ingestion for Historian v1."""
from __future__ import annotations

import hashlib
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

# Allow importing contracts.sparkplug.codec both in-repo and inside the container image.
_APP_DIR = Path(__file__).resolve().parents[1]
_REPO_DIR = Path(__file__).resolve().parents[3] if len(Path(__file__).resolve().parents) > 3 else _APP_DIR
for _candidate in (str(_APP_DIR), str(_REPO_DIR)):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)

from contracts.sparkplug.codec import (  # noqa: E402
    decode_payload,
    metrics_by_name,
    parse_sparkplug_topic,
)

KNOWN_UNS_EVENT_SCHEMAS = {
    "scms.order.released.v1",
    "scms.execution.event.v1",
    "scms.visit.status_changed.v1",
    "scms.site.created.v1",
    "scms.site.configuration.published.v1",
    "scms.site.execution-context.v1",
}
EQUIPMENT_STATE_SCHEMA = "scms.equipment.state_changed.v1"


@dataclass(frozen=True)
class ParsedMessage:
    topic: str
    reset_epoch: str
    schema: str | None
    dedup_key: str
    session_id: str | None
    payload_bytes: bytes
    payload_json: dict[str, Any] | None
    validation_status: str  # ok | unknown_schema | undecodable | reset_clear
    target_table: str | None = None  # uns_event | che_state_transition | None
    event_row: dict[str, Any] | None = None
    che_row: dict[str, Any] | None = None


@dataclass(frozen=True)
class IngestResult:
    duplicate: bool
    reset_epoch: str
    dedup_key: str
    validation_status: str
    target_table: str | None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plain_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


def _valid_uuid(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _parse_iso_dt(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass
    return fallback


def _int_list(value: Any) -> list[int] | None:
    if not isinstance(value, list):
        return None
    out: list[int] = []
    for item in value:
        ival = _plain_int(item)
        if ival is not None:
            out.append(ival)
    return out


def parse_message(
    topic: str,
    payload_bytes: bytes,
    *,
    current_epoch: str = "",
    received_at: datetime | None = None,
) -> ParsedMessage:
    """Parse an MQTT message from scms/v2/# or spBv1.0/# without ever raising on bad data."""
    now = received_at or datetime.now(timezone.utc)

    # Zero-byte retained clear marker (e.g. clear_retained_mqtt).
    if len(payload_bytes) == 0:
        return ParsedMessage(
            topic=topic,
            reset_epoch=current_epoch,
            schema=None,
            dedup_key=f"clr:{topic}",
            session_id=None,
            payload_bytes=payload_bytes,
            payload_json=None,
            validation_status="reset_clear",
        )

    # Sparkplug B traffic (spBv1.0/#).
    if topic.startswith("spBv1.0/"):
        try:
            topic_parts = parse_sparkplug_topic(topic)
            doc = decode_payload(payload_bytes)
        except Exception:
            return ParsedMessage(
                topic=topic,
                reset_epoch=current_epoch,
                schema=None,
                dedup_key=f"raw:{topic}:{_sha256_hex(payload_bytes)}",
                session_id=None,
                payload_bytes=payload_bytes,
                payload_json=None,
                validation_status="undecodable",
            )
        mmap = metrics_by_name(doc)
        session_id = _opt_str(mmap.get("Session/Id"))
        result_id = _opt_str(mmap.get("Command/Result/Id"))
        if result_id:
            dedup_key = f"spr:{result_id}"
        else:
            dedup_key = (
                f"spm:{topic}:{doc.get('timestamp')}:{doc.get('seq')}:{_sha256_hex(payload_bytes)}"
            )
        payload_json = {
            "topic_parts": topic_parts,
            "timestamp": doc.get("timestamp"),
            "seq": doc.get("seq"),
            "metrics": doc.get("metrics", []),
            "metrics_by_name": mmap,
        }
        return ParsedMessage(
            topic=topic,
            reset_epoch=current_epoch,
            schema=f"sparkplug.{topic_parts['message_type']}",
            dedup_key=dedup_key,
            session_id=session_id,
            payload_bytes=payload_bytes,
            payload_json=payload_json,
            validation_status="ok",
        )

    # JSON UNS traffic (scms/v2/#).
    try:
        envelope = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return ParsedMessage(
            topic=topic,
            reset_epoch=current_epoch,
            schema=None,
            dedup_key=f"raw:{topic}:{_sha256_hex(payload_bytes)}",
            session_id=None,
            payload_bytes=payload_bytes,
            payload_json=None,
            validation_status="undecodable",
        )

    if not isinstance(envelope, dict):
        return ParsedMessage(
            topic=topic,
            reset_epoch=current_epoch,
            schema=None,
            dedup_key=f"raw:{topic}:{_sha256_hex(payload_bytes)}",
            session_id=None,
            payload_bytes=payload_bytes,
            payload_json=None,
            validation_status="undecodable",
        )

    schema = envelope.get("schema") if isinstance(envelope.get("schema"), str) else None
    reset_epoch = envelope.get("reset_epoch") if isinstance(envelope.get("reset_epoch"), str) else ""
    event_id = _valid_uuid(envelope.get("event_id"))
    dedup_key = f"evt:{event_id}" if event_id else f"raw:{topic}:{_sha256_hex(payload_bytes)}"
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    enterprise = envelope.get("enterprise") if isinstance(envelope.get("enterprise"), dict) else {}
    site = envelope.get("site") if isinstance(envelope.get("site"), dict) else {}

    if schema == EQUIPMENT_STATE_SCHEMA:
        che_id = _plain_int(data.get("che_id"))
        work_state = data.get("state") if isinstance(data.get("state"), str) and data.get("state") else None
        if not event_id or che_id is None or not work_state:
            return ParsedMessage(
                topic=topic,
                reset_epoch=reset_epoch,
                schema=schema,
                dedup_key=dedup_key,
                session_id=_opt_str(data.get("session_id")),
                payload_bytes=payload_bytes,
                payload_json=envelope,
                validation_status="undecodable",
            )
        occurred_at = _parse_iso_dt(data.get("occurred_at") or envelope.get("occurred_at"), now)
        session_id = _opt_str(data.get("session_id"))
        che_row = {
            "occurred_at": occurred_at,
            "reset_epoch": reset_epoch,
            "event_id": event_id,
            "che_id": che_id,
            "che_name": _opt_str(data.get("che_name")),
            "work_state": work_state,
            "prev_work_state": _opt_str(data.get("previous_state")),
            "sim_time_ms": _plain_int(data.get("sim_time_ms")),
            "sim_event_seq": _plain_int(data.get("event_seq")),
            "result_id": _valid_uuid(data.get("result_id")),
            "command_id": _valid_uuid(data.get("command_id")),
            "session_id": session_id,
            "order_id": _plain_int(data.get("order_id")),
            "leg_id": _plain_int(data.get("leg_id")),
            "container_visit_id": _plain_int(data.get("container_visit_id")),
            "payload": envelope,
        }
        return ParsedMessage(
            topic=topic,
            reset_epoch=reset_epoch,
            schema=schema,
            dedup_key=dedup_key,
            session_id=session_id,
            payload_bytes=payload_bytes,
            payload_json=envelope,
            validation_status="ok",
            target_table="che_state_transition",
            che_row=che_row,
        )

    if schema in KNOWN_UNS_EVENT_SCHEMAS:
        if not event_id:
            return ParsedMessage(
                topic=topic,
                reset_epoch=reset_epoch,
                schema=schema,
                dedup_key=dedup_key,
                session_id=None,
                payload_bytes=payload_bytes,
                payload_json=envelope,
                validation_status="undecodable",
            )

        order_id = None
        leg_id = None
        che_id = None
        container_visit_id = None
        carrier_visit_ids = None
        entity_type = None
        entity_id = None
        revision = None
        event_name = None
        sim_time_ms = None
        occurred_at = _parse_iso_dt(envelope.get("occurred_at"), now)

        if schema == "scms.order.released.v1":
            order_obj = data.get("order") if isinstance(data.get("order"), dict) else {}
            order_id = _plain_int(order_obj.get("id"))
            container_visit_id = _plain_int(order_obj.get("container_number"))
            carrier_visit_ids = _int_list(order_obj.get("carrier_visit_ids"))
            event_name = "released"
            occurred_at = _parse_iso_dt(
                envelope.get("occurred_at") or order_obj.get("released_at"), now
            )
            sim_time_ms = _plain_int(envelope.get("source_sim_time_ms"))
        elif schema == "scms.execution.event.v1":
            order_id = _plain_int(data.get("order_id"))
            leg_id = _plain_int(data.get("leg_id"))
            che_id = _plain_int(data.get("che_id"))
            container_visit_id = _plain_int(data.get("container_visit_id"))
            event_name = _opt_str(data.get("event"))
            occurred_at = _parse_iso_dt(
                data.get("occurred_at") or envelope.get("occurred_at"), now
            )
            sim_time_ms = _plain_int(envelope.get("source_sim_time_ms"))
        elif schema == "scms.visit.status_changed.v1":
            agg = envelope.get("aggregate") if isinstance(envelope.get("aggregate"), dict) else {}
            entity_type = _opt_str(agg.get("type") or data.get("entity_type"))
            entity_id = _plain_int(agg.get("id") if agg.get("id") is not None else data.get("entity_id"))
            revision = _plain_int(agg.get("revision"))
            if entity_type == "container_visit":
                container_visit_id = entity_id
            event_name = _opt_str(data.get("to_status"))
            sim_time_ms = _plain_int(data.get("sim_time_ms"))

        event_row = {
            "occurred_at": occurred_at,
            "reset_epoch": reset_epoch,
            "event_id": event_id,
            "schema": schema,
            "topic": topic,
            "enterprise_code": _opt_str(enterprise.get("code")),
            "site_code": _opt_str(site.get("code")),
            "order_id": order_id,
            "leg_id": leg_id,
            "che_id": che_id,
            "container_visit_id": container_visit_id,
            "carrier_visit_ids": carrier_visit_ids,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "revision": revision,
            "event_name": event_name,
            "sim_time_ms": sim_time_ms,
            "correlation_id": _opt_str(envelope.get("correlation_id")),
            "causation_id": _opt_str(envelope.get("causation_id")),
            "payload": envelope,
        }
        return ParsedMessage(
            topic=topic,
            reset_epoch=reset_epoch,
            schema=schema,
            dedup_key=dedup_key,
            session_id=None,
            payload_bytes=payload_bytes,
            payload_json=envelope,
            validation_status="ok",
            target_table="uns_event",
            event_row=event_row,
        )

    return ParsedMessage(
        topic=topic,
        reset_epoch=reset_epoch,
        schema=schema,
        dedup_key=dedup_key,
        session_id=None,
        payload_bytes=payload_bytes,
        payload_json=envelope,
        validation_status="unknown_schema",
    )


class HistorianIngestor:
    """Transactional deduplicated writer into historian_inbox + hypertables."""

    def __init__(self) -> None:
        self._current_epoch: str | None = None

    def _resolve_current_epoch(self, conn) -> str:
        if self._current_epoch is not None:
            return self._current_epoch
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT reset_epoch
                  FROM uns_raw
                 WHERE topic LIKE 'scms/v2/%'
                   AND reset_epoch <> ''
                 ORDER BY received_at DESC, reset_epoch DESC
                 LIMIT 1
                """
            )
            row = cur.fetchone()
            self._current_epoch = row[0] if row else ""
            return self._current_epoch

    def ingest_message(
        self,
        conn,
        *,
        topic: str,
        payload_bytes: bytes,
        retained: bool = False,
        received_at: datetime | None = None,
    ) -> IngestResult:
        now = received_at or datetime.now(timezone.utc)
        current_epoch = self._resolve_current_epoch(conn)
        parsed = parse_message(
            topic,
            payload_bytes,
            current_epoch=current_epoch,
            received_at=now,
        )

        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO historian_inbox (reset_epoch, dedup_key, received_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (reset_epoch, dedup_key) DO NOTHING
                    RETURNING 1
                    """,
                    (parsed.reset_epoch, parsed.dedup_key, now),
                )
                inserted = cur.fetchone() is not None
                if not inserted:
                    return IngestResult(
                        duplicate=True,
                        reset_epoch=parsed.reset_epoch,
                        dedup_key=parsed.dedup_key,
                        validation_status=parsed.validation_status,
                        target_table=parsed.target_table,
                    )

                cur.execute(
                    """
                    INSERT INTO uns_raw (
                      received_at, reset_epoch, topic, schema, dedup_key,
                      session_id, payload_bytes, payload, retained, validation_status
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        now,
                        parsed.reset_epoch,
                        parsed.topic,
                        parsed.schema,
                        parsed.dedup_key,
                        parsed.session_id,
                        parsed.payload_bytes,
                        Jsonb(parsed.payload_json) if parsed.payload_json is not None else None,
                        retained,
                        parsed.validation_status,
                    ),
                )

                if parsed.target_table == "uns_event" and parsed.event_row is not None:
                    r = parsed.event_row
                    cur.execute(
                        """
                        INSERT INTO uns_event (
                          occurred_at, reset_epoch, event_id, schema, topic,
                          enterprise_code, site_code, order_id, leg_id, che_id,
                          container_visit_id, carrier_visit_ids,
                          entity_type, entity_id, revision, event_name,
                          sim_time_ms, correlation_id, causation_id, payload
                        )
                        VALUES (
                          %(occurred_at)s, %(reset_epoch)s, %(event_id)s, %(schema)s, %(topic)s,
                          %(enterprise_code)s, %(site_code)s, %(order_id)s, %(leg_id)s, %(che_id)s,
                          %(container_visit_id)s, %(carrier_visit_ids)s,
                          %(entity_type)s, %(entity_id)s, %(revision)s, %(event_name)s,
                          %(sim_time_ms)s, %(correlation_id)s, %(causation_id)s, %(payload)s
                        )
                        """,
                        {**r, "payload": Jsonb(r["payload"])},
                    )
                elif parsed.target_table == "che_state_transition" and parsed.che_row is not None:
                    r = parsed.che_row
                    cur.execute(
                        """
                        INSERT INTO che_state_transition (
                          occurred_at, reset_epoch, event_id, che_id, che_name,
                          work_state, prev_work_state, sim_time_ms, sim_event_seq,
                          result_id, command_id, session_id,
                          order_id, leg_id, container_visit_id, payload
                        )
                        VALUES (
                          %(occurred_at)s, %(reset_epoch)s, %(event_id)s, %(che_id)s, %(che_name)s,
                          %(work_state)s, %(prev_work_state)s, %(sim_time_ms)s, %(sim_event_seq)s,
                          %(result_id)s, %(command_id)s, %(session_id)s,
                          %(order_id)s, %(leg_id)s, %(container_visit_id)s, %(payload)s
                        )
                        """,
                        {**r, "payload": Jsonb(r["payload"])},
                    )

        if not getattr(conn, 'autocommit', False):
            conn.commit()

        if topic.startswith("scms/v2/") and parsed.reset_epoch:
            self._current_epoch = parsed.reset_epoch

        return IngestResult(
            duplicate=False,
            reset_epoch=parsed.reset_epoch,
            dedup_key=parsed.dedup_key,
            validation_status=parsed.validation_status,
            target_table=parsed.target_table,
        )
