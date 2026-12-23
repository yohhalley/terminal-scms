"""Read-only TimescaleDB Historian queries for the Knowledge Graph projector."""
from __future__ import annotations

from typing import Any

import os

import psycopg

DEFAULT_STATEMENT_TIMEOUT_MS = 5000

CURRENT_EPOCH_SQL = """
SELECT reset_epoch
  FROM uns_raw
 WHERE topic LIKE 'scms/v2/%'
   AND reset_epoch <> ''
 ORDER BY received_at DESC, reset_epoch DESC
 LIMIT 1
"""

FETCH_UNS_EVENTS_SQL = """
SELECT reset_epoch,
       event_id::text,
       schema,
       topic,
       occurred_at,
       order_id,
       leg_id,
       che_id,
       container_visit_id,
       carrier_visit_ids,
       entity_type,
       entity_id,
       revision,
       event_name,
       sim_time_ms,
       payload
  FROM uns_event
 WHERE reset_epoch = %(reset_epoch)s
 ORDER BY sim_time_ms NULLS FIRST, occurred_at, event_id
"""

FETCH_CHE_TRANSITIONS_SQL = """
SELECT reset_epoch,
       event_id::text,
       che_id,
       che_name,
       work_state,
       prev_work_state,
       sim_time_ms,
       sim_event_seq,
       occurred_at,
       order_id,
       leg_id,
       container_visit_id,
       payload
  FROM che_state_transition
 WHERE reset_epoch = %(reset_epoch)s
 ORDER BY che_id, sim_time_ms NULLS FIRST, sim_event_seq NULLS FIRST, occurred_at
"""


def fetch_current_reset_epoch(conn) -> str | None:
    with conn.cursor() as cur:
        cur.execute(CURRENT_EPOCH_SQL)
        row = cur.fetchone()
        return str(row[0]) if row and row[0] else None


def fetch_epoch_inputs(
    database_url: str,
    *,
    reset_epoch: str | None = None,
    statement_timeout_ms: int | None = None,
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch (reset_epoch, uns_events, che_transitions) from Historian (read-only)."""
    raw_timeout = (
        statement_timeout_ms
        if statement_timeout_ms is not None
        else int(os.getenv("KG_HISTORIAN_STATEMENT_TIMEOUT_MS", str(DEFAULT_STATEMENT_TIMEOUT_MS)))
    )
    timeout_ms = max(100, int(raw_timeout))
    options = f"-c default_transaction_read_only=on -c statement_timeout={timeout_ms}"
    with psycopg.connect(database_url, autocommit=True, connect_timeout=5, options=options) as conn:
        epoch = reset_epoch or fetch_current_reset_epoch(conn)
        if not epoch:
            return None, [], []
        with conn.cursor() as cur:
            cur.execute(FETCH_UNS_EVENTS_SQL, {"reset_epoch": epoch})
            ev_cols = [desc.name for desc in cur.description]
            uns_events = [dict(zip(ev_cols, row)) for row in cur.fetchall()]

            cur.execute(FETCH_CHE_TRANSITIONS_SQL, {"reset_epoch": epoch})
            tr_cols = [desc.name for desc in cur.description]
            che_transitions = [dict(zip(tr_cols, row)) for row in cur.fetchall()]
    return epoch, uns_events, che_transitions
