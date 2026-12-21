"""Database schema & idempotent migrations for TimescaleDB Historian v1."""
from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS historian_inbox (
  reset_epoch  text        NOT NULL,
  dedup_key    text        NOT NULL,
  received_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (reset_epoch, dedup_key)
);

CREATE TABLE IF NOT EXISTS uns_raw (
  received_at       timestamptz NOT NULL,
  reset_epoch       text        NOT NULL,
  topic             text        NOT NULL,
  schema            text,
  dedup_key         text        NOT NULL,
  session_id        text,
  payload_bytes     bytea       NOT NULL,
  payload           jsonb,
  retained          boolean     NOT NULL,
  validation_status text        NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uns_raw_epoch_topic_received
  ON uns_raw (reset_epoch, topic, received_at);
CREATE INDEX IF NOT EXISTS idx_uns_raw_epoch_session
  ON uns_raw (reset_epoch, session_id, received_at);

CREATE TABLE IF NOT EXISTS uns_event (
  occurred_at        timestamptz NOT NULL,
  reset_epoch        text        NOT NULL,
  event_id           uuid        NOT NULL,
  schema             text        NOT NULL,
  topic              text        NOT NULL,
  enterprise_code    text,
  site_code          text,
  order_id           bigint,
  leg_id             bigint,
  che_id             bigint,
  container_visit_id bigint,
  carrier_visit_ids  bigint[],
  entity_type        text,
  entity_id          bigint,
  revision           integer,
  event_name         text,
  sim_time_ms        bigint,
  correlation_id     text,
  causation_id       text,
  payload            jsonb       NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uns_event_epoch_order
  ON uns_event (reset_epoch, order_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_uns_event_epoch_cvisit
  ON uns_event (reset_epoch, container_visit_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_uns_event_epoch_entity
  ON uns_event (reset_epoch, entity_type, entity_id, revision);

CREATE TABLE IF NOT EXISTS che_state_transition (
  occurred_at        timestamptz NOT NULL,
  reset_epoch        text        NOT NULL,
  event_id           uuid        NOT NULL,
  che_id             bigint      NOT NULL,
  che_name           text,
  work_state         text        NOT NULL,
  prev_work_state    text,
  sim_time_ms        bigint,
  sim_event_seq      bigint,
  result_id          uuid,
  command_id         uuid,
  session_id         text,
  order_id           bigint,
  leg_id             bigint,
  container_visit_id bigint,
  payload            jsonb       NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_che_state_epoch_che_sim
  ON che_state_transition (reset_epoch, che_id, sim_time_ms, sim_event_seq);
CREATE INDEX IF NOT EXISTS idx_che_state_epoch_order
  ON che_state_transition (reset_epoch, order_id, sim_time_ms);
"""

HYPERTABLE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("uns_raw", "received_at", "1 day"),
    ("uns_event", "occurred_at", "7 days"),
    ("che_state_transition", "occurred_at", "7 days"),
)


@dataclass(frozen=True)
class MigrationResult:
    timescaledb_enabled: bool
    hypertables: tuple[str, ...]


def _timescaledb_available(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb')")
        row = cur.fetchone()
        return bool(row and row[0])


def apply_migrations(conn, *, require_timescaledb: bool = False) -> MigrationResult:
    """Create Historian tables, indexes, and (when available) TimescaleDB hypertables."""
    ts_available = _timescaledb_available(conn)
    if not ts_available and require_timescaledb:
        raise RuntimeError(
            "TimescaleDB extension is not available on this PostgreSQL server "
            "(require_timescaledb=True)."
        )

    created_hypertables: list[str] = []
    with conn.transaction():
        if ts_available:
            conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

        for stmt in SCHEMA_DDL.split(";"):
            cleaned = stmt.strip()
            if cleaned:
                conn.execute(cleaned)

        if ts_available:
            for table_name, time_col, interval in HYPERTABLE_SPECS:
                conn.execute(
                    "SELECT create_hypertable(%s, %s, chunk_time_interval => %s::interval, if_not_exists => TRUE)",
                    (table_name, time_col, interval),
                )
                created_hypertables.append(table_name)
        else:
            logger.warning(
                "TimescaleDB extension not installed; running Historian tables as plain PostgreSQL tables."
            )

    if not getattr(conn, 'autocommit', False):
        conn.commit()

    return MigrationResult(
        timescaledb_enabled=ts_available,
        hypertables=tuple(created_hypertables),
    )
