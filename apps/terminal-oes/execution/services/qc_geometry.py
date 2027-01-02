"""S6 (D-152 T-QC): QC discharge geometry for the real vessel slot.

Contract: vault Dev Team Notes/Design/BE-T-QC-S6-S7-contract-2026-12-29.md
(ded28ee), sections 3 and 4, following GD-D-152-T-QC-S6-design-2026-12-29
sections 4, 6.1, 6.2, 6.4, 6.6 and 7.

``resolve_qc_geometry`` is pure over S2 (``qc_slot_geometry``): it returns either
the complete real geometry or the whole-move fallback (18.1 m / 45.0 m).
Dispatch calls it once per ``qc_discharge``, stores the record with the QC lift
speeds as ``command.payload.data.qc_geometry``, and sends the metrics of the
chosen mode. S7 and S8 read the stored record.
"""

import copy
import logging
import math

from execution.services import qc_slot_geometry as SG

logger = logging.getLogger(__name__)

PLACEHOLDER_PICK_HEIGHT_M = 18.1
PLACEHOLDER_TROLLEY_OFFSET_M = 45.0
SET_DOWN_HEIGHT_M = 4.1

SOURCE_VESSEL_SLOT = "vessel_slot"
SOURCE_FALLBACK = "fallback"

REACH_FLAGS = frozenset({"beyond_outreach", "above_lift_limit", "below_lift_limit", "reach_unknown"})
INVALID_COMMAND_METRICS = "invalid_command_metrics"

METRIC_PICK_HEIGHT = "Command/PickHeightM"
METRIC_TROLLEY_OFFSET = "Command/TrolleyOffsetM"
METRIC_BELOW_DECK = "Command/BelowDeck"
METRIC_COAMING_TOP = "Command/CoamingTopM"
METRIC_NEIGHBOUR_TOP = "Command/NeighbourTopM"
METRIC_FALLBACK = "Command/QcGeometryFallback"
RESULT_FALLBACK = "Command/Result/QcGeometryFallback"


def _round(value):
    return round(float(value), 3)


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _fallback_record(flags, fallback_flags, vessel_slot):
    causing = [flag for flag in fallback_flags if flag not in REACH_FLAGS]
    if not causing:
        causing = [flag for flag in flags if flag not in REACH_FLAGS] or ["vessel_profile_missing"]
    return {
        "source": SOURCE_FALLBACK,
        "vessel_slot": copy.deepcopy(vessel_slot) if isinstance(vessel_slot, dict) else None,
        "pick_height_m": PLACEHOLDER_PICK_HEIGHT_M,
        "trolley_offset_m": PLACEHOLDER_TROLLEY_OFFSET_M,
        "below_deck": None,
        "coaming_top_m": None,
        "neighbour_top_m": None,
        "obstacle_height_m": PLACEHOLDER_PICK_HEIGHT_M,
        "bay_size": None,
        "bay_offset_m": None,
        "bow_direction": None,
        "flags": list(flags),
        "fallback": ",".join(causing),
    }


def resolve_qc_geometry(vessel_slot, carrier_visit_ids, vessel_profiles):
    """Real QC geometry for ``vessel_slot`` or the whole-move fallback.

    Returns a dict with ``source``, the stored geometry keys of contract
    section 4 (without ``configuration_revision`` and the lift speeds, which
    dispatch adds) and ``fallback``: the comma-separated fallback flags for a
    fallback record, else ``None``.
    """
    converted = SG.convert_vessel_slot(vessel_slot, carrier_visit_ids, vessel_profiles)
    flags = list(converted.get("flags") or [])
    causing = [flag for flag in flags if flag not in REACH_FLAGS]
    pick = _finite(converted.get("pick_height_m"))
    trolley = _finite(converted.get("trolley_offset_m"))
    below_deck = converted.get("below_deck")
    if causing or pick is None or trolley is None or not isinstance(below_deck, bool):
        fallback_flags = causing or flags or ["vessel_profile_missing"]
        return _fallback_record(flags, fallback_flags, vessel_slot)
    if trolley < 0.0:
        logger.warning("QC geometry: negative trolley_offset_m=%s; falling back.", trolley)
        if "trolley_offset_negative" not in flags:
            flags.append("trolley_offset_negative")
        return _fallback_record(flags, ["trolley_offset_negative"], vessel_slot)

    section_result = SG.vessel_cross_section(carrier_visit_ids, vessel_profiles)
    section = section_result.get("cross_section")
    section_flags = list(section_result.get("flags") or [])
    if not isinstance(section, dict):
        merged = flags + [f for f in section_flags if f not in flags]
        return _fallback_record(merged, section_flags or merged, vessel_slot)
    coaming = _finite(section.get("coaming_top_m"))
    if coaming is None:
        return _fallback_record(flags, section_flags, vessel_slot)

    if below_deck:
        neighbour = coaming
    else:
        deck_rows = section.get("deck_rows")
        deck_tiers = section.get("deck_tiers")
        if not isinstance(deck_rows, list) or not isinstance(deck_tiers, list):
            return _fallback_record(flags, section_flags, vessel_slot)
        crossed = False
        for row in deck_rows:
            offset = _finite(row.get("trolley_offset_m")) if isinstance(row, dict) else None
            if offset is None:
                return _fallback_record(flags, section_flags, vessel_slot)
            if offset < trolley:
                crossed = True
        if crossed:
            tops = [_finite(tier.get("top_m")) for tier in deck_tiers if isinstance(tier, dict)]
            if not tops or any(top is None for top in tops):
                return _fallback_record(flags, section_flags, vessel_slot)
            neighbour = max(tops)
        else:
            neighbour = coaming

    pick = _round(pick)
    trolley = _round(trolley)
    coaming = _round(coaming)
    neighbour = _round(neighbour)
    obstacle = _round(max(pick, SET_DOWN_HEIGHT_M, coaming, neighbour))
    bow = converted.get("bow_direction")
    return {
        "source": SOURCE_VESSEL_SLOT,
        "vessel_slot": copy.deepcopy(vessel_slot) if isinstance(vessel_slot, dict) else None,
        "pick_height_m": pick,
        "trolley_offset_m": trolley,
        "below_deck": below_deck,
        "coaming_top_m": coaming,
        "neighbour_top_m": neighbour,
        "obstacle_height_m": obstacle,
        "bay_size": converted.get("bay_size"),
        "bay_offset_m": converted.get("bay_offset_m"),
        "bow_direction": copy.deepcopy(bow) if isinstance(bow, dict) else None,
        "flags": flags,
        "fallback": None,
    }


def _leg_vessel_slot(operation):
    payload = operation.source_payload
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise TypeError("The released leg record is not an object.")
    return payload.get("vessel_slot")


def _order_visit_ids(order):
    payload = order.source_payload
    if payload is None:
        return None
    if not isinstance(payload, dict):
        return payload
    # Not the ``or []`` form: S2 classifies a malformed value itself.
    return payload.get("carrier_visit_ids")


def _lift_speed(value):
    number = _finite(value)
    if number is None or number <= 0:
        return 0.0
    return number


def qc_lift_speeds(snapshot, che_id):
    """``(lift_empty_m_per_min, lift_laden_m_per_min)`` of the QC's type.

    Same lookup as Godot: the CHE in ``equipment.ches`` by ``id``, then its
    type in ``equipment.types`` by ``equipment_type_id``. Missing, null or
    invalid values (older snapshots) store 0.0.
    """
    try:
        equipment = snapshot.get("equipment") if isinstance(snapshot, dict) else None
        if not isinstance(equipment, dict):
            return 0.0, 0.0
        type_id = None
        for che in equipment.get("ches") or []:
            if isinstance(che, dict) and che.get("id") == che_id:
                type_id = che.get("equipment_type_id")
                break
        if type_id is None:
            return 0.0, 0.0
        for item in equipment.get("types") or []:
            if isinstance(item, dict) and item.get("id") == type_id:
                return (
                    _lift_speed(item.get("lifting_speed_empty_m_per_min")),
                    _lift_speed(item.get("lifting_speed_full_load_m_per_min")),
                )
        return 0.0, 0.0
    except Exception:  # a malformed snapshot stores the default speeds
        logger.warning("QC lift speeds could not be read from the session snapshot.", exc_info=True)
        return 0.0, 0.0


STORED_KEYS = (
    "source", "configuration_revision", "vessel_slot", "pick_height_m", "trolley_offset_m",
    "below_deck", "coaming_top_m", "neighbour_top_m", "obstacle_height_m",
    "lift_empty_m_per_min", "lift_laden_m_per_min", "bay_size", "bay_offset_m",
    "bow_direction", "flags",
)


def qc_geometry_for_dispatch(session, order, operation, equipment, snapshot):
    """The stored ``qc_geometry`` record and the fallback metric value (or None).

    ``snapshot`` is the session-frozen site snapshot, read by the caller before
    this guarded step (note section 7). Only the input reads of the leg and
    order records and the pure lookup are caught: an unreadable leg record
    falls back with ``vessel_slot_missing``, any other error with
    ``vessel_profile_missing``.
    """
    try:
        vessel_slot = _leg_vessel_slot(operation)
    except Exception:
        logger.exception("QC geometry: unreadable leg record for leg %s.", operation.tos_leg_id)
        resolved = _fallback_record(["vessel_slot_missing"], ["vessel_slot_missing"], None)
    else:
        try:
            vessel_profiles = snapshot.get("vessel_profiles") if isinstance(snapshot, dict) else None
            resolved = resolve_qc_geometry(vessel_slot, _order_visit_ids(order), vessel_profiles)
        except Exception:
            logger.exception(
                "QC geometry: lookup failed for leg %s; sending the fallback.", operation.tos_leg_id,
            )
            resolved = _fallback_record(
                ["vessel_profile_missing"], ["vessel_profile_missing"], vessel_slot,
            )
    lift_empty, lift_laden = qc_lift_speeds(snapshot, equipment.tos_che_id)
    resolved["configuration_revision"] = session.configuration_revision
    resolved["lift_empty_m_per_min"] = lift_empty
    resolved["lift_laden_m_per_min"] = lift_laden
    record = {key: resolved[key] for key in STORED_KEYS}
    fallback = resolved["fallback"] if record["source"] == SOURCE_FALLBACK else None
    return record, fallback


def qc_geometry_metrics(record, fallback):
    """Sparkplug metrics of the chosen mode (contract section 3)."""
    metrics = [
        {"name": METRIC_PICK_HEIGHT, "type": "Double", "value": float(record["pick_height_m"])},
        {"name": METRIC_TROLLEY_OFFSET, "type": "Double", "value": float(record["trolley_offset_m"])},
    ]
    if record["source"] == SOURCE_FALLBACK:
        metrics.append({"name": METRIC_FALLBACK, "type": "String", "value": fallback})
        return metrics
    metrics.extend([
        {"name": METRIC_BELOW_DECK, "type": "Boolean", "value": bool(record["below_deck"])},
        {"name": METRIC_COAMING_TOP, "type": "Double", "value": float(record["coaming_top_m"])},
        {"name": METRIC_NEIGHBOUR_TOP, "type": "Double", "value": float(record["neighbour_top_m"])},
    ])
    return metrics


def leg_started_qc_geometry(command, reported_fallback):
    """Deep copy of the command's ``qc_geometry`` for ``leg_started``, or None.

    When Godot reported ``invalid_command_metrics`` the event copy becomes the
    fallback record Godot used, keeping the lift speeds, slot and revision.
    """
    payload = command.payload if isinstance(command.payload, dict) else {}
    data = payload.get("data")
    record = data.get("qc_geometry") if isinstance(data, dict) else None
    if not isinstance(record, dict):
        return None
    copied = copy.deepcopy(record)
    if reported_fallback == INVALID_COMMAND_METRICS:
        copied["source"] = SOURCE_FALLBACK
        flags = list(copied.get("flags") or [])
        if INVALID_COMMAND_METRICS not in flags:
            flags.append(INVALID_COMMAND_METRICS)
        copied["flags"] = flags
        copied["pick_height_m"] = PLACEHOLDER_PICK_HEIGHT_M
        copied["trolley_offset_m"] = PLACEHOLDER_TROLLEY_OFFSET_M
        copied["obstacle_height_m"] = PLACEHOLDER_PICK_HEIGHT_M
        copied["below_deck"] = None
        copied["coaming_top_m"] = None
        copied["neighbour_top_m"] = None
    return copied
