"""RTG OEE (Performance) for the Analytics KPI payload (KG / KPI iteration 2, slice S1).

Contract: vault ``Dev Team Notes/Design/BE-rtg-oee-contract-2026-12-27.md``.
Follows the QC scoring pattern (D-139 / D-140): per-move ideal, wait shown beside
P, causing machine, 60 s fallback with a visible warning. RTG geometry is derived
from the RTG leg's ``destination_position_code`` on ``scms.order.released.v1``
unless an explicit ``move_context`` is present.

This module only reads data already loaded by ``analytics_kpis`` and never
changes QC results.
"""
from __future__ import annotations

import re
from typing import Any

from .oee_ideal_cycle import (
    ABOVE_STANDARD_WARNING,
    ACTUAL_BASIS,
    FALLBACK_IDEAL_S,
    FALLBACK_POLICY,
    FORMULA_VERSION,
    IDEAL_SHORT_LABEL,
    K8_DEFINITION_TEXT,
    SPEED_BASIS,
    IdealCycleResult,
    MoveGeometryContext,
    compute_ideal_cycle,
    compute_move_performance,
    compute_rollup_performance,
    format_fallback_warning_text,
    normalize_wait_attribution,
)

# --- T_actual boundary (D-152) -------------------------------------------------
# D-152 settles the RTG cycle boundary: T_actual starts at leg_started (the
# beginning of gantry_to_bay positioning) and runs to completion (end of
# hoist_clear), and the ideal includes the matching distance-based gantry
# segment and empty trolley return.
# BOUNDARY_LEG_STARTED: leg_started -> completion (D-152 default).
# BOUNDARY_AFTER_POSITIONING: kept isolated for boundary-coupling tests only;
#   removes the gantry segment from the ideal to match the shifted window.
BOUNDARY_LEG_STARTED = "leg_started"
BOUNDARY_AFTER_POSITIONING = "after_positioning"
RTG_ACTUAL_BOUNDARY = BOUNDARY_LEG_STARTED

# RTG pick from the TT is recorded as container_transferred (RTG legs have no
# container_picked_up). Used as the pick marker for wait_phase.
RTG_PICK_EVENT = "container_transferred"

_SLOT_DOT = re.compile(r"^([A-Za-z][A-Za-z0-9]*)\.([0-9A-Za-z]+)\.([0-9]+)\.([0-9]+)$")
_SLOT_DASH = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-([0-9A-Za-z]+)-([0-9]+)-([0-9]+)$")

# RTG leg end: leg_completed or container_dropped. Unlike QC, the RTG leg's
# container_transferred is the pick from the TT (mid-cycle), so it is not an end.
END_EVENTS = ("leg_completed", "container_dropped")


def is_rtg_name(che_name: str | None) -> bool:
    return bool(che_name and che_name.upper().startswith("RTG"))


def parse_yard_slot_code(code: Any) -> dict[str, Any] | None:
    """``BLOCK01.5.1.01`` / ``BLOCK01-03-02-1`` -> block, bay label, row, tier.

    Strict: exactly four parts, numeric row and tier >= 1. Lane codes
    (``BLOCK01-TL.01``), dummy slots (``BLOCK01-DUMMY-03``), letter rows and
    malformed codes return None so the move falls back; nothing defaults to
    row 1 tier 1.
    """
    if not isinstance(code, str):
        return None
    cleaned = code.strip()
    found = _SLOT_DOT.match(cleaned) or _SLOT_DASH.match(cleaned)
    if found is None:
        return None
    if found.group(2).upper() in ("TL", "DUMMY"):
        return None
    row, tier = int(found.group(3)), int(found.group(4))
    if row < 1 or tier < 1:
        return None
    return {
        "block": found.group(1),
        "bay_label": found.group(2),
        "row": row,
        "tier": tier,
    }


def bay_label_index(label: Any) -> tuple[int, str] | None:
    """Physical bay index (1-based) and numbering kind for a bay label.

    Odd numeric labels (1, 3, 5...) are odd numbering: index = (label + 1) // 2.
    Even numeric labels only occur with sequential numbering (or as a 40' even
    bay, which is not mapped in v1): index = label.
    Letter labels (A, B, ... Z, AA...) are letter numbering: index = base-26.
    """
    if not isinstance(label, str):
        return None
    text = label.strip().upper()
    if not text:
        return None
    if text.isdigit():
        value = int(text)
        if value < 1:
            return None
        if value % 2 == 1:
            return (value + 1) // 2, "odd_or_sequential"
        return value, "sequential"
    if text.isalpha() and text.isascii():
        index = 0
        for ch in text:
            index = index * 26 + (ord(ch) - 64)
        return index, "letters"
    return None


_NAMING_NUMBERS = frozenset({"1,2,3...", "NUMBERS"})
_NAMING_ODD_NUMBERS = frozenset({"1,3,5...", "ODD_NUMBERS"})
_NAMING_LETTERS = frozenset({"A,B,C...", "LETTERS"})

# Default RTG row-1 trolley offset (D-139 / D-152 §4a): lane to row 1 = 4.0 m,
# row pitch = 2.8 m. Used for empty trolley return and normal dummy/unreadable legs.
RTG_LANE_TO_ROW1_M = 4.0
RTG_ROW_PITCH_M = 2.8


def rtg_row_offset_m(row: int) -> float:
    return RTG_LANE_TO_ROW1_M + max(0, int(row) - 1) * RTG_ROW_PITCH_M


def _ascii_letters_index(text: Any) -> int | None:
    if not isinstance(text, str):
        return None
    cleaned = text.strip().upper()
    if not cleaned or not (cleaned.isalpha() and cleaned.isascii()):
        return None
    idx = 0
    for ch in cleaned:
        idx = idx * 26 + (ord(ch) - 64)
    return idx


def _positive_int(text: Any) -> int | None:
    if isinstance(text, bool) or text is None:
        return None
    cleaned = str(text).strip()
    if not cleaned or not cleaned.isdigit():
        return None
    val = int(cleaned)
    return val if val >= 1 else None


def bay_position_for_naming(
    label: Any,
    bay_naming: str | None,
    initial_bay: str | None = "1",
) -> float | None:
    """Physical bay position under explicit bay_naming and initial_bay (D-152).

    On odd numbering (``1,3,5...``), an even 40 ft label sits halfway between
    its two odd neighbours (D-115), giving a half-integer position (x.5).
    """
    if not isinstance(label, str) or not isinstance(bay_naming, str):
        return None
    naming = bay_naming.strip()
    init_text = (initial_bay or "1").strip() if isinstance(initial_bay, str) else "1"
    if not init_text:
        init_text = "1"
    if naming in _NAMING_LETTERS:
        idx = _ascii_letters_index(label)
        if idx is None:
            return None
        init_idx = _ascii_letters_index(init_text) or 1
        return float(idx - init_idx + 1)
    if naming in _NAMING_NUMBERS:
        val = _positive_int(label)
        if val is None:
            return None
        init_val = _positive_int(init_text) or 1
        return float(val - init_val + 1)
    if naming in _NAMING_ODD_NUMBERS:
        val = _positive_int(label)
        if val is None:
            return None
        init_val = _positive_int(init_text) or 1
        return float(val - init_val) / 2.0 + 1.0
    return None


def bay_steps(
    prev_label: str,
    label: str,
    *,
    bay_naming: str | None = None,
    initial_bay: str | None = None,
) -> float | None:
    """Bay steps between two bay labels of the same block, on the physical bay index.

    D-152: uses explicit ``bay_naming`` + ``initial_bay`` when provided (returning
    fractional steps such as 0.5 for even 40 ft bays on odd-numbered blocks),
    and falls back to label inference when ``bay_naming`` is missing.
    Returns None when the labels cannot be placed on one physical index scale.
    """
    if isinstance(bay_naming, str) and bay_naming.strip() in (
        _NAMING_NUMBERS | _NAMING_ODD_NUMBERS | _NAMING_LETTERS
    ):
        pos_a = bay_position_for_naming(prev_label, bay_naming, initial_bay or "1")
        pos_b = bay_position_for_naming(label, bay_naming, initial_bay or "1")
        if pos_a is None or pos_b is None:
            return None
        return abs(pos_a - pos_b)

    a = bay_label_index(prev_label)
    b = bay_label_index(label)
    if a is None or b is None:
        return None
    kinds = {a[1], b[1]}
    if "letters" in kinds and len(kinds) > 1:
        return None
    if "sequential" in kinds:
        # An even label means sequential numbering, so odd labels are their own index.
        return float(abs(int(prev_label) - int(label)))
    return float(abs(a[0] - b[0]))


def select_execution_context(
    contexts: list[dict[str, Any]] | None,
    move_occurred_at: Any,
    move_received_at: Any = None,
) -> dict[str, Any] | None:
    """Pick the latest execution-context event at or before the move (D-152, TL n-1).

    When the Historian received_at is available for the move and for every
    context event in the epoch, compare on that common clock: the move's
    occurred_at is sim-clock stamped by OES and runs ahead of wall time at
    time scale > 1, while the context occurred_at is MiniTOS wall time.
    Otherwise compare producer occurred_at. If no event in the epoch is
    earlier than the move, fall back to the earliest in the epoch.
    """
    if not contexts:
        return None
    use_received = move_received_at is not None and all(c.get("received_at") is not None for c in contexts)
    key = "received_at" if use_received else "occurred_at"
    move_time = move_received_at if use_received else move_occurred_at
    ordered = sorted(
        contexts,
        key=lambda c: (c.get(key) is None, c.get(key) or c.get("occurred_at"), str(c.get("event_id") or "")),
    )
    if move_time is None:
        return ordered[0]
    chosen = None
    for ctx in ordered:
        stamp = ctx.get(key)
        if stamp is not None and stamp <= move_time:
            chosen = ctx
    return chosen if chosen is not None else ordered[0]


def _context_block_meta(exec_ctx: dict[str, Any] | None, block_code: str | None) -> dict[str, Any] | None:
    if not exec_ctx or not block_code:
        return None
    grids = (exec_ctx.get("data") or {}).get("storage_grids")
    if not isinstance(grids, list):
        return None
    target = block_code.strip().upper()
    for grid in grids:
        if isinstance(grid, dict) and str(grid.get("code") or "").strip().upper() == target:
            return grid
    return None


def _context_lift_speeds(
    exec_ctx: dict[str, Any] | None,
    *,
    che_id: int | None,
    che_name: str | None,
) -> tuple[float | None, float | None]:
    if not exec_ctx:
        return None, None
    entries = (exec_ctx.get("data") or {}).get("rtg_lift_speeds")
    if not isinstance(entries, list):
        return None, None
    name_key = che_name.strip().upper() if isinstance(che_name, str) else None
    matched = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if che_id is not None and entry.get("che_id") == che_id:
            matched = entry
            break
        if name_key and str(entry.get("che_name") or "").strip().upper() == name_key:
            matched = entry
    if matched is None:
        return None, None
    empty = matched.get("lift_empty_m_per_min")
    laden = matched.get("lift_laden_m_per_min")
    e_val = float(empty) if isinstance(empty, (int, float)) and not isinstance(empty, bool) and empty > 0 else None
    l_val = float(laden) if isinstance(laden, (int, float)) and not isinstance(laden, bool) and laden > 0 else None
    return e_val, l_val


def _is_positioning_skip_only(
    *,
    excluded: bool,
    oid: int | None,
    order_excluded_reason: dict[int, str],
    leg_events: list[dict[str, Any]],
) -> bool:
    """True when an excluded RTG leg had only an rtg_positioning skip (PR #215).

    In Godot PR #215, a positioning skip restores prev_bay (was_skipped=true)
    but lets the leg complete its normal drop and keep the real set-down
    trolley offset (skip_parked=false). Cancel, failure and rtg_drop skip park
    the spreader at the lane (0.0 m).
    """
    if not excluded:
        return False
    if oid is not None and order_excluded_reason.get(oid) in (
        "order_cancelled",
        "order_failed",
        "simulator_failure",
    ):
        return False
    has_pos_skip = False
    for ev in leg_events:
        name = ev.get("event_name")
        data = (ev.get("payload") or {}).get("data") or {}
        if name in ("order_cancelled", "leg_failed", "order_failed", "handoff_exception", "leg_exception"):
            return False
        if name in ("container_dropped", "leg_completed") and data.get("synthetic") is True:
            return False
        if name == "step_skipped":
            step = data.get("skipped_step")
            if step == "rtg_positioning":
                has_pos_skip = True
            else:
                return False
    return has_pos_skip


def _explicit_rtg_context(order_payload, leg_meta, leg_events) -> MoveGeometryContext | None:
    raw = None
    if isinstance(leg_meta, dict) and isinstance(leg_meta.get("move_context"), dict):
        raw = leg_meta["move_context"]
    if raw is None:
        for ev in leg_events:
            data = (ev["payload"] or {}).get("data")
            if isinstance(data, dict) and isinstance(data.get("move_context"), dict):
                raw = data["move_context"]
                break
    if raw is None and isinstance(order_payload, dict):
        data = order_payload.get("data")
        if isinstance(data, dict):
            order_obj = data.get("order")
            if isinstance(order_obj, dict) and isinstance(order_obj.get("move_context"), dict):
                raw = order_obj["move_context"]
    if raw is None:
        return None
    return MoveGeometryContext.from_mapping(raw, default_crane_type="RTG")


def _dropped_position_id(leg_events) -> int | None:
    for ev in leg_events:
        if ev["event_name"] == "container_dropped":
            data = (ev["payload"] or {}).get("data")
            if isinstance(data, dict) and type(data.get("position_id")) is int:
                return data["position_id"]
    return None


def _leg_spans(spans, order_id, leg_id, state):
    return [
        s for s in spans
        if s["work_state"] == state
        and s["order_id"] == order_id
        and (leg_id is None or s["leg_id"] is None or s["leg_id"] == leg_id)
        and s["sim_time_ms"] is not None
        and s["end_sim_time_ms"] is not None
        and s["end_sim_time_ms"] >= s["sim_time_ms"]
    ]


def rtg_actual_window(leg_events, positioning_spans, boundary: str) -> tuple[int | None, int | None]:
    """Return (start_ms, end_ms) of the RTG actual cycle for ``boundary``."""
    start_ms = next(
        (e["sim_time_ms"] for e in leg_events if e["event_name"] == "leg_started" and e["sim_time_ms"] is not None),
        None,
    )
    end_ms = max(
        (e["sim_time_ms"] for e in leg_events if e["event_name"] in END_EVENTS and e["sim_time_ms"] is not None),
        default=None,
    )
    if boundary == BOUNDARY_AFTER_POSITIONING and start_ms is not None and positioning_spans:
        positioned_ms = max(s["end_sim_time_ms"] for s in positioning_spans)
        if positioned_ms >= start_ms:
            start_ms = positioned_ms
    return start_ms, end_ms


def apply_boundary_to_ideal(ideal: IdealCycleResult, boundary: str) -> IdealCycleResult:
    """Keep the ideal on the same boundary as the actual (D-152)."""
    if boundary != BOUNDARY_AFTER_POSITIONING or ideal.ideal_source != "computed":
        return ideal
    gantry = sum(s["seconds"] for s in ideal.segments if s["name"] == "gantry")
    if gantry <= 0.0:
        return ideal
    segments = tuple(
        {"name": s["name"], "seconds": 0.0} if s["name"] == "gantry" else dict(s)
        for s in ideal.segments
    )
    return IdealCycleResult(
        t_ideal_s=round(ideal.t_ideal_s - gantry, 1),
        ideal_source=ideal.ideal_source,
        fallback_warning=ideal.fallback_warning,
        fallback_warning_text=ideal.fallback_warning_text,
        assumption_flags=ideal.assumption_flags,
        segments=segments,
        deltas=ideal.deltas,
        h_clear_m=ideal.h_clear_m,
        h_top_m=ideal.h_top_m,
    )


def _rtg_wait(rtg_spans, tt_spans_by_order, order_id, leg_id, picked_ms, leg_events, start_ms):
    explicit = []
    for ev in leg_events:
        data = (ev["payload"] or {}).get("data")
        if isinstance(data, dict) and data.get("wait_s") is not None:
            try:
                ws = float(data["wait_s"])
            except (TypeError, ValueError):
                continue
            che, kind, phase = normalize_wait_attribution(
                data.get("wait_cause_che"), data.get("wait_cause_kind"), data.get("wait_phase"),
            )
            explicit.append((max(0.0, ws), che, kind, phase))
    if explicit:
        first = explicit[0]
        return round(sum(w[0] for w in explicit), 2), first[1], first[2], first[3], True

    waits = _leg_spans(rtg_spans, order_id, leg_id, "waiting_for_tt")
    if start_ms is not None:
        waits = [s for s in waits if s["end_sim_time_ms"] > start_ms]
    if not waits:
        has_state = any(s["order_id"] == order_id for s in rtg_spans)
        return (0.0 if has_state else None), None, None, None, has_state

    def _clip_start(s):
        return max(s["sim_time_ms"], start_ms) if start_ms is not None else s["sim_time_ms"]

    total_ms = sum(s["end_sim_time_ms"] - _clip_start(s) for s in waits)
    primary = waits[0]
    w_start = _clip_start(primary)
    w_end = primary["end_sim_time_ms"]
    if picked_ms is None or w_start < picked_ms:
        phase = "before_pick"
    elif primary.get("prev_work_state") == "holding":
        phase = "before_set_down"
    else:
        phase = "mid_carry"

    cause_che = None
    cause_kind = "unknown"
    for ts in tt_spans_by_order.get(order_id or -1, []):
        t_start = ts["sim_time_ms"]
        t_end = ts["end_sim_time_ms"]
        if t_start is None:
            continue
        if t_start <= w_end and (t_end is None or t_end >= w_start):
            cause_che = ts["che_name"] or cause_che
            ws = ts["work_state"]
            if ws in ("driving_to_destination", "driving_to_source", "idle"):
                cause_kind = "tt_not_arrived"
                break
            if ws in ("at_source_waiting", "at_destination_waiting"):
                cause_kind = "tt_not_ready"
                break
    if cause_kind == "unknown":
        cause_che = None
    cause_che, cause_kind, phase = normalize_wait_attribution(cause_che, cause_kind, phase)
    return round(total_ms / 1000.0, 2), cause_che, cause_kind, phase, True


def _positioning_s(positioning_spans) -> float | None:
    if not positioning_spans:
        return None
    return round(sum(s["end_sim_time_ms"] - s["sim_time_ms"] for s in positioning_spans) / 1000.0, 2)


def compute_rtg_kpis(
    *,
    events_by_leg,
    leg_meta_by_id,
    orders_by_id,
    order_excluded_reason,
    excluded_events,
    excluded_reason_by_event,
    state_spans,
    tt_spans_by_order,
    is_fast: bool,
    execution_contexts: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    boundary = RTG_ACTUAL_BOUNDARY
    rtg_spans = [s for s in state_spans if is_rtg_name(s["che_name"])]

    legs = []
    for (oid, lid), leg_events in events_by_leg.items():
        che_name = next((e["che_name"] for e in leg_events if e["che_name"]), None)
        if not is_rtg_name(che_name):
            continue
        legs.append((oid, lid, leg_events, che_name))

    prepared: dict[tuple, dict[str, Any]] = {}
    for oid, lid, leg_events, che_name in legs:
        leg_meta = leg_meta_by_id.get(lid) if lid is not None else None
        order_entry = orders_by_id.get(oid) if oid is not None else None
        order_payload = order_entry["payload"] if order_entry else None
        code = leg_meta.get("destination_position_code") if isinstance(leg_meta, dict) else None
        slot = parse_yard_slot_code(code)
        explicit = _explicit_rtg_context(order_payload, leg_meta, leg_events)
        source_is_slot = isinstance(leg_meta, dict) and leg_meta.get("source_inventory_position_id") is not None
        if isinstance(leg_meta, dict) and parse_yard_slot_code(leg_meta.get("source_position_code")) is not None:
            source_is_slot = True
        dest_inv = leg_meta.get("destination_inventory_position_id") if isinstance(leg_meta, dict) else None
        dropped = _dropped_position_id(leg_events)
        stale = type(dest_inv) is int and dropped is not None and dropped != dest_inv
        started = next(
            (e["sim_time_ms"] for e in leg_events if e["event_name"] == "leg_started" and e["sim_time_ms"] is not None),
            None,
        )
        excluded = (oid is not None and oid in order_excluded_reason) or any(
            ev["event_name"] in excluded_events for ev in leg_events
        )
        started_ev = next(
            (e for e in leg_events if e["event_name"] == "leg_started" and e.get("occurred_at") is not None),
            next((e for e in leg_events if e.get("occurred_at") is not None), None),
        )
        move_occ = started_ev.get("occurred_at") if started_ev else None
        move_recv = started_ev.get("received_at") if started_ev else None
        ended = any(e["event_name"] in END_EVENTS and e["sim_time_ms"] is not None for e in leg_events)
        exec_ctx = select_execution_context(execution_contexts, move_occ, move_recv)
        pos_skip_only = _is_positioning_skip_only(
            excluded=excluded,
            oid=oid,
            order_excluded_reason=order_excluded_reason,
            leg_events=leg_events,
        )
        prepared[(oid, lid)] = {
            "code": code if isinstance(code, str) else None,
            "slot": slot,
            "explicit": explicit,
            "source_is_slot": source_is_slot,
            "stale": stale,
            "started": started,
            "ended": ended,
            "excluded": excluded,
            "pos_skip_only": pos_skip_only,
            "che_name": che_name,
            "exec_ctx": exec_ctx,
            "bay_change_count": 0.0,
            "bay_change_unknown": True,
            "approach_distance_m": None,
            "spreader_start_known": None,
        }

    # D-152: per RTG, track previous bay and previous spreader trolley offset in
    # leg_started sim-time order. Bay and trolley follow different rules after
    # cancel/skip/failure and dummy slots (design §2, §4a, and PR #215).
    by_rtg: dict[str, list[tuple]] = {}
    for key, info in prepared.items():
        by_rtg.setdefault(info["che_name"].upper(), []).append(key)
    for keys in by_rtg.values():
        keys.sort(key=lambda k: (
            prepared[k]["started"] is None,
            prepared[k]["started"] or 0,
            k[0] if k[0] is not None else -1,
            k[1] if k[1] is not None else -1,
        ))
        prev_slot = None
        prev_trolley_offset_m: float | None = None
        for key in keys:
            info = prepared[key]
            slot = info["slot"]
            if info["started"] is None:
                continue

            if not info["excluded"]:
                if prev_trolley_offset_m is not None:
                    info["approach_distance_m"] = prev_trolley_offset_m
                    info["spreader_start_known"] = True
                if slot is not None:
                    if prev_slot is not None and prev_slot["block"] == slot["block"]:
                        grid_meta = _context_block_meta(info["exec_ctx"], slot["block"])
                        steps = bay_steps(
                            prev_slot["bay_label"],
                            slot["bay_label"],
                            bay_naming=grid_meta.get("bay_naming") if grid_meta else None,
                            initial_bay=grid_meta.get("initial_bay") if grid_meta else None,
                        )
                        if steps is not None:
                            info["bay_change_count"] = steps
                            info["bay_change_unknown"] = False
                    # A move to another block is not a bay step: gantry stays unknown
                    # (bay_change_count 0.0, bay_change_unknown), as for the first move.
                    prev_slot = slot
                if info["ended"]:
                    if info["stale"]:
                        prev_trolley_offset_m = None
                    elif slot is not None:
                        prev_trolley_offset_m = rtg_row_offset_m(slot["row"])
                    else:
                        # Normal completed dummy/unreadable leg: Godot drops at row 1 (4.0 m).
                        prev_trolley_offset_m = RTG_LANE_TO_ROW1_M
            elif info["pos_skip_only"]:
                # PR #215: positioning skip restores prev_bay (unchanged), but
                # the leg completes its normal drop and keeps the real set-down offset.
                if info["ended"]:
                    if info["stale"]:
                        prev_trolley_offset_m = None
                    elif slot is not None:
                        prev_trolley_offset_m = rtg_row_offset_m(slot["row"])
                    else:
                        prev_trolley_offset_m = RTG_LANE_TO_ROW1_M
            else:
                # Cancel, rtg_drop skip, or failure: prev_bay restored (unchanged),
                # spreader parked at the lane (0.0 m, known).
                prev_trolley_offset_m = 0.0

    rtg_moves: list[dict[str, Any]] = []
    scored_pairs: list[tuple[float, float]] = []
    scored_actuals: list[float] = []
    fallback_count = 0
    above_standard_count = 0
    excluded_count = 0
    recorded_waits: list[float] = []
    any_wait_source = False
    wait_cause_acc: dict[tuple, dict[str, Any]] = {}

    for oid, lid, leg_events, che_name in sorted(
        legs, key=lambda t: (t[0] if t[0] is not None else -1, t[1] if t[1] is not None else -1),
    ):
        info = prepared[(oid, lid)]
        che_id = next((e["che_id"] for e in leg_events if e["che_id"] is not None), None)
        cvid = next((e["container_visit_id"] for e in leg_events if e["container_visit_id"] is not None), None)

        excluded_reason = order_excluded_reason.get(oid) if oid is not None else None
        if excluded_reason is None:
            for ev in leg_events:
                if ev["event_name"] in excluded_events:
                    excluded_reason = excluded_reason_by_event[ev["event_name"]]
                    break

        move_type = "unknown"
        if info["explicit"] is not None:
            move_type = info["explicit"].move_type
        elif info["slot"] is not None and not info["source_is_slot"]:
            move_type = "discharge"
        elif info["slot"] is not None and info["source_is_slot"]:
            move_type = "reshuffle"

        base = {
            "order_id": oid,
            "leg_id": lid,
            "container_visit_id": cvid,
            "che_id": che_id,
            "crane": che_name,
            "move_type": move_type,
        }
        if excluded_reason is not None:
            excluded_count += 1
            rtg_moves.append({
                **base,
                "excluded": True,
                "excluded_reason": excluded_reason,
                "t_ideal_s": None, "t_actual_s": None, "p": None,
                "above_standard": False, "above_standard_flag": None,
                "ideal_source": None, "fallback_warning": False, "fallback_warning_text": None,
                "assumption_flags": [],
                "wait_s": None, "wait_cause_che": None, "wait_cause_kind": None, "wait_phase": None,
                "segments": [], "deltas": None, "crane_controlled_s": None,
                "destination_position_code": info["code"],
                "slot": info["slot"],
                "geometry_source": None,
                "positioning_s": None,
            })
            continue

        positioning_spans = _leg_spans(rtg_spans, oid, lid, "gantry_to_bay")
        start_ms, end_ms = rtg_actual_window(leg_events, positioning_spans, boundary)
        t_actual_s = (
            round((end_ms - start_ms) / 1000.0, 2)
            if start_ms is not None and end_ms is not None and end_ms >= start_ms
            else None
        )

        geometry_source = None
        extra_flags: list[str] = []
        ctx = None
        if info["explicit"] is not None:
            ctx = info["explicit"]
            geometry_source = "move_context"
        elif info["stale"]:
            extra_flags.append("slot_code_stale")
        elif info["slot"] is not None and not info["source_is_slot"]:
            slot = info["slot"]
            grid_meta = _context_block_meta(info["exec_ctx"], slot["block"])
            raw_max_tier = grid_meta.get("max_block_tier") if grid_meta else None
            max_block_tier = (
                int(raw_max_tier)
                if isinstance(raw_max_tier, int) and not isinstance(raw_max_tier, bool) and raw_max_tier >= 1
                else None
            )
            lift_empty, lift_laden = (
                _context_lift_speeds(info["exec_ctx"], che_id=che_id, che_name=che_name)
                if not is_fast
                else (None, None)
            )
            ctx = MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=slot["row"],
                set_down_tier=slot["tier"],
                bay_change_count=info["bay_change_count"],
                max_block_tier=max_block_tier,
                approach_distance_m=info["approach_distance_m"],
                spreader_start_known=info["spreader_start_known"],
                lift_empty_m_per_min=lift_empty,
                lift_laden_m_per_min=lift_laden,
            )
            geometry_source = "released_leg_slot_code"
        ideal = apply_boundary_to_ideal(compute_ideal_cycle(ctx), boundary)
        if ideal.ideal_source == "fallback":
            geometry_source = None
            fallback_count += 1
        flags = list(ideal.assumption_flags)
        if ideal.ideal_source == "computed" and geometry_source == "released_leg_slot_code" and info["bay_change_unknown"]:
            flags.append("bay_change_unknown")
        flags.extend(extra_flags)

        picked_ms = next(
            (e["sim_time_ms"] for e in leg_events
             if e["event_name"] == RTG_PICK_EVENT and e["sim_time_ms"] is not None),
            None,
        )
        wait_s, cause_che, cause_kind, wait_phase, has_wait_src = _rtg_wait(
            rtg_spans, tt_spans_by_order, oid, lid, picked_ms, leg_events, start_ms,
        )
        if has_wait_src and wait_s is not None:
            any_wait_source = True
            recorded_waits.append(wait_s)
            if wait_s > 0.0:
                key = (cause_che, cause_kind or "unknown")
                acc = wait_cause_acc.setdefault(key, {
                    "wait_cause_che": key[0], "wait_cause_kind": key[1], "wait_s": 0.0, "moves": 0,
                })
                acc["wait_s"] = round(acc["wait_s"] + wait_s, 2)
                acc["moves"] += 1

        crane_controlled_s = (
            round(max(0.0, t_actual_s - wait_s), 2)
            if t_actual_s is not None and wait_s is not None else None
        )
        if is_fast:
            p_val, above_std = None, False
        else:
            p_val, above_std = compute_move_performance(ideal.t_ideal_s, t_actual_s)
        if above_std:
            above_standard_count += 1
        if t_actual_s is not None and t_actual_s > 0.0:
            scored_actuals.append(t_actual_s)
            if not is_fast:
                scored_pairs.append((ideal.t_ideal_s, t_actual_s))

        has_rtg_state = any(s["order_id"] == oid for s in rtg_spans)
        rtg_moves.append({
            **base,
            "excluded": False,
            "excluded_reason": None,
            "t_ideal_s": ideal.t_ideal_s,
            "t_actual_s": t_actual_s,
            "p": p_val,
            "above_standard": above_std,
            "above_standard_flag": ABOVE_STANDARD_WARNING if above_std else None,
            "ideal_source": ideal.ideal_source,
            "fallback_warning": ideal.fallback_warning,
            "fallback_warning_text": ideal.fallback_warning_text,
            "assumption_flags": flags,
            "wait_s": wait_s,
            "wait_cause_che": cause_che,
            "wait_cause_kind": cause_kind,
            "wait_phase": wait_phase,
            "segments": [dict(s) for s in ideal.segments],
            "deltas": None,
            "crane_controlled_s": crane_controlled_s,
            "destination_position_code": info["code"],
            "slot": info["slot"],
            "geometry_source": geometry_source,
            "positioning_s": _positioning_s(positioning_spans) if has_rtg_state else None,
        })

    scored_moves = sum(1 for m in rtg_moves if not m["excluded"])
    if is_fast:
        perf, sum_ideal_s, sum_actual_s = None, None, None
        reason = "fast_profile_not_representative"
    elif not scored_pairs:
        perf, sum_ideal_s, sum_actual_s = None, None, None
        reason = "no_data" if scored_moves == 0 else "missing_cycle_times"
    else:
        perf, sum_ideal_s, sum_actual_s = compute_rollup_performance(scored_pairs)
        reason = None

    mean_ideal = round(sum_ideal_s / len(scored_pairs), 2) if sum_ideal_s is not None and scored_pairs else None
    mean_cycle = round(sum(scored_actuals) / len(scored_actuals), 2) if scored_actuals else None
    implied = round(3600.0 / mean_cycle, 2) if mean_cycle and mean_cycle > 0.0 else None
    if any_wait_source:
        total_wait, wait_reason, wait_source = round(sum(recorded_waits), 2), None, "events"
    else:
        total_wait, wait_reason, wait_source = None, "wait_phases_not_recorded", "none"
    wait_by_cause = sorted(wait_cause_acc.values(), key=lambda i: (-i["wait_s"], i["wait_cause_che"] or ""))

    by_crane = []
    for crane in sorted({m["crane"] for m in rtg_moves if m["crane"]}):
        cm = [m for m in rtg_moves if m["crane"] == crane]
        pairs = [
            (m["t_ideal_s"], m["t_actual_s"]) for m in cm
            if not m["excluded"] and m["t_actual_s"] is not None and m["t_actual_s"] > 0.0
        ]
        if is_fast or not pairs:
            c_perf, c_ideal, c_actual = None, None, None
        else:
            c_perf, c_ideal, c_actual = compute_rollup_performance(pairs)
        waits = [m["wait_s"] for m in cm if not m["excluded"] and m["wait_s"] is not None]
        by_crane.append({
            "crane": crane,
            "che_id": next((m["che_id"] for m in cm if m["che_id"] is not None), None),
            "performance": c_perf,
            "sum_ideal_s": c_ideal,
            "sum_actual_s": c_actual,
            "moves": sum(1 for m in cm if not m["excluded"]),
            "fallback_count": sum(1 for m in cm if not m["excluded"] and m["ideal_source"] == "fallback"),
            "wait_s": round(sum(waits), 2) if waits else None,
        })

    rtg_oee = {
        "value": perf,
        "performance": perf,
        "reason": reason,
        "sum_ideal_s": sum_ideal_s,
        "sum_actual_s": sum_actual_s,
        "effective_mean_ideal_cycle_s": mean_ideal,
        "ideal_label": IDEAL_SHORT_LABEL,
        "definition": K8_DEFINITION_TEXT,
        "availability": "not_yet_measured",
        "quality": "not_yet_measured",
        "actual_basis": ACTUAL_BASIS,
        "wait_s": total_wait,
        "wait_reason": wait_reason,
        "wait_by_cause": wait_by_cause,
        "wait_attribution_source": wait_source,
        "speed_basis": SPEED_BASIS,
        "formula_version": FORMULA_VERSION,
        "fallback_ideal_s": int(FALLBACK_IDEAL_S),
        "fallback_policy": FALLBACK_POLICY,
        "fallback_count": fallback_count,
        "fallback_warning": fallback_count > 0,
        "fallback_warning_text": format_fallback_warning_text(fallback_count),
        "above_standard_count": above_standard_count,
        "above_standard_warning": ABOVE_STANDARD_WARNING if above_standard_count > 0 else None,
        "excluded_count": excluded_count,
        "cycle_s": mean_cycle,
        "implied_moves_per_h": implied,
        "moves": scored_moves,
        "by_crane": by_crane,
    }
    return rtg_oee, rtg_moves
