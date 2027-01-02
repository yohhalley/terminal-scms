"""Read-only Historian queries and KPI/OEE computation for D-134 Slice 2."""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import psycopg
from django.conf import settings

from .rtg_oee import compute_rtg_kpis
from .oee_ideal_cycle import (
    ABOVE_STANDARD_WARNING,
    ACTUAL_BASIS,
    FALLBACK_IDEAL_S,
    FALLBACK_POLICY,
    FORMULA_VERSION,
    IDEAL_SHORT_LABEL,
    K8_DEFINITION_TEXT,
    SPEED_BASIS,
    TT_FUEL_RATES_REALISTIC,
    MoveGeometryContext,
    IdealCycleResult,
    compute_ideal_cycle,
    compute_qc_ideal_from_geometry,
    compute_move_performance,
    compute_rollup_performance,
    format_fallback_warning_text,
    normalize_wait_attribution,
)

EXCLUDED_EXECUTION_EVENTS = frozenset({
    "step_skipped",
    "order_cancelled",
    "leg_failed",
    "order_failed",
    "handoff_exception",
    "leg_exception",
})

EXCLUDED_REASON_BY_EVENT = {
    "step_skipped": "step_skipped",
    "order_cancelled": "order_cancelled",
    "leg_failed": "simulator_failure",
    "order_failed": "simulator_failure",
    "handoff_exception": "simulator_failure",
    "leg_exception": "simulator_failure",
}

TT_BUCKET_STATE_MAP = {
    "driving_to_source": "B4",
    "at_source_waiting": "B5",
    "driving_to_destination": "B6",
    "at_destination_waiting": "B7",
}

TT_BUCKET_LABELS = {
    "B0": "Excluded (simulator failures / skipped / cancelled)",
    "B1": "Planned stop",
    "B2": "Unplanned down",
    "B3": "Idle, no order",
    "B4": "Empty travel to QC",
    "B5": "Wait at QC",
    "B6": "Laden travel to block",
    "B7": "Wait at yard (RTG)",
}

# Slice 1 timeline SQL (matches apps/historian/historian/timeline.py).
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


_DAY_MS = 86_400_000
_SIM_CLOCK_TOLERANCE_MS = 1_000
_SAME_CLOCK_WINDOW_MS = 6 * 3_600_000


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _wall_ms(value: Any) -> float | None:
    parsed = _as_datetime(value)
    return None if parsed is None else parsed.timestamp() * 1000.0


def _time_of_day_ms(value: Any) -> int | None:
    parsed = _as_datetime(value)
    if parsed is None:
        return None
    parsed = parsed.astimezone(timezone.utc)
    return ((parsed.hour * 60 + parsed.minute) * 60 + parsed.second) * 1000 + parsed.microsecond // 1000


def _occurred_at_is_sim_clock(occurred_at: Any, sim_time_ms: int) -> bool:
    """Simulator events stamp occurred_at with the sim clock (time of day == sim_time_ms)."""
    tod = _time_of_day_ms(occurred_at)
    if tod is None:
        return False
    diff = abs(tod - (int(sim_time_ms) % _DAY_MS))
    return min(diff, _DAY_MS - diff) <= _SIM_CLOCK_TOLERANCE_MS


def _estimate_sim_ms(
    wall_ms: float,
    anchors: list[tuple[float, int]],
    sim_clock_ref: tuple[float, int] | None,
) -> float:
    """Map the occurred_at of an event without sim time onto the sim-time axis."""
    if anchors:
        if len(anchors) == 1:
            return anchors[0][1] + (wall_ms - anchors[0][0])
        if wall_ms <= anchors[0][0]:
            (w0, s0), (w1, s1) = anchors[0], anchors[1]
        elif wall_ms >= anchors[-1][0]:
            (w0, s0), (w1, s1) = anchors[-2], anchors[-1]
        else:
            (w0, s0), (w1, s1) = anchors[0], anchors[1]
            for i in range(len(anchors) - 1):
                if anchors[i][0] <= wall_ms <= anchors[i + 1][0]:
                    (w0, s0), (w1, s1) = anchors[i], anchors[i + 1]
                    break
        slope = (s1 - s0) / (w1 - w0) if w1 != w0 and s1 >= s0 else 1.0
        return s0 + (wall_ms - w0) * slope
    if sim_clock_ref is not None:
        ref_wall, ref_sim = sim_clock_ref
        if abs(wall_ms - ref_wall) <= _SAME_CLOCK_WINDOW_MS:
            # occurred_at is on the sim clock too: shift it by the sim offset.
            return ref_sim + (wall_ms - ref_wall)
        # Mixed clocks and nothing yet links them: these are the start-of-visit
        # events (Preadvised, Arrived, In Operation, first releases), so lead.
        return float("-inf")
    return wall_ms


def order_timeline_entries(entries: list[Any]) -> list[Any]:
    """Order timeline entries, placing entries without sim time where they happened (D-151).

    Entries are dicts or objects with sim_time_ms and occurred_at. Entries with a
    sim time keep their sim-time order. An entry without sim time is placed by its
    occurred_at, mapped onto sim time through the entries that carry both a sim time
    and a wall-clock occurred_at (container status events). Displayed fields are not
    changed.
    """
    def get(entry: Any, key: str) -> Any:
        return entry[key] if isinstance(entry, dict) else getattr(entry, key)

    anchors: list[tuple[float, int]] = []
    sim_clock_ref: tuple[float, int] | None = None
    for entry in entries:
        sim = get(entry, "sim_time_ms")
        if sim is None:
            continue
        wall = _wall_ms(get(entry, "occurred_at"))
        if wall is None:
            continue
        if _occurred_at_is_sim_clock(get(entry, "occurred_at"), sim):
            if sim_clock_ref is None:
                sim_clock_ref = (wall, int(sim))
        else:
            anchors.append((wall, int(sim)))
    anchors.sort()

    keyed = []
    for index, entry in enumerate(entries):
        sim = get(entry, "sim_time_ms")
        if sim is not None:
            keyed.append(((float(sim), 1, 0.0, index), entry))
            continue
        wall = _wall_ms(get(entry, "occurred_at"))
        placed = _estimate_sim_ms(wall, anchors, sim_clock_ref) if wall is not None else float("-inf")
        keyed.append(((placed, 0, wall if wall is not None else 0.0, index), entry))
    keyed.sort(key=lambda item: item[0])
    return [entry for _, entry in keyed]


class HistorianUnavailableError(Exception):
    """Raised when the Historian DB URL is unset, unreachable, or unreadable."""


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _compute_etag(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return f'"{hashlib.sha256(canonical).hexdigest()[:32]}"'


def open_historian_connection():
    """Open a read-only psycopg connection to the configured Historian DB."""
    url = (getattr(settings, "HISTORIAN_DATABASE_URL", "") or "").strip()
    if not url:
        raise HistorianUnavailableError("HISTORIAN_DATABASE_URL is not configured.")
    timeout = int(getattr(settings, "HISTORIAN_CONNECT_TIMEOUT_SECONDS", 3))
    statement_timeout_ms = max(0, int(getattr(settings, "HISTORIAN_STATEMENT_TIMEOUT_MS", 5000)))
    try:
        return psycopg.connect(
            url,
            autocommit=True,
            connect_timeout=timeout,
            options=f"-c default_transaction_read_only=on -c statement_timeout={statement_timeout_ms}",
        )
    except psycopg.Error as exc:
        raise HistorianUnavailableError("Unable to connect to Historian database.") from exc


def _list_epochs(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT reset_epoch
              FROM (
                SELECT reset_epoch, max(received_at) AS seen_at
                  FROM uns_raw
                 WHERE topic LIKE 'scms/v2/%'
                   AND reset_epoch <> ''
                 GROUP BY reset_epoch
              ) e
             ORDER BY seen_at DESC, reset_epoch DESC
            """
        )
        epochs = [row[0] for row in cur.fetchall() if row and row[0]]
        if epochs:
            return epochs
        cur.execute(
            """
            SELECT reset_epoch
              FROM (
                SELECT reset_epoch, max(occurred_at) AS seen_at
                  FROM uns_event
                 WHERE reset_epoch <> ''
                 GROUP BY reset_epoch
              ) e
             ORDER BY seen_at DESC, reset_epoch DESC
            """
        )
        return [row[0] for row in cur.fetchall() if row and row[0]]


def _resolve_epoch(conn, requested: str | None) -> tuple[str, list[str]]:
    epochs = _list_epochs(conn)
    if requested:
        return requested, epochs
    return (epochs[0] if epochs else ""), epochs


def _is_known_visit(conn, reset_epoch: str, carrier_visit_id: int) -> bool:
    visit_text = str(int(carrier_visit_id))
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT EXISTS (
              SELECT 1
                FROM uns_event
               WHERE reset_epoch = %(reset_epoch)s
                 AND (
                   (schema = 'scms.visit.status_changed.v1'
                    AND entity_type = 'carrier_visit'
                    AND entity_id = %(visit_id)s)
                   OR (schema = 'scms.order.released.v1'
                       AND %(visit_id)s = ANY(carrier_visit_ids))
                   OR (schema = 'scms.visit.status_changed.v1'
                       AND entity_type = 'container_visit'
                       AND (
                         payload #>> '{data,container_visit,ib_carrier,id}' = %(visit_id_text)s
                         OR payload #>> '{data,container_visit,ob_carrier,id}' = %(visit_id_text)s
                       ))
                 )
            )
            """,
            {
                "reset_epoch": reset_epoch,
                "visit_id": int(carrier_visit_id),
                "visit_id_text": visit_text,
            },
        )
        row = cur.fetchone()
        return bool(row and row[0])


def _epoch_runs(conn, epochs: list[str]) -> list[dict[str, Any]]:
    """First valid Historian message received for each listed epoch, in one query."""
    first: dict[str, str] = {}
    if epochs:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT reset_epoch, min(received_at) AS first_message_at
                  FROM uns_raw
                 WHERE topic LIKE 'scms/v2/%'
                   AND reset_epoch <> ''
                   AND validation_status = 'ok'
                   AND octet_length(payload_bytes) > 0
                 GROUP BY reset_epoch
                """
            )
            for epoch, received_at in cur.fetchall():
                parsed = _as_datetime(received_at)
                if parsed is not None:
                    utc = parsed.astimezone(timezone.utc)
                    first[epoch] = utc.isoformat(timespec="seconds").replace("+00:00", "Z")
    dated: list[dict[str, Any]] = [
        {"reset_epoch": e, "first_message_at": first[e]} for e in epochs if e in first
    ]
    # Stable sort: equal (whole-second) timestamps keep the order of epochs.
    dated.sort(key=lambda run: run["first_message_at"], reverse=True)
    missing = [{"reset_epoch": e, "first_message_at": None} for e in epochs if e not in first]
    return dated + missing


def query_visits_list(
    conn,
    *,
    reset_epoch: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Return visits present in one reset_epoch for the Analytics visit picker."""
    epoch, epochs = _resolve_epoch(conn, reset_epoch)
    visits_by_id: dict[int, dict[str, Any]] = {}

    if epoch:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  entity_id,
                  payload #>> '{data,entity_code}' AS label,
                  site_code,
                  event_name,
                  revision,
                  occurred_at
                FROM uns_event
                WHERE reset_epoch = %(reset_epoch)s
                  AND schema = 'scms.visit.status_changed.v1'
                  AND entity_type = 'carrier_visit'
                  AND entity_id IS NOT NULL
                ORDER BY entity_id, revision NULLS FIRST, occurred_at
                """,
                {"reset_epoch": epoch},
            )
            for entity_id, label, site_code, event_name, _rev, _occ in cur.fetchall():
                vid = int(entity_id)
                visits_by_id[vid] = {
                    "carrier_visit_id": vid,
                    "label": label or visits_by_id.get(vid, {}).get("label") or f"Visit {vid}",
                    "site_code": site_code or visits_by_id.get(vid, {}).get("site_code"),
                    "last_status": event_name,
                }

            cur.execute(
                """
                SELECT DISTINCT unnest(carrier_visit_ids) AS vid, site_code
                  FROM uns_event
                 WHERE reset_epoch = %(reset_epoch)s
                   AND schema = 'scms.order.released.v1'
                   AND carrier_visit_ids IS NOT NULL
                """,
                {"reset_epoch": epoch},
            )
            for vid, site_code in cur.fetchall():
                if vid is None:
                    continue
                ivid = int(vid)
                if ivid not in visits_by_id:
                    visits_by_id[ivid] = {
                        "carrier_visit_id": ivid,
                        "label": f"Visit {ivid}",
                        "site_code": site_code,
                        "last_status": None,
                    }

    visits = [visits_by_id[k] for k in sorted(visits_by_id)]
    epoch_runs = _epoch_runs(conn, epochs)
    selected_first = next(
        (run["first_message_at"] for run in epoch_runs if run["reset_epoch"] == epoch),
        None,
    )
    payload: dict[str, Any] = {
        "reset_epoch": epoch,
        "epochs": epochs,
        "visits": visits,
        "reset_epoch_first_message_at": selected_first,
        "epoch_runs": epoch_runs,
    }
    if not visits:
        payload["reason"] = "no_data"
    return payload, _compute_etag(payload)


def query_visit_timeline_payload(
    conn,
    carrier_visit_id: int,
    *,
    reset_epoch: str | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Return Slice 1 timeline rows as JSON for one visit, or None if unknown."""
    epoch, _epochs = _resolve_epoch(conn, reset_epoch)
    if not epoch or not _is_known_visit(conn, epoch, carrier_visit_id):
        return None

    with conn.cursor() as cur:
        cur.execute(
            VISIT_TIMELINE_SQL,
            {
                "reset_epoch": epoch,
                "visit_id": int(carrier_visit_id),
                "visit_id_text": str(int(carrier_visit_id)),
            },
        )
        rows = cur.fetchall()

    entries: list[dict[str, Any]] = []
    for (
        kind, occurred_at, sim_time_ms, end_sim_time_ms, entity_type,
        entity_id, name, che_id, order_id, leg_id, session_id,
    ) in rows:
        entries.append({
            "kind": kind,
            "occurred_at": occurred_at.isoformat() if isinstance(occurred_at, datetime) else str(occurred_at),
            "sim_time_ms": sim_time_ms,
            "end_sim_time_ms": end_sim_time_ms,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "name": name,
            "che_id": che_id,
            "order_id": order_id,
            "leg_id": leg_id,
            "session_id": session_id,
        })

    entries = order_timeline_entries(entries)

    payload: dict[str, Any] = {
        "reset_epoch": epoch,
        "carrier_visit_id": int(carrier_visit_id),
        "entries": entries,
    }
    if not entries:
        payload["reason"] = "no_data"
    return payload, _compute_etag(payload)


def _extract_che_name(payload: dict[str, Any] | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if isinstance(data, dict):
        val = data.get("che_name")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _is_qc_leg(che_name: str | None, leg_kind: str | None) -> bool:
    if che_name:
        up = che_name.upper()
        if up.startswith("QC") or up.startswith("STS"):
            return True
    if leg_kind:
        up = leg_kind.upper()
        if up.startswith("QC_") or up.startswith("STS_"):
            return True
    return False


def _is_tt_name(che_name: str | None) -> bool:
    return bool(che_name and che_name.upper().startswith("TT"))


def _move_type_from_leg_kind(leg_kind: str | None) -> str:
    if not leg_kind:
        return "unknown"
    up = leg_kind.upper()
    if "DISCHARGE" in up:
        return "discharge"
    if "LOAD" in up:
        return "load"
    return "unknown"


def _detect_timing_profile(conn, reset_epoch: str, session_ids: set[str]) -> str:
    with conn.cursor() as cur:
        if session_ids:
            cur.execute(
                """
                SELECT payload #>> '{metrics_by_name,Sim/Timing/Profile}'
                  FROM uns_raw
                 WHERE reset_epoch = %(reset_epoch)s
                   AND schema = 'sparkplug.NBIRTH'
                   AND session_id = ANY(%(session_ids)s)
                 ORDER BY received_at DESC
                 LIMIT 1
                """,
                {"reset_epoch": reset_epoch, "session_ids": list(session_ids)},
            )
            row = cur.fetchone()
            if row and row[0]:
                return str(row[0]).strip().lower()

        cur.execute(
            """
            SELECT payload #>> '{metrics_by_name,Sim/Timing/Profile}'
              FROM uns_raw
             WHERE reset_epoch = %(reset_epoch)s
               AND schema = 'sparkplug.NBIRTH'
             ORDER BY received_at DESC
             LIMIT 1
            """,
            {"reset_epoch": reset_epoch},
        )
        row = cur.fetchone()
        if row and row[0]:
            return str(row[0]).strip().lower()
    return "unknown"


def _extract_move_context(order_payload: dict[str, Any] | None, leg_meta: dict[str, Any] | None,
                          exec_events: list[dict[str, Any]]) -> MoveGeometryContext | None:
    """Look for move_context on leg, execution events, or order payload."""
    if isinstance(leg_meta, dict) and isinstance(leg_meta.get("move_context"), dict):
        return MoveGeometryContext.from_mapping(leg_meta["move_context"], default_crane_type="QC")
    for ev in exec_events:
        data = (ev["payload"] or {}).get("data")
        if isinstance(data, dict) and isinstance(data.get("move_context"), dict):
            return MoveGeometryContext.from_mapping(data["move_context"], default_crane_type="QC")
    if isinstance(order_payload, dict):
        data = order_payload.get("data")
        if isinstance(data, dict):
            order_obj = data.get("order")
            if isinstance(order_obj, dict) and isinstance(order_obj.get("move_context"), dict):
                return MoveGeometryContext.from_mapping(order_obj["move_context"], default_crane_type="QC")
    return None


def _extract_leg_started_qc_geometry(exec_events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """S7: read data.qc_geometry from the leg's leg_started event, if present."""
    for ev in exec_events:
        if ev.get("event_name") != "leg_started":
            continue
        data = (ev.get("payload") or {}).get("data")
        if isinstance(data, dict) and isinstance(data.get("qc_geometry"), dict):
            return data["qc_geometry"]
    return None


def _resolve_qc_leg_ideal(
    order_payload: dict[str, Any] | None,
    leg_meta: dict[str, Any] | None,
    leg_events: list[dict[str, Any]],
    move_type: str,
) -> tuple[IdealCycleResult, str]:
    """Resolve T_ideal and move_type for a QC leg (S7 §6.5 precedence).

    1. Explicit move_context wins unchanged.
    2. Otherwise leg_started.data.qc_geometry identifies a QC discharge leg
       and drives compute_qc_ideal_from_geometry.
    3. Otherwise return the 60 s fallback.
    """
    ctx = _extract_move_context(order_payload, leg_meta, leg_events)
    if ctx is not None:
        return compute_ideal_cycle(ctx), move_type
    qc_geometry = _extract_leg_started_qc_geometry(leg_events)
    if qc_geometry is not None:
        resolved_move_type = "discharge" if move_type == "unknown" else move_type
        return compute_qc_ideal_from_geometry(qc_geometry), resolved_move_type
    return compute_ideal_cycle(None), move_type


def _compute_qc_wait_for_move(
    *,
    qc_spans: list[dict[str, Any]],
    tt_spans_by_order: dict[int, list[dict[str, Any]]],
    order_id: int | None,
    leg_id: int | None,
    picked_up_sim_ms: int | None,
    exec_events: list[dict[str, Any]],
) -> tuple[float | None, str | None, str | None, str | None, bool]:
    """Return (wait_s, wait_cause_che, wait_cause_kind, wait_phase, has_wait_source)."""
    explicit_waits: list[tuple[float, str | None, str, str | None]] = []
    for ev in exec_events:
        data = (ev["payload"] or {}).get("data")
        if isinstance(data, dict) and data.get("wait_s") is not None:
            try:
                ws = float(data["wait_s"])
            except (TypeError, ValueError):
                continue
            che, kind, phase = normalize_wait_attribution(
                data.get("wait_cause_che"),
                data.get("wait_cause_kind"),
                data.get("wait_phase"),
            )
            explicit_waits.append((max(0.0, ws), che, kind, phase))

    if explicit_waits:
        total_w = round(sum(w[0] for w in explicit_waits), 2)
        first = explicit_waits[0]
        return total_w, first[1], first[2], first[3], True

    relevant_wait_spans = [
        s for s in qc_spans
        if s["work_state"] == "waiting_for_tt"
        and (s["order_id"] == order_id)
        and (leg_id is None or s["leg_id"] is None or s["leg_id"] == leg_id)
        and s["sim_time_ms"] is not None
        and s["end_sim_time_ms"] is not None
        and s["end_sim_time_ms"] >= s["sim_time_ms"]
    ]
    if not relevant_wait_spans:
        has_any_qc_state = any(s["order_id"] == order_id for s in qc_spans)
        return (0.0 if has_any_qc_state else None), None, None, None, has_any_qc_state

    total_ms = sum(s["end_sim_time_ms"] - s["sim_time_ms"] for s in relevant_wait_spans)
    primary = relevant_wait_spans[0]
    w_start = primary["sim_time_ms"]
    w_end = primary["end_sim_time_ms"]

    if picked_up_sim_ms is None or w_start < picked_up_sim_ms:
        phase = "before_pick"
    elif primary.get("prev_work_state") == "holding":
        phase = "before_set_down"
    else:
        phase = "mid_carry"

    cause_che: str | None = None
    cause_kind = "unknown"
    order_tt_spans = tt_spans_by_order.get(order_id or -1, [])
    for ts in order_tt_spans:
        t_start = ts["sim_time_ms"]
        t_end = ts["end_sim_time_ms"]
        if t_start is None:
            continue
        if t_start <= w_end and (t_end is None or t_end >= w_start):
            cause_che = ts["che_name"] or cause_che
            ws = ts["work_state"]
            if ws in ("driving_to_source", "idle"):
                cause_kind = "tt_not_arrived"
                break
            if ws in ("at_source_waiting", "at_destination_waiting"):
                cause_kind = "tt_not_ready"
                break

    if cause_kind == "unknown":
        cause_che = None

    cause_che, cause_kind, phase = normalize_wait_attribution(cause_che, cause_kind, phase)
    return round(total_ms / 1000.0, 2), cause_che, cause_kind, phase, True


# D-151: boxes in the yard are "AtYard" (MiniTOS status); "InYard" is kept for older rows.
YARD_DWELL_STATUSES = frozenset({"AtYard", "InYard"})


def compute_visit_kpis(
    conn,
    carrier_visit_id: int,
    *,
    reset_epoch: str | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Compute D-134 Slice 2 KPIs/OEE payload for one visit, or None if unknown."""
    epoch, _epochs = _resolve_epoch(conn, reset_epoch)
    if not epoch or not _is_known_visit(conn, epoch, carrier_visit_id):
        return None

    visit_id = int(carrier_visit_id)
    visit_text = str(visit_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT entity_id, event_name, sim_time_ms, revision, occurred_at
              FROM uns_event
             WHERE reset_epoch = %(reset_epoch)s
               AND schema = 'scms.visit.status_changed.v1'
               AND entity_type = 'container_visit'
               AND (
                 payload #>> '{data,container_visit,ib_carrier,id}' = %(visit_id_text)s
                 OR payload #>> '{data,container_visit,ob_carrier,id}' = %(visit_id_text)s
               )
             ORDER BY entity_id, revision NULLS FIRST, occurred_at
            """,
            {"reset_epoch": epoch, "visit_id_text": visit_text},
        )
        cvisit_rows = cur.fetchall()
        box_ids = {int(r[0]) for r in cvisit_rows if r[0] is not None}

        cur.execute(
            """
            SELECT order_id, container_visit_id, sim_time_ms, payload
              FROM uns_event
             WHERE reset_epoch = %(reset_epoch)s
               AND schema = 'scms.order.released.v1'
               AND %(visit_id)s = ANY(carrier_visit_ids)
               AND order_id IS NOT NULL
             ORDER BY sim_time_ms NULLS LAST, occurred_at
            """,
            {"reset_epoch": epoch, "visit_id": visit_id},
        )
        order_rows = cur.fetchall()
        orders_by_id: dict[int, dict[str, Any]] = {}
        leg_meta_by_id: dict[int, dict[str, Any]] = {}
        for order_id, cvisit_id, sim_ms, payload in order_rows:
            oid = int(order_id)
            pdict = _as_dict(payload)
            orders_by_id[oid] = {
                "order_id": oid,
                "container_visit_id": cvisit_id,
                "sim_time_ms": sim_ms,
                "payload": pdict,
            }
            legs = (pdict.get("data") or {}).get("legs") or []
            if isinstance(legs, list):
                for leg in legs:
                    if isinstance(leg, dict) and leg.get("id") is not None:
                        leg_meta_by_id[int(leg["id"])] = leg

        order_ids = set(orders_by_id.keys())

        execution_contexts: list[dict[str, Any]] = []
        if epoch:
            cur.execute(
                """
                SELECT e.occurred_at, e.event_id, e.payload, r.received_at
                  FROM uns_event e
                  LEFT JOIN uns_raw r
                    ON r.reset_epoch = e.reset_epoch
                   AND r.dedup_key = 'evt:' || e.event_id::text
                 WHERE e.reset_epoch = %(reset_epoch)s
                   AND e.schema = 'scms.site.execution-context.v1'
                 ORDER BY e.occurred_at ASC, e.event_id ASC
                """,
                {"reset_epoch": epoch},
            )
            for occ, ev_id, payload, received in cur.fetchall():
                pdict = _as_dict(payload)
                execution_contexts.append({
                    "occurred_at": occ,
                    "received_at": received,
                    "event_id": str(ev_id),
                    "data": pdict.get("data") if isinstance(pdict.get("data"), dict) else {},
                })

        exec_events: list[dict[str, Any]] = []
        if order_ids or box_ids:
            cur.execute(
                """
                SELECT e.order_id, e.leg_id, e.che_id, e.container_visit_id, e.event_name, e.sim_time_ms, e.occurred_at, e.payload, r.received_at
                  FROM uns_event e
                  LEFT JOIN uns_raw r
                    ON r.reset_epoch = e.reset_epoch
                   AND r.dedup_key = 'evt:' || e.event_id::text
                 WHERE e.reset_epoch = %(reset_epoch)s
                   AND e.schema = 'scms.execution.event.v1'
                   AND (
                     order_id = ANY(%(order_ids)s)
                     OR container_visit_id = ANY(%(box_ids)s)
                   )
                 ORDER BY sim_time_ms NULLS LAST, occurred_at
                """,
                {
                    "reset_epoch": epoch,
                    "order_ids": list(order_ids) or [-1],
                    "box_ids": list(box_ids) or [-1],
                },
            )
            for oid, lid, cid, cvid, ev_name, sim_ms, occ, payload, received in cur.fetchall():
                pdict = _as_dict(payload)
                exec_events.append({
                    "order_id": int(oid) if oid is not None else None,
                    "leg_id": int(lid) if lid is not None else None,
                    "che_id": int(cid) if cid is not None else None,
                    "container_visit_id": int(cvid) if cvid is not None else None,
                    "event_name": ev_name,
                    "sim_time_ms": sim_ms,
                    "occurred_at": occ,
                    "received_at": received,
                    "payload": pdict,
                    "che_name": _extract_che_name(pdict),
                })

        che_ids: set[int] = {e["che_id"] for e in exec_events if e["che_id"] is not None}
        if order_ids or box_ids:
            cur.execute(
                """
                SELECT DISTINCT che_id
                  FROM che_state_transition
                 WHERE reset_epoch = %(reset_epoch)s
                   AND (
                     order_id = ANY(%(order_ids)s)
                     OR container_visit_id = ANY(%(box_ids)s)
                   )
                """,
                {
                    "reset_epoch": epoch,
                    "order_ids": list(order_ids) or [-1],
                    "box_ids": list(box_ids) or [-1],
                },
            )
            che_ids.update(int(r[0]) for r in cur.fetchall() if r[0] is not None)

        state_spans: list[dict[str, Any]] = []
        session_ids: set[str] = set()
        if che_ids:
            cur.execute(
                """
                SELECT
                  che_id,
                  che_name,
                  work_state,
                  prev_work_state,
                  sim_time_ms,
                  lead(sim_time_ms) OVER (
                    PARTITION BY che_id
                    ORDER BY sim_time_ms NULLS LAST, sim_event_seq NULLS LAST, occurred_at
                  ) AS end_sim_time_ms,
                  order_id,
                  leg_id,
                  container_visit_id,
                  session_id
                FROM che_state_transition
                WHERE reset_epoch = %(reset_epoch)s
                  AND che_id = ANY(%(che_ids)s)
                ORDER BY che_id, sim_time_ms NULLS LAST, sim_event_seq NULLS LAST, occurred_at
                """,
                {"reset_epoch": epoch, "che_ids": list(che_ids)},
            )
            for (
                cid, cname, wstate, prev_state, s_ms, e_ms, oid, lid, cvid, sess_id,
            ) in cur.fetchall():
                if sess_id:
                    session_ids.add(str(sess_id))
                state_spans.append({
                    "che_id": int(cid),
                    "che_name": cname,
                    "work_state": wstate,
                    "prev_work_state": prev_state,
                    "sim_time_ms": s_ms,
                    "end_sim_time_ms": e_ms,
                    "order_id": int(oid) if oid is not None else None,
                    "leg_id": int(lid) if lid is not None else None,
                    "container_visit_id": int(cvid) if cvid is not None else None,
                    "session_id": sess_id,
                })

    timing_profile = _detect_timing_profile(conn, epoch, session_ids)
    is_fast = timing_profile == "fast"
    representative = False if is_fast else (True if timing_profile == "realistic" else None)
    profile_label = "fast profile, not representative" if is_fast else None

    visit_state_spans = [
        s for s in state_spans
        if (s["order_id"] is not None and s["order_id"] in order_ids)
        or (s["container_visit_id"] is not None and s["container_visit_id"] in box_ids)
    ]
    all_sim_ms = [
        e["sim_time_ms"] for e in exec_events if e["sim_time_ms"] is not None
    ] + [
        s["sim_time_ms"] for s in visit_state_spans if s["sim_time_ms"] is not None
    ] + [
        s["end_sim_time_ms"] for s in visit_state_spans if s["end_sim_time_ms"] is not None
    ] + [
        r[2] for r in cvisit_rows if r[2] is not None
    ]
    start_sim_ms = min(all_sim_ms) if all_sim_ms else None
    end_sim_ms = max(all_sim_ms) if all_sim_ms else None

    events_by_leg: dict[tuple[int | None, int | None], list[dict[str, Any]]] = defaultdict(list)
    order_excluded_reason: dict[int, str] = {}
    for ev in exec_events:
        events_by_leg[(ev["order_id"], ev["leg_id"])].append(ev)
        if ev["event_name"] in ("order_cancelled", "order_failed") and ev["order_id"] is not None:
            order_excluded_reason[ev["order_id"]] = EXCLUDED_REASON_BY_EVENT[ev["event_name"]]

    qc_spans = [s for s in state_spans if _is_qc_leg(s["che_name"], None)]
    tt_spans_by_che: dict[int, list[dict[str, Any]]] = defaultdict(list)
    tt_spans_by_order: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s in state_spans:
        if _is_tt_name(s["che_name"]):
            tt_spans_by_che[s["che_id"]].append(s)
            if s["order_id"] is not None:
                tt_spans_by_order[s["order_id"]].append(s)

    qc_moves: list[dict[str, Any]] = []
    scored_pairs: list[tuple[float, float]] = []
    scored_actuals: list[float] = []
    fallback_count = 0
    above_standard_count = 0
    qc_excluded_count = 0
    recorded_waits_s: list[float] = []
    any_wait_source = False
    wait_cause_acc: dict[tuple[str | None, str], dict[str, Any]] = {}

    for (oid, lid), leg_events in sorted(
        events_by_leg.items(),
        key=lambda kv: (kv[0][0] if kv[0][0] is not None else -1, kv[0][1] if kv[0][1] is not None else -1),
    ):
        che_name = next((e["che_name"] for e in leg_events if e["che_name"]), None)
        che_id = next((e["che_id"] for e in leg_events if e["che_id"] is not None), None)
        cvid = next((e["container_visit_id"] for e in leg_events if e["container_visit_id"] is not None), None)
        leg_meta = leg_meta_by_id.get(lid) if lid is not None else None
        leg_kind = leg_meta.get("leg_kind") if isinstance(leg_meta, dict) else None
        if not _is_qc_leg(che_name, leg_kind):
            continue

        order_entry = orders_by_id.get(oid) if oid is not None else None
        order_payload = order_entry["payload"] if order_entry else None
        move_type = _move_type_from_leg_kind(leg_kind)

        excluded_reason: str | None = None
        if oid is not None and oid in order_excluded_reason:
            excluded_reason = order_excluded_reason[oid]
        if excluded_reason is None:
            for ev in leg_events:
                if ev["event_name"] in EXCLUDED_EXECUTION_EVENTS:
                    excluded_reason = EXCLUDED_REASON_BY_EVENT[ev["event_name"]]
                    break
                data = (ev["payload"] or {}).get("data")
                if isinstance(data, dict) and (data.get("is_hatch_cover") or data.get("move_type") == "hatch_cover"):
                    excluded_reason = "hatch_cover"
                    break

        if excluded_reason is not None:
            qc_excluded_count += 1
            qc_moves.append({
                "order_id": oid,
                "leg_id": lid,
                "container_visit_id": cvid,
                "che_id": che_id,
                "crane": che_name,
                "move_type": move_type,
                "excluded": True,
                "excluded_reason": excluded_reason,
                "t_ideal_s": None,
                "t_actual_s": None,
                "p": None,
                "above_standard": False,
                "above_standard_flag": None,
                "ideal_source": None,
                "fallback_warning": False,
                "fallback_warning_text": None,
                "assumption_flags": [],
                "wait_s": None,
                "wait_cause_che": None,
                "wait_cause_kind": None,
                "wait_phase": None,
                "segments": [],
                "deltas": None,
                "crane_controlled_s": None,
            })
            continue

        start_ms = next(
            (e["sim_time_ms"] for e in leg_events if e["event_name"] == "leg_started" and e["sim_time_ms"] is not None),
            None,
        )
        picked_ms = next(
            (e["sim_time_ms"] for e in leg_events if e["event_name"] == "container_picked_up" and e["sim_time_ms"] is not None),
            None,
        )
        end_ms = max(
            (
                e["sim_time_ms"]
                for e in leg_events
                if e["event_name"] in ("leg_completed", "container_dropped", "container_transferred")
                and e["sim_time_ms"] is not None
            ),
            default=None,
        )
        t_actual_s = (
            round((end_ms - start_ms) / 1000.0, 2)
            if start_ms is not None and end_ms is not None and end_ms >= start_ms
            else None
        )

        ideal_res, move_type = _resolve_qc_leg_ideal(order_payload, leg_meta, leg_events, move_type)

        if ideal_res.ideal_source == "fallback":
            fallback_count += 1

        wait_s, wait_cause_che, wait_cause_kind, wait_phase, move_has_wait_src = _compute_qc_wait_for_move(
            qc_spans=qc_spans,
            tt_spans_by_order=tt_spans_by_order,
            order_id=oid,
            leg_id=lid,
            picked_up_sim_ms=picked_ms,
            exec_events=leg_events,
        )
        if move_has_wait_src and wait_s is not None:
            any_wait_source = True
            recorded_waits_s.append(wait_s)
            if wait_s > 0.0:
                key = (wait_cause_che, wait_cause_kind or "unknown")
                if key not in wait_cause_acc:
                    wait_cause_acc[key] = {
                        "wait_cause_che": key[0],
                        "wait_cause_kind": key[1],
                        "wait_s": 0.0,
                        "moves": 0,
                    }
                wait_cause_acc[key]["wait_s"] = round(wait_cause_acc[key]["wait_s"] + wait_s, 2)
                wait_cause_acc[key]["moves"] += 1

        crane_controlled_s = (
            round(max(0.0, t_actual_s - wait_s), 2)
            if t_actual_s is not None and wait_s is not None
            else None
        )

        if is_fast:
            p_val, above_std = None, False
        else:
            p_val, above_std = compute_move_performance(ideal_res.t_ideal_s, t_actual_s)

        if above_std:
            above_standard_count += 1

        if t_actual_s is not None and t_actual_s > 0.0:
            scored_actuals.append(t_actual_s)
            if not is_fast:
                scored_pairs.append((ideal_res.t_ideal_s, t_actual_s))

        qc_moves.append({
            "order_id": oid,
            "leg_id": lid,
            "container_visit_id": cvid,
            "che_id": che_id,
            "crane": che_name,
            "move_type": move_type,
            "excluded": False,
            "excluded_reason": None,
            "t_ideal_s": ideal_res.t_ideal_s,
            "t_actual_s": t_actual_s,
            "p": p_val,
            "above_standard": above_std,
            "above_standard_flag": ABOVE_STANDARD_WARNING if above_std else None,
            "ideal_source": ideal_res.ideal_source,
            "fallback_warning": ideal_res.fallback_warning,
            "fallback_warning_text": ideal_res.fallback_warning_text,
            "assumption_flags": list(ideal_res.assumption_flags),
            "wait_s": wait_s,
            "wait_cause_che": wait_cause_che,
            "wait_cause_kind": wait_cause_kind,
            "wait_phase": wait_phase,
            "segments": list(ideal_res.segments),
            "deltas": ideal_res.deltas,
            "crane_controlled_s": crane_controlled_s,
        })

    scored_moves = sum(1 for m in qc_moves if not m["excluded"])
    if is_fast:
        qc_perf, sum_ideal_s, sum_actual_s = None, None, None
        qc_reason: str | None = "fast_profile_not_representative"
    elif not scored_pairs:
        qc_perf, sum_ideal_s, sum_actual_s = None, None, None
        qc_reason = "no_data" if scored_moves == 0 else "missing_cycle_times"
    else:
        qc_perf, sum_ideal_s, sum_actual_s = compute_rollup_performance(scored_pairs)
        qc_reason = None

    effective_mean_ideal = (
        round(sum_ideal_s / len(scored_pairs), 2)
        if sum_ideal_s is not None and scored_pairs
        else None
    )
    mean_cycle_s = round(sum(scored_actuals) / len(scored_actuals), 2) if scored_actuals else None
    implied_moves_per_h = (
        round(3600.0 / mean_cycle_s, 2) if mean_cycle_s and mean_cycle_s > 0.0 else None
    )

    if any_wait_source:
        total_wait_s: float | None = round(sum(recorded_waits_s), 2)
        wait_reason: str | None = None
        wait_attribution_source = "events"
    else:
        total_wait_s = None
        wait_reason = "wait_phases_not_recorded"
        wait_attribution_source = "none"

    wait_by_cause = sorted(
        wait_cause_acc.values(),
        key=lambda item: (-item["wait_s"], item["wait_cause_che"] or ""),
    )

    qc_oee: dict[str, Any] = {
        "value": qc_perf,
        "performance": qc_perf,
        "reason": qc_reason,
        "sum_ideal_s": sum_ideal_s,
        "sum_actual_s": sum_actual_s,
        "effective_mean_ideal_cycle_s": effective_mean_ideal,
        "ideal_label": IDEAL_SHORT_LABEL,
        "definition": K8_DEFINITION_TEXT,
        "availability": "not_yet_measured",
        "quality": "not_yet_measured",
        "actual_basis": ACTUAL_BASIS,
        "wait_s": total_wait_s,
        "wait_reason": wait_reason,
        "wait_by_cause": wait_by_cause,
        "wait_attribution_source": wait_attribution_source,
        "speed_basis": SPEED_BASIS,
        "formula_version": FORMULA_VERSION,
        "fallback_ideal_s": int(FALLBACK_IDEAL_S),
        "fallback_policy": FALLBACK_POLICY,
        "fallback_count": fallback_count,
        "fallback_warning": fallback_count > 0,
        "fallback_warning_text": format_fallback_warning_text(fallback_count),
        "above_standard_count": above_standard_count,
        "above_standard_warning": ABOVE_STANDARD_WARNING if above_standard_count > 0 else None,
        "excluded_count": qc_excluded_count,
        "cycle_s": mean_cycle_s,
        "implied_moves_per_h": implied_moves_per_h,
        "moves": scored_moves,
    }

    bucket_totals: dict[str, float] = {f"B{i}": 0.0 for i in range(8)}
    tail_idle_total = 0.0
    tt_jobs: list[dict[str, Any]] = []
    tt_excluded_count = 0
    has_tt_states = bool(tt_spans_by_che)

    idle_before_by_job: dict[tuple[int, int | None], float] = {}
    for che_id, spans in tt_spans_by_che.items():
        pending_idle_s = 0.0
        last_order_id: int | None = None
        for s in spans:
            if s["sim_time_ms"] is None or s["end_sim_time_ms"] is None or s["end_sim_time_ms"] < s["sim_time_ms"]:
                continue
            dur_s = (s["end_sim_time_ms"] - s["sim_time_ms"]) / 1000.0
            ws = s["work_state"]
            if ws == "idle":
                pending_idle_s += dur_s
                continue
            if s["order_id"] is not None:
                if pending_idle_s > 0.0 and s["order_id"] in order_ids:
                    key = (che_id, s["order_id"])
                    idle_before_by_job[key] = round(idle_before_by_job.get(key, 0.0) + pending_idle_s, 2)
                pending_idle_s = 0.0
                last_order_id = s["order_id"]
            else:
                if pending_idle_s > 0.0 and last_order_id in order_ids:
                    tail_idle_total = round(tail_idle_total + pending_idle_s, 2)
                pending_idle_s = 0.0
                last_order_id = None
        if pending_idle_s > 0.0 and last_order_id in order_ids:
            tail_idle_total = round(tail_idle_total + pending_idle_s, 2)

    for (oid, lid), leg_events in sorted(
        events_by_leg.items(),
        key=lambda kv: (kv[0][0] if kv[0][0] is not None else -1, kv[0][1] if kv[0][1] is not None else -1),
    ):
        che_name = next((e["che_name"] for e in leg_events if e["che_name"]), None)
        che_id = next((e["che_id"] for e in leg_events if e["che_id"] is not None), None)
        if not _is_tt_name(che_name):
            continue

        exc_reason: str | None = order_excluded_reason.get(oid) if oid is not None else None
        if exc_reason is None:
            for ev in leg_events:
                if ev["event_name"] in EXCLUDED_EXECUTION_EVENTS:
                    exc_reason = EXCLUDED_REASON_BY_EVENT[ev["event_name"]]
                    break

        b_map = {"B4": 0.0, "B5": 0.0, "B6": 0.0, "B7": 0.0}
        job_has_spans = False
        if che_id is not None:
            for s in tt_spans_by_che.get(che_id, []):
                if s["order_id"] != oid:
                    continue
                if s["sim_time_ms"] is None or s["end_sim_time_ms"] is None or s["end_sim_time_ms"] < s["sim_time_ms"]:
                    continue
                code = TT_BUCKET_STATE_MAP.get(s["work_state"])
                if code:
                    b_map[code] = round(b_map[code] + (s["end_sim_time_ms"] - s["sim_time_ms"]) / 1000.0, 2)
                    job_has_spans = True

        started_ms = next(
            (e["sim_time_ms"] for e in leg_events if e["event_name"] == "leg_started" and e["sim_time_ms"] is not None),
            None,
        )
        h2_ms = next(
            (
                e["sim_time_ms"]
                for e in reversed(leg_events)
                if e["event_name"] in ("container_transferred", "leg_completed") and e["sim_time_ms"] is not None
            ),
            None,
        )
        idle_before_s = idle_before_by_job.get((che_id, oid), 0.0) if che_id is not None else 0.0
        if exc_reason is not None:
            tt_excluded_count += 1
            if started_ms is not None and h2_ms is not None and h2_ms >= started_ms:
                bucket_totals["B0"] = round(bucket_totals["B0"] + (h2_ms - started_ms) / 1000.0, 2)
            elif job_has_spans:
                bucket_totals["B0"] = round(bucket_totals["B0"] + sum(b_map.values()), 2)
        else:
            bucket_totals["B3"] = round(bucket_totals["B3"] + idle_before_s, 2)
            for code, secs in b_map.items():
                bucket_totals[code] = round(bucket_totals[code] + secs, 2)

        if started_ms is not None and h2_ms is not None and h2_ms >= started_ms:
            net_cycle_s: float | None = round((h2_ms - started_ms) / 1000.0, 2)
        elif job_has_spans:
            net_cycle_s = round(sum(b_map.values()), 2)
        else:
            net_cycle_s = None

        gross_cycle_s = round(idle_before_s + net_cycle_s, 2) if net_cycle_s is not None else None
        tt_jobs.append({
            "tt": che_name,
            "che_id": che_id,
            "order_id": oid,
            "leg_id": lid,
            "idle_before_s": idle_before_s if has_tt_states else None,
            "b4_s": b_map["B4"] if job_has_spans else None,
            "b5_s": b_map["B5"] if job_has_spans else None,
            "b6_s": b_map["B6"] if job_has_spans else None,
            "b7_s": b_map["B7"] if job_has_spans else None,
            "net_cycle_s": net_cycle_s,
            "gross_cycle_s": gross_cycle_s,
            "excluded": exc_reason is not None,
            "excluded_reason": exc_reason,
        })

    tt_buckets = [
        {"code": "B0", "label": TT_BUCKET_LABELS["B0"], "seconds": round(bucket_totals["B0"], 2), "measured": True},
        {"code": "B1", "label": TT_BUCKET_LABELS["B1"], "seconds": 0, "measured": False},
        {"code": "B2", "label": TT_BUCKET_LABELS["B2"], "seconds": 0, "measured": False},
        {"code": "B3", "label": TT_BUCKET_LABELS["B3"], "seconds": round(bucket_totals["B3"], 2) if has_tt_states else None, "measured": True},
        {"code": "B4", "label": TT_BUCKET_LABELS["B4"], "seconds": round(bucket_totals["B4"], 2) if has_tt_states else None, "measured": True},
        {"code": "B5", "label": TT_BUCKET_LABELS["B5"], "seconds": round(bucket_totals["B5"], 2) if has_tt_states else None, "measured": True},
        {"code": "B6", "label": TT_BUCKET_LABELS["B6"], "seconds": round(bucket_totals["B6"], 2) if has_tt_states else None, "measured": True},
        {"code": "B7", "label": TT_BUCKET_LABELS["B7"], "seconds": round(bucket_totals["B7"], 2) if has_tt_states else None, "measured": True},
    ]

    active_tt_s = bucket_totals["B4"] + bucket_totals["B5"] + bucket_totals["B6"] + bucket_totals["B7"]
    tt_denom_s = active_tt_s + bucket_totals["B3"]
    tt_u = round(active_tt_s / tt_denom_s, 4) if has_tt_states and tt_denom_s > 0.0 else None

    tt_oee = {
        "gross": None,
        "u": tt_u,
        "pc": None,
        "pc_reason": "tt_ideal_cycle_not_defined",
        "availability": "not_yet_measured",
        "quality": "not_yet_measured",
        "net_cycle_label": "TT Net Cycle Time",
        "excluded_count": tt_excluded_count,
        "reason": None if has_tt_states else "no_data",
    }

    latest_cvisit_status: dict[int, tuple[str | None, int | None]] = {}
    yard_entry_sim: dict[int, int] = {}
    for entity_id, ev_name, sim_ms, _rev, _occ in cvisit_rows:
        if entity_id is None:
            continue
        vid = int(entity_id)
        latest_cvisit_status[vid] = (ev_name, sim_ms)
        if ev_name in YARD_DWELL_STATUSES and sim_ms is not None and vid not in yard_entry_sim:
            yard_entry_sim[vid] = sim_ms

    dwell_values = [
        (end_sim_ms - yard_entry_sim[vid]) / 1000.0
        for vid, (status_name, _sms) in latest_cvisit_status.items()
        if status_name in YARD_DWELL_STATUSES and vid in yard_entry_sim and end_sim_ms is not None and end_sim_ms >= yard_entry_sim[vid]
    ]
    dwell_so_far_s = round(sum(dwell_values) / len(dwell_values), 2) if dwell_values else None

    companions = {
        "dwell_so_far_s": dwell_so_far_s,
        "dwell_so_far_count": len(dwell_values),
        "scripted_truck_turn_time_s": None,
        "scripted_truck_turn_time_label": "scripted truck",
        "telemetry": None,
        "tt_fuel_rates_realistic": dict(TT_FUEL_RATES_REALISTIC),
    }

    rtg_oee, rtg_moves = compute_rtg_kpis(
        events_by_leg=events_by_leg,
        leg_meta_by_id=leg_meta_by_id,
        orders_by_id=orders_by_id,
        order_excluded_reason=order_excluded_reason,
        excluded_events=EXCLUDED_EXECUTION_EVENTS,
        excluded_reason_by_event=EXCLUDED_REASON_BY_EVENT,
        state_spans=state_spans,
        tt_spans_by_order=tt_spans_by_order,
        is_fast=is_fast,
        execution_contexts=execution_contexts,
    )

    payload: dict[str, Any] = {
        "meta": {
            "reset_epoch": epoch,
            "carrier_visit_id": visit_id,
            "timing_profile": timing_profile,
            "representative": representative,
            "profile_label": profile_label,
            "computed_at_sim_ms": end_sim_ms,
            "period": {
                "start_sim_ms": start_sim_ms,
                "end_sim_ms": end_sim_ms,
            },
        },
        "qc_oee": qc_oee,
        "qc_moves": qc_moves,
        "rtg_oee": rtg_oee,
        "rtg_moves": rtg_moves,
        "tt_oee": tt_oee,
        "tt_buckets": tt_buckets,
        "tail_idle_s": tail_idle_total if has_tt_states else None,
        "tt_jobs": tt_jobs,
        "companions": companions,
    }
    if not qc_moves and not tt_jobs:
        payload["reason"] = "no_data"
    return payload, _compute_etag(payload)
