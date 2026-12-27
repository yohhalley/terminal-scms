"""Live QC/RTG spreader side-profile: sample window ingest and spreader.json payload.

Contract: vault Design/BE-spreader-side-profile-contract-2026-12-24.md, aligned
with Design/FE-spreader-side-profile-2026-12-24.md v0.2.
"""

import hashlib
import json
import math
import uuid

from django.db.models import Max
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


def reference_for(kind):
    """Side-profile guide anchors from OEE_IDEAL_CYCLE_CONFIG (single source of truth)."""
    cfg = oee_ideal_cycle.OEE_IDEAL_CYCLE_CONFIG
    common = {
        "tt_chassis_top_m": _round(cfg.tt_set_down_height_m),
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
    tier_tops = [_round(cfg.container_height_m * tier) for tier in (1, 2, 3)]
    clear = cfg.container_height_m * 3 + cfg.rtg_clearance_m
    return {
        "yard_ground_m": 0.0,
        **common,
        "tier_tops_m": tier_tops,
        "max_tier_height_m": tier_tops[-1],
        "row_offsets_m": [
            _round(cfg.rtg_lane_to_row1_m + i * cfg.rtg_row_pitch_m) for i in range(4)
        ],
        "h_clear_m": _round(clear),
        "h_top_m": _round(clear + cfg.rtg_arc_rise_m),
        "trolley_home_m": 0.0,
        "trolley_home_label": "truck lane",
        "trolley_max_m": _round(cfg.rtg_lane_to_row1_m + 3 * cfg.rtg_row_pitch_m),
        "trolley_far_label": "rows 1..4",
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


def _slot_block_bay(snapshot, position_id):
    row = _position_row(snapshot, position_id)
    if row is None or row.get("position_kind") != "yard_slot":
        return None, None
    address = row.get("logical_address")
    if not isinstance(address, dict):
        return None, None
    block = address.get("block")
    bay = address.get("bay")
    return (
        str(block) if block not in (None, "") else None,
        str(bay) if bay not in (None, "") else None,
    )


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
    """Return [(label, lat, lon)] mean position per bay label of block."""
    layout = snapshot.get("layout") or {}
    grouped = {}
    for row in layout.get("operational_positions") or ():
        if not isinstance(row, dict) or row.get("position_kind") != "yard_slot":
            continue
        address = row.get("logical_address")
        if not isinstance(address, dict) or str(address.get("block") or "") != block:
            continue
        bay = address.get("bay")
        lat, lon = _finite(row.get("latitude")), _finite(row.get("longitude"))
        if bay in (None, "") or lat is None or lon is None:
            continue
        grouped.setdefault(str(bay), []).append((lat, lon))
    grid_ids = {
        grid.get("id")
        for grid in layout.get("storage_grids") or ()
        if isinstance(grid, dict) and str(grid.get("name") or "") == block
    }
    for row in layout.get("even_bays") or ():
        if not isinstance(row, dict) or row.get("storage_grid_id") not in grid_ids:
            continue
        bay = row.get("bay_name", row.get("label"))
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


def _fallback_bay(assignment, snapshot, block):
    if assignment is None:
        return None
    operation = assignment.operation
    for position_id in (operation.destination_position_id, operation.source_position_id):
        slot_block, bay = _slot_block_bay(snapshot, position_id)
        if bay is not None and (block is None or slot_block is None or slot_block == block):
            return bay
    return None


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

    block = bay = None
    if kind == KIND_RTG:
        snapshot = _snapshot(equipment)
        block = _rtg_block(equipment, assignment, snapshot)
        if block:
            bay = _project_bay(
                _bay_anchors(snapshot, block),
                _finite(equipment.latitude),
                _finite(equipment.longitude),
            )
        if bay is None:
            bay = _fallback_bay(assignment, snapshot, block)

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
        "reference": reference_for(kind),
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
