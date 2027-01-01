"""Live QC/RTG spreader side-profile: sample window ingest and spreader.json payload.

Contract: vault Design/BE-spreader-side-profile-contract-2026-12-24.md, aligned
with Design/FE-spreader-side-profile-2026-12-24.md v0.2.
"""

import hashlib
import json
import logging
import math
import re
import uuid
from types import SimpleNamespace

from django.db.models import Max, Q
from django.utils import timezone

from execution.models import (
    DispatchAssignment,
    EquipmentSpreaderSample,
    Handoff,
)
from execution.services import oee_ideal_cycle
from execution.services.dispatch import QC_EQUIPMENT_TYPE_CODES, rtg_leg_block
from execution.services.live_equipment import (
    ACTIVE_ASSIGNMENT_STATES,
    iso_utc,
    is_equipment_stale,
)
from execution.services.simulations import che_block_codes

logger = logging.getLogger(__name__)

CONTRACT_VERSION = "tcl-002.7"
KIND_QC = "QC"
KIND_RTG = "RTG"

WINDOW_MS = 120_000
MAX_SAMPLES_PER_CRANE = 300
# QA #194 n-2: a Sim/TimeMs more than this far ahead of the crane's newest
# stored sample is far-future (QA probe 2^63-1, TL probe 10^18). It is not
# stored, so it cannot become the prune anchor. A forward jump of up to this
# horizon, including the QA probe at 10,000,000 ms, still prunes normally.
FAR_FUTURE_AHEAD_MS = 365 * 24 * 60 * 60 * 1000  # 31,536,000,000 ms

SPREADER_METRICS = ("Position/HoistHeightM", "Position/TrolleyOffsetM", "Spreader/Phase")

CADENCE_WORKING_MS = 2000
CADENCE_IDLE_MS = 20000

WAITING_FOR_TT = "TT"
WAITING_FOR_HANDOFF = "handoff"
WAITING_FOR_DISPATCH = "dispatch"  # reserved: no live OES crane state emits it in v1

METRES_PER_DEGREE_LAT = 111_320.0


def spreader_kind(equipment):
    """Return QC / RTG for spreader cranes, else None (same codes as live.json)."""
    code = (equipment.equipment_type_code or "").upper()
    if code in QC_EQUIPMENT_TYPE_CODES:
        return KIND_QC
    if code == "RTG":
        return KIND_RTG
    return None


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- ingest -----------------------------------------------------------------


def record_spreader_sample(equipment, metrics, *, received_at=None, birth=False):
    """Store one QC/RTG spreader sample from a DBIRTH/DDATA, then prune the window.

    PR #194 M-1: the window belongs to one session / clock run. The crane's
    samples are cleared first when they come from another session, when
    Sim/TimeMs jumped backwards by more than the 120 s window, or on a DBIRTH
    whose Sim/TimeMs is lower than the newest stored sample (clock restart).
    Returns the new row, or None when nothing was recorded.
    """
    if spreader_kind(equipment) is None:
        return None
    if not any(name in metrics for name in SPREADER_METRICS):
        return None
    sim_time_ms = _int(metrics.get("Sim/TimeMs"))
    if sim_time_ms is None:
        return None
    phase = metrics.get("Spreader/Phase")
    phase = str(phase) if phase is not None else ""
    locked = bool(metrics.get("State/TwistlockClosed"))
    session_id = equipment.simulation_session_id
    rows = EquipmentSpreaderSample.objects.filter(equipment=equipment)
    stale = rows.exclude(simulation_session_id=session_id)
    if session_id is None:
        stale = rows.filter(simulation_session__isnull=False)
    if stale.exists():
        rows.delete()
    newest = rows.aggregate(newest=Max("sim_time_ms"))["newest"]
    if newest is not None and (
        sim_time_ms < newest - WINDOW_MS or (birth and sim_time_ms < newest)
    ):
        rows.delete()
    if newest is not None and sim_time_ms > newest + FAR_FUTURE_AHEAD_MS:
        # Do not store it and do not prune: the real samples stay.
        return None
    previous = (
        rows
        .order_by("-sim_time_ms", "-id")
        .only("phase", "twistlock_locked")
        .first()
    )
    edge = (
        previous is None
        or previous.phase != phase
        or bool(previous.twistlock_locked) != locked
    )
    row = EquipmentSpreaderSample.objects.create(
        equipment=equipment,
        simulation_session_id=session_id,
        sim_time_ms=sim_time_ms,
        hoist_height_m=_finite(metrics.get("Position/HoistHeightM")),
        trolley_offset_m=_finite(metrics.get("Position/TrolleyOffsetM")),
        twistlock_locked=locked,
        phase=phase[:40],
        edge=edge,
        received_at=received_at or timezone.now(),
    )
    prune_spreader_samples(equipment)
    return row


def prune_spreader_samples(equipment):
    """Drop rows older than 120 s of sim time before the newest, then keep the newest 300."""
    rows = EquipmentSpreaderSample.objects.filter(equipment=equipment)
    latest = rows.aggregate(latest=Max("sim_time_ms"))["latest"]
    if latest is None:
        return
    rows.filter(sim_time_ms__lt=latest - WINDOW_MS).delete()
    keep = list(
        rows.order_by("-sim_time_ms", "-id").values_list("id", flat=True)[:MAX_SAMPLES_PER_CRANE]
    )
    if len(keep) == MAX_SAMPLES_PER_CRANE:
        rows.exclude(id__in=keep).delete()


# --- payload ----------------------------------------------------------------


def _round(value, digits=3):
    return None if value is None else round(float(value), digits)


def reference_for(kind, *, max_rows=4, max_tier=3):
    """Side-profile guide anchors from OEE_IDEAL_CYCLE_CONFIG (single source of truth)."""
    cfg = oee_ideal_cycle.OEE_IDEAL_CYCLE_CONFIG
    common = {
        # The spreader's truck set-down height is the top of a box on the chassis.
        "tt_chassis_deck_m": _round(cfg.tt_set_down_height_m - cfg.container_height_m),
        "tt_laden_top_m": _round(cfg.tt_set_down_height_m),
        "container_height_m": _round(cfg.container_height_m),
    }
    if kind == KIND_QC:
        clear_baseline = cfg.qc_hatch_coaming_top_m + cfg.qc_clearance_m
        clear_deck = cfg.qc_deck_tier1_top_m + cfg.qc_clearance_m
        return {
            "quay_datum_m": 0.0,
            **common,
            "hatch_coaming_top_m": _round(cfg.qc_hatch_coaming_top_m),
            "deck_top_m": _round(cfg.qc_deck_tier1_top_m - cfg.container_height_m),
            "deck_tier1_top_m": _round(cfg.qc_deck_tier1_top_m),
            "h_clear_baseline_m": _round(clear_baseline),
            "h_top_baseline_m": _round(clear_baseline + cfg.qc_arc_rise_m),
            "h_clear_deck_m": _round(clear_deck),
            "h_top_deck_m": _round(clear_deck + cfg.qc_arc_rise_m),
            "trolley_home_m": 0.0,
            "trolley_home_label": "quay lane",
            "trolley_default_m": _round(cfg.qc_default_trolley_m),
            "trolley_far_label": "seaside",
        }
    tier_tops = [_round(cfg.container_height_m * tier) for tier in range(1, max_tier + 1)]
    clear = cfg.container_height_m * max_tier + cfg.rtg_clearance_m
    return {
        "yard_ground_m": 0.0,
        **common,
        "tier_tops_m": tier_tops,
        "max_tier_height_m": tier_tops[-1],
        "row_offsets_m": [
            _round(cfg.rtg_lane_to_row1_m + i * cfg.rtg_row_pitch_m) for i in range(max_rows)
        ],
        "h_clear_m": _round(clear),
        "h_top_m": _round(clear + cfg.rtg_arc_rise_m),
        "trolley_home_m": 0.0,
        "trolley_home_label": "truck lane",
        "trolley_max_m": _round(cfg.rtg_lane_to_row1_m + (max_rows - 1) * cfg.rtg_row_pitch_m),
        "trolley_far_label": f"rows 1..{max_rows}",
    }


def _active_assignment(equipment):
    return (
        DispatchAssignment.objects.filter(
            equipment=equipment, status__in=ACTIVE_ASSIGNMENT_STATES,
        )
        .select_related("operation__order")
        .order_by("-assigned_at", "-pk")
        .first()
    )


def _handoff_partner(equipment, assignment):
    """Return (partner EquipmentState or None) on the other side of the active leg's hand-off."""
    if assignment is None:
        return None
    operation = assignment.operation
    handoffs = list(
        Handoff.objects.filter(giver_operation=operation).select_related(
            "giver_equipment", "receiver_equipment",
        )
    ) + list(
        Handoff.objects.filter(receiver_operation=operation).select_related(
            "giver_equipment", "receiver_equipment",
        )
    )
    if not handoffs:
        return None
    pending = [row for row in handoffs if row.status == Handoff.PENDING]
    chosen = pending[0] if pending else handoffs[-1]
    if chosen.giver_equipment_id == equipment.pk:
        return chosen.receiver_equipment
    if chosen.receiver_equipment_id == equipment.pk:
        return chosen.giver_equipment
    return None


def _wait_chips(equipment, assignment):
    state = (equipment.work_state or "").strip().lower()
    if state == "waiting_for_tt":
        partner = _handoff_partner(equipment, assignment)
        cause = partner.name if partner is not None and spreader_kind(partner) is None else None
        return WAITING_FOR_TT, cause
    if state == "waiting_for_handoff":
        partner = _handoff_partner(equipment, assignment)
        return WAITING_FOR_HANDOFF, (partner.name if partner is not None else None)
    return None, None


def _snapshot(equipment):
    snapshot = equipment.site.snapshot_payload
    return snapshot if isinstance(snapshot, dict) else {}


def _position_row(snapshot, position_id):
    if position_id is None:
        return None
    layout = snapshot.get("layout") or {}
    for row in layout.get("operational_positions") or ():
        if isinstance(row, dict) and row.get("id") == position_id:
            return row
    return None


TT_WORK_STATES = (
    "driving_to_source", "at_source_waiting", "driving_to_destination",
    "at_destination_waiting", "idle",
)


def _dicts(layout, key):
    return [row for row in layout.get(key) or () if isinstance(row, dict)]


def _positive_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 1 else None


def block_grid(snapshot, block):
    """The block's storage grid, matched by grid name, else by its layout asset code."""
    if not block or not isinstance(snapshot, dict):
        return None
    layout = snapshot.get("layout") or {}
    if not isinstance(layout, dict):
        return None
    grids = _dicts(layout, "storage_grids")
    for grid in grids:
        if str(grid.get("name") or "") == block:
            return grid
    asset_ids = {
        asset.get("id")
        for asset in _dicts(layout, "assets")
        if asset.get("asset_kind") == "yard_block" and str(asset.get("code") or "") == block
        and asset.get("id") is not None
    }
    for grid in grids:
        if grid.get("layout_asset_id") is not None and grid.get("layout_asset_id") in asset_ids:
            return grid
    return None


def _is_lane_or_dummy(code):
    return isinstance(code, str) and ("-TL" in code or "-DUMMY-" in code)


def _yard_slot_block(row):
    """Block of a yard-slot position, else None."""
    if row is None or row.get("position_kind") != "yard_slot":
        return None
    address = row.get("logical_address")
    if isinstance(address, dict) and address.get("block") not in (None, ""):
        return str(address["block"])
    code = row.get("code")
    if isinstance(code, str) and "." in code:
        return code.split(".")[0] or None
    return None


def _slot_bay_label(row):
    """Bay label as the operator reads it: the second part of the slot code."""
    code = row.get("code")
    if not isinstance(code, str):
        return None
    parts = code.split(".")
    if len(parts) >= 2 and parts[1]:
        return parts[1]
    return None


def _block_yard_slots(layout, block):
    return [
        row for row in _dicts(layout, "operational_positions")
        if _yard_slot_block(row) == block
    ]


def _even_bays(layout, block):
    grid = block_grid({"layout": layout}, block)
    if grid is None:
        return []
    return [
        row for row in _dicts(layout, "even_bays")
        if row.get("storage_grid_id") == grid.get("id")
    ]


def _anchor_bay_label(row):
    label = _slot_bay_label(row)
    if label is not None:
        return label
    code = row.get("code")
    # Legacy snapshots without a dotted slot code stored the same label here.
    if not code or (isinstance(code, str) and "." not in code):
        address = row.get("logical_address")
        if isinstance(address, dict) and address.get("bay") not in (None, ""):
            return str(address["bay"])
    return None


def _generated_bay_labels(grid):
    """20 ft bay labels from the grid definition (MiniTOS Pile._grid_label)."""
    return _generated_axis_labels(grid, "bay")


def _generated_axis_labels(grid, axis):
    """Labels of one axis from the grid definition (MiniTOS Pile._grid_label)."""
    count = _positive_int(grid.get(f"max_{axis}s"))
    if count is None:
        return set()
    naming = grid.get(f"{axis}_naming")
    initial = str(grid.get(f"initial_{axis}") or "1").strip()
    labels = set()
    if naming == "A,B,C...":
        start = 0
        for char in initial.upper():
            if not ("A" <= char <= "Z"):
                start = 1
                break
            start = start * 26 + ord(char) - 64
        start = max(1, start)
        for i in range(count):
            number = start + i
            label = ""
            while number:
                number -= 1
                label = chr(65 + number % 26) + label
                number //= 26
            labels.add(label)
        return labels
    try:
        start = int(initial)
    except ValueError:
        start = 1
    step = 2 if naming == "1,3,5..." else 1
    return {str(start + i * step) for i in range(count)}


def _block_bay_labels(layout, block):
    """Bay labels defined by the block's grid, independent of any one slot code."""
    labels = set()
    grid = block_grid({"layout": layout}, block)
    if grid is not None:
        for pile in _dicts(layout, "piles"):
            if pile.get("storage_grid_id") == grid.get("id") and pile.get("bay_name") not in (None, ""):
                labels.add(str(pile["bay_name"]))
        if not labels:
            labels = _generated_bay_labels(grid)
    if labels:
        for row in _even_bays(layout, block):
            bay = row.get("bay_name")
            if bay not in (None, ""):
                labels.add(str(bay))
        return labels
    for row in _block_yard_slots(layout, block):
        if _is_lane_or_dummy(row.get("code")):
            continue
        label = _anchor_bay_label(row)
        if label is not None:
            labels.add(label)
    for row in _even_bays(layout, block):
        bay = row.get("bay_name")
        if bay not in (None, ""):
            labels.add(str(bay))
    return labels


def _rtg_block(equipment, assignment, snapshot):
    if assignment is not None:
        try:
            block = rtg_leg_block(assignment.operation, snapshot)
        except Exception:  # malformed stored codes: fall back to the snapshot asset
            block = None
        if block:
            return block
    block = che_block_codes(snapshot).get(equipment.tos_che_id)
    if block:
        return block
    # Fall back to matching the CHE by name when ids differ from the snapshot.
    names = {
        che.get('id'): str(che.get('name') or '')
        for che in (snapshot.get('equipment') or {}).get('ches') or ()
        if isinstance(che, dict)
    }
    for che_id, code in che_block_codes(snapshot).items():
        if names.get(che_id) == equipment.name:
            return code
    # Last resort: the only yard block, when the site has exactly one.
    blocks = {
        str(asset.get('code'))
        for asset in (snapshot.get('layout') or {}).get('assets') or ()
        if isinstance(asset, dict) and asset.get('asset_kind') == 'yard_block' and asset.get('code')
    }
    return next(iter(blocks)) if len(blocks) == 1 else None


def _bay_anchors(snapshot, block):
    """Return [(label, lat, lon)] mean position per bay label of block.

    Both 20 ft cells and 40 ft addresses use operator bay labels, never
    physical indexes.
    """
    layout = snapshot.get("layout") or {}
    grouped = {}
    for row in _block_yard_slots(layout, block):
        if _is_lane_or_dummy(row.get("code")):
            continue
        bay = _anchor_bay_label(row)
        lat, lon = _finite(row.get("latitude")), _finite(row.get("longitude"))
        if bay in (None, "") or lat is None or lon is None:
            continue
        grouped.setdefault(bay, []).append((lat, lon))
    for row in _even_bays(layout, block):
        bay = row.get("bay_name")
        lat, lon = _finite(row.get("latitude")), _finite(row.get("longitude"))
        if bay in (None, "") or lat is None or lon is None:
            continue
        grouped.setdefault(str(bay), []).append((lat, lon))
    return [
        (label, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        for label, pts in grouped.items()
    ]


def _project_bay(anchors, lat, lon):
    """Nearest bay anchor along the block bay axis, or None if farther than one pitch."""
    if lat is None or lon is None or not anchors:
        return None
    scale_lon = METRES_PER_DEGREE_LAT * math.cos(math.radians(lat))
    points = [
        (label, (a_lon - lon) * scale_lon, (a_lat - lat) * METRES_PER_DEGREE_LAT)
        for label, a_lat, a_lon in anchors
    ]
    mx = sum(p[1] for p in points) / len(points)
    my = sum(p[2] for p in points) / len(points)
    if len(points) >= 2:
        sxx = sum((p[1] - mx) ** 2 for p in points)
        syy = sum((p[2] - my) ** 2 for p in points)
        sxy = sum((p[1] - mx) * (p[2] - my) for p in points)
        theta = 0.5 * math.atan2(2 * sxy, sxx - syy)
        ux, uy = math.cos(theta), math.sin(theta)
    else:
        ux, uy = 1.0, 0.0
    along = sorted(((p[1] - mx) * ux + (p[2] - my) * uy, p[0]) for p in points)
    here = -mx * ux - my * uy
    best = min(along, key=lambda item: (abs(item[0] - here), item[0]))
    gaps = [abs(b[0] - a[0]) for a, b in zip(along, along[1:]) if abs(b[0] - a[0]) > 0.01]
    pitch = min(gaps) if gaps else None
    limit = pitch if pitch is not None else 50.0
    if abs(best[0] - here) > limit:
        return None
    return best[1]


def _leg_yard_slot(operation, snapshot, block=None):
    """(position, role): the leg's destination yard slot, else its source yard slot."""
    excluded = None
    for position_id, role in (
        (operation.destination_position_id, "set_down"),
        (operation.source_position_id, "pick"),
    ):
        row = _position_row(snapshot, position_id)
        slot_block = _yard_slot_block(row)
        if slot_block is None or (block is not None and slot_block != block):
            continue
        if _is_lane_or_dummy(row.get("code")):
            if excluded is None:
                excluded = (row, role)
            continue
        return row, role
    return excluded if excluded is not None else (None, None)


def _active_leg_slot(assignment, snapshot, block):
    if assignment is None or not block:
        return None, None
    return _leg_yard_slot(assignment.operation, snapshot, block)


def _active_leg_bay(slot, snapshot, block):
    if slot is None or not block or _is_lane_or_dummy(slot.get("code")):
        return None
    label = _slot_bay_label(slot)
    if label is not None and label in _block_bay_labels(snapshot.get("layout") or {}, block):
        return label
    return None


def _grid_rows(layout, grid, block, max_rows):
    """Row labels as stored, from the grid's piles, else from its yard slots."""
    labels = []
    for pile in _dicts(layout, "piles"):
        if pile.get("storage_grid_id") == grid.get("id") and pile.get("row_name") is not None:
            labels.append(str(pile["row_name"]))
    if not labels:
        for row in _block_yard_slots(layout, block):
            if _is_lane_or_dummy(row.get("code")):
                continue
            code = row.get("code")
            parts = code.split(".") if isinstance(code, str) else []
            address = row.get("logical_address")
            if len(parts) == 4:
                labels.append(parts[2])
            elif isinstance(address, dict) and address.get("row") is not None:
                labels.append(str(address["row"]))
    if not labels:
        if str(grid.get("row_naming") or "").upper() in ("A,B,C...", "LETTERS"):
            return None
        labels = list(_generated_axis_labels(grid, "row"))
    unique = list(dict.fromkeys(labels))
    if any(re.fullmatch(r"[0-9]+", label) is None for label in unique):
        return None
    return sorted(unique, key=lambda label: (int(label), label))


def _grid_context(snapshot, block):
    """(grid, max_rows, max_tier, rows) or None when the RTG context is null."""
    grid = block_grid(snapshot, block)
    if grid is None:
        return None
    max_rows = _positive_int(grid.get("max_rows"))
    max_tier = _positive_int(grid.get("max_tier"))
    if max_rows is None or max_tier is None:
        return None
    layout = snapshot.get("layout") or {}
    labels = _grid_rows(layout, grid, block, max_rows)
    if labels is None:
        return None
    cfg = oee_ideal_cycle.OEE_IDEAL_CYCLE_CONFIG
    rows = [
        {"label": label, "offset_m": _round(cfg.rtg_lane_to_row1_m + i * cfg.rtg_row_pitch_m)}
        for i, label in enumerate(labels)
    ]
    return grid, max_rows, max_tier, rows


MAX_TIER_DIGITS = 9


def _target_slot(slot, role, snapshot, block, max_tier, rows):
    if slot is None:
        return None
    code = slot.get("code")
    if not isinstance(code, str) or _is_lane_or_dummy(code):
        return None
    parts = code.split(".")
    if len(parts) != 4:
        return None
    code_block, bay_label, row_label, tier_text = parts
    if code_block != block or re.fullmatch(r"[0-9]+", row_label) is None:
        return None
    if re.fullmatch(r"[0-9]+", tier_text) is None:
        return None
    # Bound conversion while preserving tiers written with leading zeroes.
    significant_tier = tier_text.lstrip("0") or "0"
    if len(significant_tier) > MAX_TIER_DIGITS:
        return None
    tier = int(significant_tier)
    offsets = {row["label"]: row["offset_m"] for row in rows}
    if row_label not in offsets or not 1 <= tier <= max_tier:
        return None
    if bay_label not in _block_bay_labels(snapshot.get("layout") or {}, block):
        return None
    cfg = oee_ideal_cycle.OEE_IDEAL_CYCLE_CONFIG
    return {
        "code": code,
        "bay_label": bay_label,
        "row_label": row_label,
        "tier": tier,
        "row_offset_m": offsets[row_label],
        "top_m": _round(cfg.container_height_m * tier),
        "role": role,
    }


def _lane_side(layout, grid):
    lanes = [
        t for t in _dicts(layout, "transfer_interfaces")
        if t.get("interface_kind") == "vehicle_lane"
    ]
    matched = [
        t for t in lanes
        if t.get("storage_grid_id") is not None and t.get("storage_grid_id") == grid.get("id")
    ]
    if not matched:
        matched = [
            t for t in lanes
            if t.get("asset_id") is not None and t.get("asset_id") == grid.get("layout_asset_id")
        ]
    if not matched:
        return None
    side = matched[0].get("side")
    return side if side not in (None, "") else None


def _truck_laden(present, giver, status):
    """Whether the box is on the chassis (D-057); None if absent or unknown."""
    if present is not True:
        return None
    if status == Handoff.PENDING:
        return giver
    if status == Handoff.TRANSFERRED:
        return not giver
    return None


# Godot marks an RTG leg working when the RTG starts positioning, before the
# physical transfer. Like S8 Addendum 2, the transfer starts when the spreader
# lowers for the hand-off.
RTG_TRANSFER_PHASES_PICK_FROM_TT = frozenset({
    "hoist_down_source", "locking", "clear_up", "hoist_up_loaded",
    "traverse", "lower", "unlocking", "hoist_up_clear",
})
RTG_TRANSFER_PHASES_SET_ON_TT = frozenset({"lower", "unlocking", "hoist_up_clear"})
RTG_OPEN_LEG_STATES = ("planned", "dispatched", "working")


def _transfer_started(equipment, raw, giver):
    if not isinstance(raw, dict) or _raw_state_from_other_session(equipment, raw):
        return False
    phases = RTG_TRANSFER_PHASES_PICK_FROM_TT if giver else RTG_TRANSFER_PHASES_SET_ON_TT
    phase = raw.get("Spreader/Phase")
    if phase is not None and str(phase) in phases:
        return True
    return bool(giver and raw.get("State/TwistlockClosed"))


def latch_rtg_transfer(equipment, metrics):
    """Remember a started transfer on the RTG's active leg as telemetry arrives."""
    if spreader_kind(equipment) != KIND_RTG:
        return
    pick = _transfer_started(equipment, metrics, True)
    set_down = _transfer_started(equipment, metrics, False)
    if not pick and not set_down:
        return
    assignment = _active_assignment(equipment)
    if assignment is None:
        return
    leg = assignment.operation
    if leg.status in ("complete", "failed", "cancelled"):
        return
    roles = Q(pk__in=[])
    if pick:
        roles |= Q(
            receiver_operation=leg, receiver_equipment=equipment,
            giver_equipment__equipment_type_code__iexact="TT",
        )
    if set_down:
        roles |= Q(
            giver_operation=leg, giver_equipment=equipment,
            receiver_equipment__equipment_type_code__iexact="TT",
        )
    matching = Handoff.objects.filter(
        roles,
        simulation_session_id=equipment.simulation_session_id,
        status=Handoff.PENDING,
        rtg_transfer_started=False,
    ).order_by().values("pk")
    # The role filters join equipment, so their conditions stay in a subquery.
    # Repeat the pending condition on the updated row: PostgreSQL rechecks only
    # outer conditions after the UPDATE waits for another transaction's row lock.
    Handoff.objects.filter(
        pk__in=matching, status=Handoff.PENDING,
    ).update(rtg_transfer_started=True)


def _truck_wait_state(equipment, handoff, partner, giver):
    """"waiting_for_crane" while the truck waits in the lane for this RTG hand-off."""
    lane_state = "at_destination_waiting" if giver else "at_source_waiting"
    if partner.work_state != lane_state:
        return None
    if handoff.status != Handoff.PENDING:
        return None
    leg = handoff.receiver_operation if giver else handoff.giver_operation
    if leg.status not in RTG_OPEN_LEG_STATES:
        return None
    if handoff.rtg_transfer_started:
        return None
    if _transfer_started(equipment, equipment.raw_state, giver):
        return None
    return "waiting_for_crane"


def _truck_context(equipment, assignment):
    absent = {"present": False, "che": None, "laden": None, "wait_state": None}
    if assignment is None:
        return absent
    operation = assignment.operation
    handoffs = list(
        Handoff.objects.filter(giver_operation=operation).select_related(
            "giver_equipment", "receiver_equipment",
        )
    ) + list(
        Handoff.objects.filter(receiver_operation=operation).select_related(
            "giver_equipment", "receiver_equipment",
        )
    )
    trucks = []
    for h in handoffs:
        if h.giver_equipment_id == equipment.pk:
            partner, giver = h.receiver_equipment, False
        elif h.receiver_equipment_id == equipment.pk:
            partner, giver = h.giver_equipment, True
        else:
            continue
        if partner is not None and (partner.equipment_type_code or "").upper() == "TT":
            trucks.append((h, partner, giver))
    if not trucks:
        return absent
    pending = [item for item in trucks if item[0].status == Handoff.PENDING]
    h, partner, giver = pending[0] if pending else trucks[-1]
    state = partner.work_state
    if h.status in (Handoff.CANCELLED, Handoff.EXCEPTION):
        present = False
    elif giver and h.status == Handoff.TRANSFERRED:
        present = False
    elif state not in TT_WORK_STATES:
        present = None
    elif h.status not in (Handoff.PENDING, Handoff.TRANSFERRED):
        present = None
    elif giver:
        present = state == "at_destination_waiting"
    else:
        present = state == "at_source_waiting"
    laden = _truck_laden(present, giver, h.status)
    return {
        "present": present, "che": partner.name, "laden": laden,
        "wait_state": _truck_wait_state(equipment, h, partner, giver),
    }


def _rtg_context(equipment, assignment, snapshot, block, bay, bay_source, slot, role,
                 geometry, reference):
    grid, max_rows, max_tier, rows = geometry
    layout = snapshot.get("layout") or {}
    if bay is None:
        span = []
    else:
        even = next(
            (e for e in _even_bays(layout, block)
             if e.get("bay_name") is not None and str(e.get("bay_name")) == bay),
            None,
        )
        span = [str(label) for label in even.get("spans") or ()] if even is not None else [bay]
    side = _lane_side(layout, grid)
    target = _target_slot(slot, role, snapshot, block, max_tier, rows)
    truck = _truck_context(equipment, assignment)
    missing = []
    if bay is None:
        missing.append("no_bay")
    if assignment is None:
        missing.append("no_active_leg")
    elif target is None:
        missing.append("target_slot_unreadable")
    if truck["present"] is None:
        missing.append("truck_state_unknown")
    if side is None:
        missing.append("lane_side_unknown")
    return {
        "kind": "rtg",
        "block": block,
        "bay_label": bay,
        "bay_label_source": bay_source,
        "bay_span_labels": span,
        "max_rows": max_rows,
        "max_tier": max_tier,
        "rows": rows,
        "tiers": [
            {"tier": tier, "top_m": top}
            for tier, top in enumerate(reference["tier_tops_m"], start=1)
        ],
        "h_clear_m": reference["h_clear_m"],
        "h_top_m": reference["h_top_m"],
        "truck_lane": {"offset_m": 0.0, "side": side, "label": "truck lane"},
        "target_slot": target,
        "truck": truck,
        "missing": missing,
    }


def command_block_max_tier(session, order, operation, equipment, *, sweep_context=None):
    """Design max tier of the block an RTG leg works, else None (metric omitted).

    Reads the session's frozen snapshot, else the live site, like dispatch's
    RTG block rule. A malformed snapshot omits the metric instead of failing
    dispatch.
    """
    from execution.services.dispatch import (  # circular at import
        _MalformedLiveSnapshot, _session_site_snapshot,
    )

    try:
        snapshot = _session_site_snapshot(session, order.site, sweep_context=sweep_context)
        if isinstance(snapshot, _MalformedLiveSnapshot):
            raise ValueError("Live site snapshot is not an object")
        return _snapshot_block_max_tier(snapshot, operation, equipment)
    except (AttributeError, TypeError, ValueError, KeyError):
        logger.warning(
            "Omitting Command/BlockMaxTier: malformed site snapshot for RTG %s",
            equipment.name,
        )
        return None


def _snapshot_block_max_tier(snapshot, operation, equipment):
    if not isinstance(snapshot, dict):
        raise ValueError("Site snapshot is not an object")
    layout = snapshot.get("layout", {})
    if not isinstance(layout, dict):
        raise ValueError("Site snapshot layout is not an object")
    slot, _role = _leg_yard_slot(operation, snapshot)
    if slot is not None and _is_lane_or_dummy(slot.get("code")):
        slot = None
    block = _yard_slot_block(slot)
    if not block:
        block = che_block_codes(snapshot).get(equipment.tos_che_id)
        if not block:
            block = _rtg_block(
                equipment, SimpleNamespace(operation=operation), snapshot,
            )
    grid = block_grid(snapshot, block)
    if grid is None:
        return None
    return _positive_int(grid.get("max_tier"))


def _representative(session):
    profile = (session.timing_profile or "").strip().lower() if session is not None else ""
    if profile == "realistic":
        return True
    if profile == "fast":
        return False
    return None


def _raw_state_from_other_session(equipment, raw):
    """True when raw_state was written by a different simulation session."""
    reported = raw.get("Session/Id")
    if reported in (None, ""):
        return False
    current = equipment.simulation_session_id
    try:
        reported_id = uuid.UUID(str(reported))
    except (ValueError, TypeError, AttributeError):
        return False
    if current is None:
        return True
    return reported_id != current


def build_spreader_payload(equipment, *, since_sim_ms=None, now=None):
    """Return (payload, etag) for one QC/RTG. The caller checks the kind."""
    now = now or timezone.now()
    kind = spreader_kind(equipment)
    raw = equipment.raw_state if isinstance(equipment.raw_state, dict) else {}
    session = equipment.simulation_session

    window = EquipmentSpreaderSample.objects.filter(
        equipment=equipment, simulation_session_id=equipment.simulation_session_id,
    )
    rows = list(window.order_by("sim_time_ms", "id"))
    latest_row = rows[-1] if rows else None
    has_telemetry = any(name in raw for name in SPREADER_METRICS)
    latest_sim_time_ms = _int(raw.get("Sim/TimeMs"))
    # QA #194 n-2: a far-future message is not stored, but it still replaces
    # raw_state. Serving that Sim/TimeMs as latest would make the side-profile
    # drop the retained real samples, so latest keeps the newest retained clock.
    if (
        latest_row is not None
        and latest_sim_time_ms is not None
        and latest_sim_time_ms > latest_row.sim_time_ms + FAR_FUTURE_AHEAD_MS
    ):
        latest_sim_time_ms = latest_row.sim_time_ms
    latest = None
    # QA #194 n-4: NBIRTH rebinds the CHE to the new session but leaves the
    # previous run's raw_state. Until this crane reports in its current
    # session, do not serve that previous-run latest. latest: null is already
    # the no-telemetry shape.
    if has_telemetry and _raw_state_from_other_session(equipment, raw):
        has_telemetry = False
    if has_telemetry:
        latest = {
            "sim_time_ms": latest_sim_time_ms,
            "received_at": iso_utc(equipment.source_timestamp or equipment.last_seen_at),
            "hoist_height_m": _finite(raw.get("Position/HoistHeightM")),
            "trolley_offset_m": _finite(raw.get("Position/TrolleyOffsetM")),
            "hoist_speed_mps": _finite(raw.get("Motion/HoistSpeedMps")),
            "trolley_speed_mps": _finite(raw.get("Motion/TrolleySpeedMps")),
            "twistlock_locked": (
                bool(raw["State/TwistlockClosed"]) if "State/TwistlockClosed" in raw else None
            ),
            "phase": (str(raw["Spreader/Phase"]) if raw.get("Spreader/Phase") is not None else None),
            "working": bool(raw.get("State/Working", equipment.working)),
            "power_kw": _finite(raw.get("Energy/PowerKw")),
            "consumed_kwh_since_start": _finite(raw.get("Energy/ConsumedKwhSinceStart")),
            "edge": bool(latest_row.edge) if latest_row is not None else None,
        }

    shown = rows if since_sim_ms is None else [r for r in rows if r.sim_time_ms > since_sim_ms]
    samples = [
        {
            "sim_time_ms": r.sim_time_ms,
            "hoist_height_m": r.hoist_height_m,
            "trolley_offset_m": r.trolley_offset_m,
            "twistlock_locked": bool(r.twistlock_locked),
            "phase": r.phase,
            "edge": bool(r.edge),
        }
        for r in shown
    ]

    assignment = _active_assignment(equipment)
    container = None
    if assignment is not None:
        container = assignment.operation.order.container_number or None
    waiting_for, wait_cause = _wait_chips(equipment, assignment)

    block = bay = bay_source = None
    context = None
    snapshot = {}
    slot = role = None
    if kind == KIND_RTG:
        snapshot = _snapshot(equipment)
        block = _rtg_block(equipment, assignment, snapshot)
        if block:
            slot, role = _active_leg_slot(assignment, snapshot, block)
            bay = _active_leg_bay(slot, snapshot, block)
            if bay is not None:
                bay_source = "active_leg"
            else:
                bay = _project_bay(
                    _bay_anchors(snapshot, block),
                    _finite(equipment.latitude),
                    _finite(equipment.longitude),
                )
                if bay is not None:
                    bay_source = "standing_position"
    reference = reference_for(kind)
    if kind == KIND_RTG and block:
        geometry = _grid_context(snapshot, block)
        if geometry is not None:
            reference = reference_for(kind, max_rows=geometry[1], max_tier=geometry[2])
            context = _rtg_context(
                equipment, assignment, snapshot, block, bay, bay_source, slot, role,
                geometry, reference,
            )

    speed = _finite(equipment.speed_mps)
    energy_source = raw.get("Equipment/EnergySource")
    energy_source = str(energy_source) if energy_source not in (None, "") else None
    chips = {
        "spreader_size_ft": None,
        "container_number": container,
        "wait_cause_che": wait_cause,
        "waiting_for": waiting_for,
        "block": block,
        "bay": bay,
        "gantrying": bool(speed is not None and speed > 0),
        "freshness": {
            "stale": is_equipment_stale(equipment, now=now),
            "connected": bool(equipment.device_connected and equipment.data_valid),
            "last_seen": iso_utc(equipment.last_seen_at),
        },
        "energy_source": energy_source,
        "representative": _representative(session),
    }
    time_scale = _finite(session.time_scale) if session is not None else None
    payload = {
        "equipment_id": equipment.pk,
        "code": equipment.name,
        "kind": kind,
        "contract_version": CONTRACT_VERSION,
        "latest": latest,
        "samples": samples,
        "chips": chips,
        "reference": reference,
        "context": context,
        "cadence": {
            "working_ms": CADENCE_WORKING_MS,
            "idle_ms": CADENCE_IDLE_MS,
            "edge_publish": True,
            "time_scale": float(time_scale) if time_scale is not None else 1.0,
        },
    }
    # The ETag covers the stored state and the since filter, not the request
    # time; stale is part of the hashed body on purpose (it flips with the clock).
    canonical = json.dumps(
        {"since": since_sim_ms, "body": payload}, sort_keys=True, separators=(",", ":"),
    )
    etag = '"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest() + '"'
    return payload, etag
