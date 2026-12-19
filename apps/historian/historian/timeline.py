"""Visit-timeline SQL query, Python helper, and CLI for Historian v1 (TCL-020)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

import psycopg

VISIT_TIMELINE_SQL = """
WITH ev AS (
  SELECT * FROM uns_event WHERE reset_epoch = %(reset_epoch)s
),
boxes AS (
  SELECT DISTINCT entity_id AS container_visit_id
    FROM ev
   WHERE schema = 'scms.visit.status_changed.v1'
     AND entity_type = 'container_visit'
     AND (
       payload #>> '{data,container_visit,ib_carrier,id}' = %(visit_id_text)s
       OR payload #>> '{data,container_visit,ob_carrier,id}' = %(visit_id_text)s
     )
),
orders AS (
  SELECT DISTINCT order_id
    FROM ev
   WHERE schema = 'scms.order.released.v1'
     AND %(visit_id)s = ANY(carrier_visit_ids)
     AND order_id IS NOT NULL
),
exec_ev AS (
  SELECT *
    FROM ev
   WHERE schema = 'scms.execution.event.v1'
     AND (
       order_id IN (SELECT order_id FROM orders)
       OR container_visit_id IN (SELECT container_visit_id FROM boxes)
     )
),
exec_bounds AS (
  SELECT min(sim_time_ms) AS min_sim_ms, max(sim_time_ms) AS max_sim_ms
    FROM exec_ev
   WHERE sim_time_ms IS NOT NULL
),
ches AS (
  SELECT che_id FROM exec_ev WHERE che_id IS NOT NULL
  UNION
  SELECT che_id
    FROM che_state_transition
   WHERE reset_epoch = %(reset_epoch)s
     AND (
       order_id IN (SELECT order_id FROM orders)
       OR container_visit_id IN (SELECT container_visit_id FROM boxes)
     )
),
spans AS (
  SELECT
    t.*,
    lead(t.sim_time_ms) OVER (
      PARTITION BY t.che_id
      ORDER BY t.sim_time_ms NULLS LAST, t.sim_event_seq NULLS LAST, t.occurred_at
    ) AS end_sim_time_ms
  FROM che_state_transition t
  WHERE t.reset_epoch = %(reset_epoch)s
    AND t.che_id IN (SELECT che_id FROM ches)
)
SELECT
  'visit_status' AS kind,
  occurred_at,
  sim_time_ms,
  NULL::bigint AS end_sim_time_ms,
  entity_type,
  entity_id,
  event_name AS name,
  NULL::bigint AS che_id,
  NULL::bigint AS order_id,
  NULL::bigint AS leg_id,
  NULL::text AS session_id
FROM ev
WHERE schema = 'scms.visit.status_changed.v1'
  AND (
    (entity_type = 'carrier_visit' AND entity_id = %(visit_id)s)
    OR (entity_type = 'container_visit' AND entity_id IN (SELECT container_visit_id FROM boxes))
  )
UNION ALL
SELECT
  'order_released' AS kind,
  occurred_at,
  sim_time_ms,
  NULL::bigint AS end_sim_time_ms,
  'order' AS entity_type,
  order_id AS entity_id,
  COALESCE(event_name, 'released') AS name,
  NULL::bigint AS che_id,
  order_id,
  NULL::bigint AS leg_id,
  NULL::text AS session_id
FROM ev
WHERE schema = 'scms.order.released.v1'
  AND order_id IN (SELECT order_id FROM orders)
UNION ALL
SELECT
  'execution' AS kind,
  occurred_at,
  sim_time_ms,
  NULL::bigint AS end_sim_time_ms,
  'order' AS entity_type,
  order_id AS entity_id,
  event_name AS name,
  che_id,
  order_id,
  leg_id,
  NULL::text AS session_id
FROM exec_ev
UNION ALL
SELECT
  'che_state' AS kind,
  s.occurred_at,
  s.sim_time_ms,
  s.end_sim_time_ms,
  'che' AS entity_type,
  s.che_id AS entity_id,
  s.work_state AS name,
  s.che_id,
  s.order_id,
  s.leg_id,
  s.session_id
FROM spans s
CROSS JOIN exec_bounds b
WHERE (
    s.order_id IN (SELECT order_id FROM orders)
    OR s.container_visit_id IN (SELECT container_visit_id FROM boxes)
    OR (
      b.min_sim_ms IS NOT NULL
      AND s.sim_time_ms IS NOT NULL
      AND s.sim_time_ms <= b.max_sim_ms
      AND (s.end_sim_time_ms IS NULL OR s.end_sim_time_ms >= b.min_sim_ms)
    )
  )
ORDER BY sim_time_ms NULLS LAST, occurred_at, kind;
"""


@dataclass(frozen=True)
class TimelineEntry:
    kind: str
    occurred_at: datetime
    sim_time_ms: int | None
    end_sim_time_ms: int | None
    entity_type: str | None
    entity_id: int | None
    name: str | None
    che_id: int | None
    order_id: int | None
    leg_id: int | None
    session_id: str | None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["occurred_at"] = self.occurred_at.isoformat()
        return d


def current_reset_epoch(conn) -> str:
    """Return the reset_epoch of the newest scms/v2 raw row with one, or ''."""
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
        return row[0] if row else ""


def query_visit_timeline(
    conn,
    carrier_visit_id: int,
    *,
    reset_epoch: str | None = None,
) -> list[TimelineEntry]:
    """Return the ordered timeline for a vessel visit in one reset_epoch."""
    epoch = current_reset_epoch(conn) if reset_epoch is None else reset_epoch
    with conn.cursor() as cur:
        cur.execute(
            VISIT_TIMELINE_SQL,
            {
                "reset_epoch": epoch,
                "visit_id": int(carrier_visit_id),
                "visit_id_text": str(int(carrier_visit_id)),
            },
        )
        return [TimelineEntry(*row) for row in cur.fetchall()]


def format_timeline_table(entries: list[TimelineEntry]) -> str:
    header = f"{'SIM_MS':>10}  {'END_MS':>10}  {'KIND':<15}  {'ENTITY':<18}  {'NAME':<22}  {'CHE':>5}"
    lines = [header, "-" * len(header)]
    for e in entries:
        sim = "-" if e.sim_time_ms is None else str(e.sim_time_ms)
        end = "-" if e.end_sim_time_ms is None else str(e.end_sim_time_ms)
        entity = f"{e.entity_type or ''}:{e.entity_id if e.entity_id is not None else ''}"
        che = "-" if e.che_id is None else str(e.che_id)
        lines.append(f"{sim:>10}  {end:>10}  {e.kind:<15}  {entity:<18}  {(e.name or ''):<22}  {che:>5}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Query an import vessel visit timeline from Historian v1.")
    parser.add_argument("carrier_visit_id", type=int, help="Carrier visit (vessel visit) ID")
    parser.add_argument("--reset-epoch", default=None, help="Reset epoch (defaults to latest active epoch)")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("HISTORIAN_DATABASE_URL", ""),
        help="PostgreSQL/TimescaleDB URL (defaults to HISTORIAN_DATABASE_URL)",
    )
    parser.add_argument("--format", choices=("json", "table"), default="json")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or HISTORIAN_DATABASE_URL is required")

    with psycopg.connect(args.database_url, autocommit=True) as conn:
        entries = query_visit_timeline(conn, args.carrier_visit_id, reset_epoch=args.reset_epoch)

    if args.format == "json":
        print(json.dumps([e.to_dict() for e in entries], indent=2))
    else:
        print(format_timeline_table(entries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
