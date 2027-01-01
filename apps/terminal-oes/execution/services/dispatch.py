import logging
import random
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from execution.models import (
    CarrierVisitProjection,
    DispatchAssignment,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
    SimulationSession,
    SiteProjection,
)
from execution.services.events import finalize_outbox_event, queue_execution_event
from execution.sparkplug import encode_payload

logger = logging.getLogger(__name__)

# Fixed namespace for OES-derived ids (HandoffId, business event ids). Changing it
# changes every derived id, so it is part of the D-016 determinism contract.
OES_ID_NAMESPACE = uuid.UUID("6f1c1e52-3b0a-4f43-9d4e-0c6b7e0a0003")

COMMAND_EXECUTE_ORDER_LEG = "execute_order_leg"
COMMAND_QC_DISCHARGE = "qc_discharge"
COMMAND_QC_LOAD = "qc_load"
COMMAND_ASSIGN_HANDOFF = "assign_handoff"
COMMAND_CANCEL = "cancel"  # TCL-014a HeadlessSimulator.gd COMMAND_CANCEL
QC_EQUIPMENT_TYPE_CODES = {"STS", "QC"}
TERMINAL_COMMAND_STATES = {
    EquipmentCommand.COMPLETE,
    EquipmentCommand.FAILED,
    EquipmentCommand.CANCELLED,
}
DONE_OPERATION_STATES = {ExecutionOperation.COMPLETE, ExecutionOperation.CANCELLED}
ACTIVE_OPERATION_STATES = {ExecutionOperation.DISPATCHED, ExecutionOperation.WORKING}

# TCL-028: machine codes on dispatch refusals (``ValidationError.code``), so the
# ``dispatch-next`` API can map them to 409/400 and recognise a re-call.
DISPATCH_ORDER_NOT_RELEASED = "order_not_released"
DISPATCH_NOTHING_TO_DISPATCH = "nothing_to_dispatch"
DISPATCH_ALREADY_DISPATCHED = "already_dispatched"
DISPATCH_WAITING_FOR_HANDOFF = "waiting_for_handoff"
DISPATCH_EARLIER_INCOMPLETE = "earlier_operation_incomplete"
DISPATCH_OPERATION_NOT_PLANNABLE = "operation_not_plannable"
DISPATCH_NO_SIMULATION = "no_simulation"
DISPATCH_NO_EQUIPMENT = "no_equipment"
DISPATCH_EQUIPMENT_INVALID = "equipment_invalid"
# D-127 (Yael, 4 A): a released order of a vessel visit that is no longer In
# Operation (forced to Work complete, or Departed) is not dispatched.
DISPATCH_VISIT_NOT_IN_OPERATION = "visit_not_in_operation"
# TL TCL-028: the failure_reason / leg_failed ``reason`` of a failed leg whose
# result carries no Command/Result/Reason (missing, null or blank).
DEFAULT_FAILURE_REASON = "UNSPECIFIED"
# D-049 (Yael, 2026-11-15): once the box is on a truck (the QC -> TT hand-off
# has transferred custody), an operator cancel is refused and the order
# completes as planned. MiniTOS applies the same rule (same code).
CANCEL_REFUSED_IN_TRANSIT = "cancel_refused_in_transit"
# QA M1: a request body that fails validation (HTTP 400, with DRF ``errors``).
DISPATCH_INVALID_REQUEST = "invalid_request"
# TL review S-1: a leg is in flight, but its session is stopped or offline, so
# the leg can never progress; a re-call must not look like a healthy no-op.
DISPATCH_SIMULATION_NOT_RUNNING = "simulation_not_running"
# D-128 part D (Yael, 14 Dec 2026): OES picks the RTG that serves the
# destination block instead of any idle RTG. No RTG of the session serves it.
DISPATCH_NO_RTG_SERVES_BLOCK = "no_rtg_serves_block"
# D-128 part D: the RTG leg's destination block cannot be read on a Site whose
# RTGs have blocks (fail closed, like the simulator's rtg_block_unknown, C).
DISPATCH_RTG_DESTINATION_BLOCK_UNKNOWN = "rtg_destination_block_unknown"
# D-128 part D: a manual dispatch names an RTG that does not serve the block.
DISPATCH_RTG_BLOCK_MISMATCH = "rtg_block_mismatch"
RTG_EQUIPMENT_TYPE_CODES = {"RTG"}
# Godot destination_block_code (D-128 A): BLOCK01.7.3.01 (MiniTOS) and the
# older BLOCK01-03-02-1. A lane or lane-position code names no slot block.
_SLOT_BLOCK_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9]*)(?:\.[0-9]+\.[0-9]+\.[0-9]+|-[0-9]+-[0-9]+-[0-9]+)$"
)
SIMULATION_NOT_RUNNING_MESSAGE = (
    "A leg of this order is still dispatched, but its simulation session is not "
    "running and connected (stopped, or the Edge Node is offline). The leg cannot "
    "progress; restart or reset the simulation."
)
# POL-13 / D-103(1) (``Design/POL-13-sim-check.md`` §2, §5 item 2): Godot
# rejects a DCMD sent to a CHE that still holds a command with ``che_busy``,
# or ``handoff_already_active`` when the CHE holds a hand-off. That is a
# dispatch fault (sent too early), not a machine fault: it is labelled
# "dispatch rejected: equipment not ready" and kept out of equipment-failure
# counts. The raw reason is still stored and sent as is (§3.2c).
PREMATURE_DISPATCH_REASONS = frozenset({"che_busy", "handoff_already_active"})
FAILURE_CATEGORY_DISPATCH_REJECTED = "dispatch_rejected"
FAILURE_CATEGORY_EQUIPMENT = "equipment_failure"
DISPATCH_REJECTED_NOT_READY_LABEL = "dispatch rejected: equipment not ready"
NO_EQUIPMENT_MESSAGE = "No fresh, available CHE satisfies this operation."
EQUIPMENT_INVALID_MESSAGE = (
    "The requested CHE is not a fresh, available CHE of the right type in the active session."
)
# Refusals that only mean "the current step is still in flight": with a live
# leg, a re-call of dispatch-next is an idempotent no-op (A-18).
DISPATCH_IN_FLIGHT_CODES = frozenset({
    DISPATCH_NOTHING_TO_DISPATCH,
    DISPATCH_ALREADY_DISPATCHED,
    DISPATCH_WAITING_FOR_HANDOFF,
    DISPATCH_EARLIER_INCOMPLETE,
})


def is_premature_dispatch_reason(reason):
    """True for a Godot rejection of a DCMD that was sent too early."""
    return str(reason or "").strip().lower() in PREMATURE_DISPATCH_REASONS


def failure_category(reason):
    """``dispatch_rejected`` for a premature-DCMD rejection, ``equipment_failure``
    for any other failure reason, ``None`` when there is no failure reason."""
    if not str(reason or "").strip():
        return None
    if is_premature_dispatch_reason(reason):
        return FAILURE_CATEGORY_DISPATCH_REJECTED
    return FAILURE_CATEGORY_EQUIPMENT


def failure_label(reason):
    """Operator wording for a failure reason: the D-103(1) label for a premature
    DCMD, else the raw reason (``None`` when there is none)."""
    if not str(reason or "").strip():
        return None
    if is_premature_dispatch_reason(reason):
        return DISPATCH_REJECTED_NOT_READY_LABEL
    return str(reason)


def order_has_live_leg(order):
    """True while any leg of the order is dispatched or working (TCL-028)."""
    return order.operations.filter(status__in=ACTIVE_OPERATION_STATES).exists()


def live_leg_session_running(order):
    """TL review S-1: True when a live leg's DCMD belongs to a session that is
    running and node-connected (NBIRTH seen, no NDEATH, no stop requested)."""
    return SimulationSession.objects.filter(
        desired_state=SimulationSession.RUNNING_DESIRED,
        actual_state=SimulationSession.RUNNING,
        node_connected=True,
        commands__assignment__operation__order=order,
        commands__assignment__operation__status__in=ACTIVE_OPERATION_STATES,
    ).exists()


def derived_id(*parts):
    """Deterministic UUID for OES-derived identities (D-016)."""
    return uuid.uuid5(OES_ID_NAMESPACE, ":".join(str(part) for part in parts))


def event_time(event_ms):
    """Business-event time from ``Event/TimeMs`` (contract §2.1), else None."""
    if event_ms is None:
        return None
    return datetime.fromtimestamp(int(event_ms) / 1000, tz=datetime_timezone.utc)


def is_handoff_boundary(giver_operation):
    """T-006: a leg that ends without a yard position hands its container to the next CHE."""
    return giver_operation.destination_inventory_position_id is None


def _is_qc(equipment):
    return (equipment.equipment_type_code or "").upper() in QC_EQUIPMENT_TYPE_CODES


def _pending_handoff_for(equipment, session):
    """A CHE is busy while it has a pending hand-off *in this session* (TL review B-2)."""
    return Handoff.objects.filter(
        Q(giver_equipment=equipment) | Q(receiver_equipment=equipment),
        status=Handoff.PENDING,
        simulation_session=session,
    ).exists()


def _plan_dispatch(order):
    """Return ``(giver_or_single, receiver, chained)`` for the next dispatch step.

    * single: one leg, no hand-off at its end (``receiver`` is None).
    * pair: both legs are planned and the first ends in a hand-off (B1, T-006).
    * chained: the giver is already active, its own incoming hand-off has
      transferred, and its leg ends in a hand-off (Q18: TT→RTG after QC→TT).
    """
    operations = list(order.operations.select_for_update().order_by("sequence"))
    for index, operation in enumerate(operations):
        if operation.status in DONE_OPERATION_STATES:
            continue
        if operation.status in ACTIVE_OPERATION_STATES:
            continue
        if operation.status != ExecutionOperation.PLANNED:
            raise ValidationError(
                "The next order operation is already assigned or blocked.",
                code=DISPATCH_OPERATION_NOT_PLANNABLE,
            )
        previous = operations[index - 1] if index else None
        following = operations[index + 1] if index + 1 < len(operations) else None
        if previous is None or previous.status == ExecutionOperation.COMPLETE:
            if any(earlier.status not in DONE_OPERATION_STATES for earlier in operations[:index]):
                raise ValidationError(
                    "An earlier order operation is not complete.", code=DISPATCH_EARLIER_INCOMPLETE,
                )
            if following is not None and is_handoff_boundary(operation):
                if following.status != ExecutionOperation.PLANNED:
                    raise ValidationError(
                        "The hand-off receiver leg is not plannable.",
                        code=DISPATCH_OPERATION_NOT_PLANNABLE,
                    )
                return operation, following, False
            return operation, None, False
        if previous.status in ACTIVE_OPERATION_STATES and is_handoff_boundary(previous):
            incoming = previous.incoming_handoffs.first()
            if incoming is not None and incoming.status != Handoff.TRANSFERRED:
                raise ValidationError(
                    "Q18: the next hand-off waits until the previous hand-off has transferred.",
                    code=DISPATCH_WAITING_FOR_HANDOFF,
                )
            if previous.outgoing_handoffs.exists():
                raise ValidationError(
                    "The order's next hand-off is already dispatched.",
                    code=DISPATCH_ALREADY_DISPATCHED,
                )
            return previous, operation, True
        raise ValidationError(
            "An earlier order operation is not complete.", code=DISPATCH_EARLIER_INCOMPLETE,
        )
    raise ValidationError(
        "The order has no remaining operation to dispatch.", code=DISPATCH_NOTHING_TO_DISPATCH,
    )


def _eligible_equipment(operation, session):
    stale_seconds = int(getattr(settings, "EQUIPMENT_STALE_SECONDS", 60))
    query = EquipmentState.objects.select_for_update().filter(
        site=operation.order.site,
        simulation_session=session,
        powered_on=True,
        is_available=True,
        working=False,
        is_dispatched=False,
        is_in_maintenance=False,
        device_connected=True,
        data_valid=True,
        last_seen_at__gte=timezone.now() - timedelta(seconds=stale_seconds),
    )
    if operation.required_equipment_type_id:
        query = query.filter(equipment_type_id=operation.required_equipment_type_id)
    return list(query)


def _is_rtg(equipment):
    return (equipment.equipment_type_code or "").upper() in RTG_EQUIPMENT_TYPE_CODES


class _MalformedLiveSnapshot(dict):
    """Empty stand-in for a non-object live snapshot; dispatch still reads a dict."""


@dataclass
class SweepContext:
    """Per-sweep cache shared across orders in one ``auto_dispatch_sweep``.

    Avoids reloading the ~319 KB ``SimulationSession.bootstrap_payload`` or
    ``SiteProjection.snapshot_payload`` per order while staying strictly scoped
    to a single sweep (never stale across sweeps or tests).
    """
    session_id: object = None
    site_id: int | None = None
    _snapshot_loaded: bool = False
    _session_snapshot: dict = field(default_factory=dict)
    _rtg_blocks_loaded: bool = False
    _rtg_blocks: dict = field(default_factory=dict)
    _rtg_type_ids_loaded: bool = False
    _rtg_type_ids: set = field(default_factory=set)
    last_assigned_equipment_ids: list = field(default_factory=list)

    def get_session_snapshot(self, session, site):
        if not self._snapshot_loaded:
            self._session_snapshot = _load_session_site_snapshot(session, site)
            self._snapshot_loaded = True
        return self._session_snapshot


def _load_session_site_snapshot(session, site):
    """Read the session's frozen bootstrap snapshot (without locking the row),
    falling back to the Site's current snapshot."""
    boot = None
    if isinstance(session, SimulationSession):
        if "bootstrap_payload" in session.get_deferred_fields():
            boot = SimulationSession.objects.values_list(
                "bootstrap_payload", flat=True,
            ).get(pk=session.pk)
        else:
            boot = session.bootstrap_payload
    else:
        boot = getattr(session, "bootstrap_payload", None)
    projection = boot.get("projection") if isinstance(boot, dict) else None
    if isinstance(projection, dict) and projection:
        return projection
    snapshot = getattr(site, "snapshot_payload", None)
    if isinstance(snapshot, dict):
        return snapshot
    if site is None:
        return {}
    # Keep the marker in the sweep cache without changing other dispatch readers.
    return _MalformedLiveSnapshot()


def _session_site_snapshot(session, site, *, sweep_context=None):
    """The Site snapshot the simulator was bootstrapped with (frozen on the
    session), else the Site's current snapshot. Godot reads each RTG's
    ``block_code`` from that bootstrap, so OES uses the same data."""
    if sweep_context is not None:
        return sweep_context.get_session_snapshot(session, site)
    return _load_session_site_snapshot(session, site)


def _session_rtg_blocks(operation, session, *, sweep_context=None):
    """``{tos_che_id: block code}`` of the session's RTGs that have a block.

    BL-53c ``che_block_codes``: an RTG's block is the yard block that is its
    MiniTOS ``current_asset``. Empty when no RTG of the Site has a block (legacy
    or test Sites): D-128 D then does not apply and any idle RTG is chosen.
    """
    if sweep_context is not None and sweep_context._rtg_blocks_loaded:
        return sweep_context._rtg_blocks
    site = operation.order.site
    from execution.services.simulations import che_block_codes  # circular at import

    blocks = che_block_codes(_session_site_snapshot(session, site, sweep_context=sweep_context))
    if not blocks:
        result = {}
    else:
        rtg_ids = {
            che_id for che_id, type_code in EquipmentState.objects.filter(
                site_id=operation.order.site_id, simulation_session=session,
            ).values_list("tos_che_id", "equipment_type_code")
            if (type_code or "").upper() in RTG_EQUIPMENT_TYPE_CODES
        }
        result = {che_id: code for che_id, code in blocks.items() if che_id in rtg_ids}
    if sweep_context is not None:
        sweep_context._rtg_blocks = result
        sweep_context._rtg_blocks_loaded = True
    return result


def _operation_is_rtg_leg(operation, session, *, sweep_context=None):
    type_id = operation.required_equipment_type_id
    if type_id is None:
        return False
    if sweep_context is not None:
        if not sweep_context._rtg_type_ids_loaded:
            sweep_context._rtg_type_ids = {
                tid for tid, code in EquipmentState.objects.filter(
                    site_id=operation.order.site_id, simulation_session=session,
                ).values_list("equipment_type_id", "equipment_type_code")
                if tid is not None and (code or "").upper() in RTG_EQUIPMENT_TYPE_CODES
            }
            sweep_context._rtg_type_ids_loaded = True
        return type_id in sweep_context._rtg_type_ids
    return any(
        (code or "").upper() in RTG_EQUIPMENT_TYPE_CODES
        for code in EquipmentState.objects.filter(
            site_id=operation.order.site_id, simulation_session=session, equipment_type_id=type_id,
        ).values_list("equipment_type_code", flat=True)
    )


def _snapshot_position(snapshot, position_id):
    if position_id is None:
        return None
    layout = snapshot.get("layout") or {}
    if not isinstance(layout, dict):
        return None
    return next(
        (row for row in layout.get("operational_positions") or ()
         if isinstance(row, dict) and row.get("id") == position_id),
        None,
    )


def _position_block(snapshot, position_id):
    """Block of a yard slot position in the snapshot, else None."""
    row = _snapshot_position(snapshot, position_id)
    if row is None:
        return None
    address = row.get("logical_address")
    if isinstance(address, dict):
        block = str(address.get("block") or "").strip()
        if block:
            return block
    if row.get("position_kind") == "yard_slot":
        layout = snapshot.get("layout") or {}
        asset = next(
            (a for a in layout.get("assets") or ()
             if isinstance(a, dict) and a.get("id") == row.get("asset_id")),
            None,
        )
        if asset and asset.get("asset_kind") == "yard_block":
            return str(asset.get("code") or "").strip() or None
    code = row.get("code")
    found = _SLOT_BLOCK_RE.match(code.strip()) if isinstance(code, str) else None
    return found.group(1) if found else None


def _lane_block(snapshot, position_id):
    """Block of the ``BLOCKxx-TL`` transfer lane holding ``position_id``, else None."""
    code = snapshot_lane_code_from(snapshot, position_id)
    if code and code.endswith("-TL"):
        return code[:-3].strip() or None
    return None


def snapshot_lane_code_from(snapshot, position_id):
    """``snapshot_lane_code`` on a given snapshot dict."""
    class _Site:
        snapshot_payload = snapshot
    return snapshot_lane_code(_Site, position_id)


def rtg_leg_block(operation, snapshot):
    """D-128 D: the block an RTG leg works in, else None.

    A discharge RTG leg ends on its yard slot, so the destination decides: the
    destination position when it is a yard slot in the snapshot, else the
    leg's ``destination_position_code`` (both slot formats). A destination code
    that is sent but is not a slot code is not replaced by a guess (None).

    Only when no destination is given at all does the source decide: the
    source yard slot (a yard pickup) or the ``BLOCKxx-TL`` lane the leg starts
    at (the discharge H2 lane). None when nothing names a block.
    """
    block = _position_block(snapshot, operation.destination_position_id)
    if block:
        return block
    payload = operation.source_payload if isinstance(operation.source_payload, dict) else {}
    raw = payload.get("destination_position_code")
    if raw is not None and not isinstance(raw, str):
        return None  # malformed (#163): never read as "no code"
    code = (raw or "").strip()
    if code:
        found = _SLOT_BLOCK_RE.match(code)
        return found.group(1) if found else None
    if _snapshot_position(snapshot, operation.destination_position_id) is not None:
        # A known destination that is not a yard slot (a transfer lane): the
        # block the RTG picks the box up from.
        return (
            _position_block(snapshot, operation.source_position_id)
            or _lane_block(snapshot, operation.destination_position_id)
        )
    if operation.destination_position_id is not None:
        return None
    block = _position_block(snapshot, operation.source_position_id)
    if block:
        return block
    source = payload.get("source_position_code")
    if isinstance(source, str):
        found = _SLOT_BLOCK_RE.match(source.strip())
        if found:
            return found.group(1)
    return _lane_block(snapshot, operation.source_position_id)


def _rtg_block_rule(operation, session, *, sweep_context=None):
    """``(block, serving_che_ids)`` when D-128 D applies to ``operation``, else None.

    Raises when the destination block is unknown or no RTG of the session
    serves it.
    """
    if not _operation_is_rtg_leg(operation, session, sweep_context=sweep_context):
        return None
    blocks = _session_rtg_blocks(operation, session, sweep_context=sweep_context)
    if not blocks:
        return None
    snapshot = _session_site_snapshot(session, operation.order.site, sweep_context=sweep_context)
    block = rtg_leg_block(operation, snapshot)
    if not block:
        raise ValidationError(
            "The destination block of this RTG leg is unknown; "
            "no RTG can be chosen for it.",
            code=DISPATCH_RTG_DESTINATION_BLOCK_UNKNOWN,
        )
    serving = {che_id for che_id, served in blocks.items() if served == block}
    if not serving:
        raise ValidationError(
            f"No RTG serves destination block {block}.",
            code=DISPATCH_NO_RTG_SERVES_BLOCK,
        )
    return block, serving


def session_event_ms(session, event_ms=None):
    """Event time on the simulator clock (TL review S-3 / A-6).

    ``event_ms`` when the result carried Event/TimeMs; otherwise the session's
    current sim time (Sim/StartEpochMs + latest Sim/TimeMs), so idle-since never
    mixes wall time with sim time. Wall time only when there is no simulator
    clock at all (no session, or a session that never reported its epoch).
    """
    if event_ms is not None:
        return int(event_ms)
    if session is not None and session.start_epoch_ms is not None:
        return int(session.start_epoch_ms) + int(session.last_sim_time_ms or 0)
    return int(timezone.now().timestamp() * 1000)


def select_equipment(candidates, *, seed, order_id):
    """D-014/T-007: the CHE idle longest on Event/TimeMs; ties by a PRNG seeded from Sim/Seed + OrderId.

    Candidates are sorted by ``tos_che_id`` before the draw so the choice never
    depends on database row order (D-016). A CHE with no recorded idle time
    counts as idle since the start of the run (0).
    """
    if not candidates:
        return None
    ordered = sorted(candidates, key=lambda item: item.tos_che_id)
    earliest = min(item.idle_since_event_ms or 0 for item in ordered)
    tied = [item for item in ordered if (item.idle_since_event_ms or 0) == earliest]
    if len(tied) == 1:
        return tied[0]
    if seed is None:
        # TL review S-6: never draw from an unseeded (silently 0) PRNG; a
        # session without Sim/Seed cannot break a tie reproducibly (D-016).
        raise ValidationError(
            "D-016: Sim/Seed is missing for this session; cannot break the CHE tie.",
        )
    rng = random.Random(f"{seed}:{order_id}")
    return tied[rng.randrange(len(tied))]


def _explicit_equipment(equipment_id, order, operation, session):
    equipment = EquipmentState.objects.select_for_update().filter(
        pk=equipment_id,
        site=order.site,
        powered_on=True,
        is_available=True,
        working=False,
        is_dispatched=False,
        is_in_maintenance=False,
        device_connected=True,
        data_valid=True,
        simulation_session=session,
    ).first()
    if equipment and operation.required_equipment_type_id:
        if equipment.equipment_type_id != operation.required_equipment_type_id:
            equipment = None
    return equipment


def _refuse_wrong_block_rtg(equipment_id, order, operation, session):
    """D-128 D on manual dispatch: the named CHE must serve the RTG leg's block."""
    rule = _rtg_block_rule(operation, session)
    if rule is None:
        return
    block, serving = rule
    named = EquipmentState.objects.filter(pk=equipment_id, site=order.site).first()
    if named is None or not _is_rtg(named) or named.tos_che_id in serving:
        return
    blocks = _session_rtg_blocks(operation, session)
    served = blocks.get(named.tos_che_id)
    where = f"serves block {served}" if served else "has no block"
    raise ValidationError(
        f"{named.name} {where}; this RTG leg is for destination block {block}.",
        code=DISPATCH_RTG_BLOCK_MISMATCH,
    )


def _choose(operation, session, order, *, exclude=(), sweep_context=None):
    candidates = [
        item for item in _eligible_equipment(operation, session)
        if item.pk not in exclude and not _pending_handoff_for(item, session)
    ]
    rule = _rtg_block_rule(operation, session, sweep_context=sweep_context)
    if rule is not None:
        block, serving = rule
        candidates = [item for item in candidates if item.tos_che_id in serving]
        if not candidates:
            raise ValidationError(
                f"No RTG serving destination block {block} is available.",
                code=DISPATCH_NO_EQUIPMENT,
            )
    equipment = select_equipment(candidates, seed=session.seed, order_id=order.tos_order_id)
    if equipment is None:
        raise ValidationError(NO_EQUIPMENT_MESSAGE, code=DISPATCH_NO_EQUIPMENT)
    return equipment


def _command_topic(session, equipment):
    device_id = equipment.sparkplug_device_id
    if not device_id:
        # R4.1/Q11: no silent CHE_<id> fallback; the device id comes from DBIRTH.
        raise ValidationError("The selected CHE has no Sparkplug device id (no DBIRTH yet).")
    return "spBv1.0/{}/DCMD/{}/{}".format(
        session.sparkplug_group_id,
        session.sparkplug_node_id,
        device_id,
    )


def command_ttl_seconds(session):
    """Sim/Timing/CommandTtlS from NBIRTH, else the OES default (600 s sim)."""
    if session is not None and session.command_ttl_s:
        return int(session.command_ttl_s)
    return int(getattr(settings, "EQUIPMENT_COMMAND_TTL_SIM_SECONDS", 600))


def command_expiry_sim_ms(session, anchor_sim_ms=None):
    """TCL-028: ``Command/ExpiresAtMs`` on the Sim/TimeMs clock.

    ``anchor_sim_ms`` is the Sim/TimeMs of the result that caused the command
    (H1 transfer for H2, the time-out for cancels), so the value is identical
    on a rerun (D-016). Operator-triggered dispatches fall back to the highest
    Sim/TimeMs seen in the session.
    """
    ttl_ms = command_ttl_seconds(session) * 1000
    anchor = session.last_sim_time_ms if anchor_sim_ms is None else int(anchor_sim_ms)
    return int(anchor or 0) + ttl_ms


def _base_metrics(command, assignment, session, order, equipment, expires_at_sim_ms):
    return [
        {"name": "Command/Id", "type": "String", "value": str(command.command_id)},
        {"name": "Command/Type", "type": "String", "value": command.command_type},
        {"name": "Command/AssignmentId", "type": "String", "value": str(assignment.pk)},
        {"name": "Command/SessionId", "type": "String", "value": str(session.pk)},
        {"name": "Command/SiteId", "type": "String", "value": str(order.site.source_id)},
        {
            "name": "Command/ConfigurationRevision",
            "type": "Int64",
            "value": session.configuration_revision,
        },
        {"name": "Command/ExpiresAtMs", "type": "Int64", "value": expires_at_sim_ms},
        {"name": "Command/CheId", "type": "Int64", "value": equipment.tos_che_id},
        {"name": "Command/OrderId", "type": "Int64", "value": order.tos_order_id},
    ]


def snapshot_lane_code(site, position_id):
    """Code of the transfer lane (MiniTOS ``TransferInterface``) that holds
    operational position ``position_id`` in the Site snapshot OES projected,
    else None. Read from the position's ``logical_address['interface']``,
    else through ``interface_positions`` -> ``transfer_interfaces``."""
    if position_id is None:
        return None
    # Linear scan per command: fine for import_v1 (a few hundred rows). Cache
    # per Site revision if layouts grow (GD review of #68, N3).
    layout = (site.snapshot_payload or {}).get("layout") or {}
    position = next(
        (row for row in layout.get("operational_positions") or ()
         if isinstance(row, dict) and row.get("id") == position_id),
        None,
    )
    if position is None:
        return None
    address = position.get("logical_address")
    code = str(address.get("interface") or "").strip() if isinstance(address, dict) else ""
    if code:
        return code
    slot = next(
        (row for row in layout.get("interface_positions") or ()
         if isinstance(row, dict) and row.get("id") == position.get("interface_position_id")),
        None,
    )
    if slot is None:
        return None
    lane = next(
        (row for row in layout.get("transfer_interfaces") or ()
         if isinstance(row, dict) and row.get("id") == slot.get("transfer_interface_id")),
        None,
    )
    return (str(lane.get("code") or "").strip() or None) if lane else None


def transfer_position_code(handoff):
    """BL-53c: ``Command/TransferPositionCode`` of a hand-off: the code of the
    transfer lane its transfer position belongs to (``QC01-L1`` for H1,
    ``BLOCK01-TL`` for H2), from the Site snapshot the simulator was
    bootstrapped with.

    It is the lane code, not the position code (``BLOCK01-TL.01``), because
    Godot reads it that way: ``lane_block_code`` takes the served block from a
    code that *ends* in ``-TL`` (HeadlessSimulator.gd, and its unit test sends
    ``BLOCK01-TL``). ``transfer_position_id`` (the giver leg's destination,
    else the receiver leg's source) still names the exact position. None if
    the snapshot does not know the position or its lane."""
    return snapshot_lane_code(handoff.order.site, handoff.transfer_position_id)


def _handoff_data(handoff, role, counterpart):
    if handoff is None:
        return {}
    return {
        "handoff_id": str(handoff.handoff_id),
        "handoff_role": role,
        "counterpart_che_id": counterpart.tos_che_id,
        "transfer_position_id": handoff.transfer_position_id,
        "transfer_position_code": transfer_position_code(handoff),
    }


def _handoff_metrics(data):
    if not data:
        return []
    metrics = [
        {"name": "Command/HandoffId", "type": "String", "value": data["handoff_id"]},
        {"name": "Command/HandoffRole", "type": "String", "value": data["handoff_role"]},
        {"name": "Command/CounterpartCheId", "type": "Int64", "value": data["counterpart_che_id"]},
    ]
    if data.get("transfer_position_id") is not None:
        metrics.append({
            "name": "Command/TransferPositionId",
            "type": "Int64",
            "value": data["transfer_position_id"],
        })
    if data.get("transfer_position_code"):
        # BL-53c: Godot's RTG block check reads the lane code from here.
        metrics.append({
            "name": "Command/TransferPositionCode",
            "type": "String",
            "value": data["transfer_position_code"],
        })
    return metrics


def _issue_leg_command(
    session, order, operation, equipment, assignment, *, handoffs=(), anchor_sim_ms=None,
    sweep_context=None,
):
    """Create and queue the leg DCMD. ``handoffs`` is ``[(handoff, role, counterpart)]``."""
    topic = _command_topic(session, equipment)
    expires_at = command_expiry_sim_ms(session, anchor_sim_ms)
    roles = {role for _handoff, role, _counterpart in handoffs}
    if _is_qc(equipment) and Handoff.GIVER in roles:
        command_type = COMMAND_QC_DISCHARGE
    elif _is_qc(equipment) and Handoff.RECEIVER in roles:
        command_type = COMMAND_QC_LOAD
    else:
        command_type = COMMAND_EXECUTE_ORDER_LEG
    command = EquipmentCommand.objects.create(
        assignment=assignment,
        simulation_session=session,
        command_type=command_type,
        topic=topic,
        expires_at_sim_ms=expires_at,
    )
    # A leg carries at most one hand-off per DCMD (Q18). A receiver that later
    # gives (TT in H2) gets it through ``assign_handoff``.
    handoff_data = _handoff_data(*handoffs[0]) if handoffs else {}
    data = {
        "command": command.command_type,
        "order_id": order.tos_order_id,
        "leg_id": operation.tos_leg_id,
        "che_id": equipment.tos_che_id,
        "container_visit_id": order.container_visit_id,
        "container_number": order.container_number or None,
        "source_position_id": operation.source_position_id,
        "destination_position_id": operation.destination_position_id,
        "source_inventory_position_id": operation.source_inventory_position_id,
        "destination_inventory_position_id": operation.destination_inventory_position_id,
        "destination_position_code": (
            (operation.source_payload or {}).get("destination_position_code") or None
        ),
        "source_latitude": operation.source_latitude,
        "source_longitude": operation.source_longitude,
        "destination_latitude": operation.destination_latitude,
        "destination_longitude": operation.destination_longitude,
        "movement_mode": operation.required_movement_mode,
        **handoff_data,
    }
    # S6 (D-152 T-QC): QC discharge geometry, stored before the command is saved.
    qc_geometry_record = None
    qc_fallback = None
    if command_type == COMMAND_QC_DISCHARGE:
        from execution.services.qc_geometry import qc_geometry_for_dispatch

        # The snapshot read is not guarded (note section 7).
        snapshot = _session_site_snapshot(session, order.site, sweep_context=sweep_context)
        qc_geometry_record, qc_fallback = qc_geometry_for_dispatch(
            session, order, operation, equipment, snapshot,
        )
        data["qc_geometry"] = qc_geometry_record
    command.payload = {
        "schema": "scms.equipment.command.v1",
        "command_id": str(command.command_id),
        "site": {"id": str(order.site.source_id), "code": order.site.code},
        "session": {
            "id": str(session.pk),
            "configuration_revision": session.configuration_revision,
            "expires_at_sim_ms": expires_at,
        },
        "data": data,
    }
    command.save(update_fields=["payload"])
    metrics = _base_metrics(command, assignment, session, order, equipment, expires_at)
    metrics.extend([
        {"name": "Command/LegId", "type": "Int64", "value": operation.tos_leg_id},
        {
            "name": "Command/MovementMode",
            "type": "String",
            "value": operation.required_movement_mode,
        },
    ])
    optional_metrics = [
        ("Command/ContainerVisitId", "Int64", data.get("container_visit_id")),
        ("Command/ContainerNumber", "String", data.get("container_number")),
        ("Command/SourcePositionId", "Int64", data.get("source_position_id")),
        # Destination names as read by Godot TCL-014b (contract rev 9.3).
        ("Command/DestinationPositionId", "Int64", data.get("destination_position_id")),
        ("Command/DestinationPositionCode", "String", data.get("destination_position_code")),
        (
            "Command/SourceInventoryPositionId",
            "Int64",
            data.get("source_inventory_position_id"),
        ),
        (
            "Command/DestinationInventoryPositionId",
            "Int64",
            data.get("destination_inventory_position_id"),
        ),
        ("Command/SourceLatitude", "Double", data.get("source_latitude")),
        ("Command/SourceLongitude", "Double", data.get("source_longitude")),
        ("Command/DestinationLatitude", "Double", data.get("destination_latitude")),
        ("Command/DestinationLongitude", "Double", data.get("destination_longitude")),
    ]
    metrics.extend(
        {"name": name, "type": data_type, "value": value}
        for name, data_type, value in optional_metrics
        if value is not None
    )
    if _is_rtg(equipment) and command.command_type == COMMAND_EXECUTE_ORDER_LEG:
        from execution.services.spreader_profile import command_block_max_tier  # circular at import

        max_tier = command_block_max_tier(
            session, order, operation, equipment, sweep_context=sweep_context,
        )
        if max_tier is not None:
            metrics.append({"name": "Command/BlockMaxTier", "type": "Int64", "value": max_tier})
    metrics.extend(_handoff_metrics(handoff_data))
    if qc_geometry_record is not None:
        from execution.services.qc_geometry import qc_geometry_metrics

        metrics.extend(qc_geometry_metrics(qc_geometry_record, qc_fallback))
    _queue_command(command, metrics)
    return command


def _queue_command(command, metrics):
    OutboxEvent.objects.create(
        event_id=command.command_id,
        topic=command.topic,
        schema="scms.equipment.command.v1",
        payload=command.payload,
        payload_bytes=encode_payload(metrics, sequence=0),
        qos=1,
    )


def _issue_assign_handoff(
    session, order, giver_operation, handoff, receiver_equipment, *, anchor_sim_ms=None,
):
    """Give an already active CHE (TT) its next hand-off as giver (Q18, H2)."""
    assignment = giver_operation.assignment
    equipment = assignment.equipment
    expires_at = command_expiry_sim_ms(session, anchor_sim_ms)
    command = EquipmentCommand.objects.create(
        assignment=assignment,
        simulation_session=session,
        command_type=COMMAND_ASSIGN_HANDOFF,
        topic=_command_topic(session, equipment),
        expires_at_sim_ms=expires_at,
    )
    handoff_data = _handoff_data(handoff, Handoff.GIVER, receiver_equipment)
    command.payload = {
        "schema": "scms.equipment.command.v1",
        "command_id": str(command.command_id),
        "site": {"id": str(order.site.source_id), "code": order.site.code},
        "session": {
            "id": str(session.pk),
            "configuration_revision": session.configuration_revision,
            "expires_at_sim_ms": expires_at,
        },
        "data": {
            "command": command.command_type,
            "order_id": order.tos_order_id,
            "leg_id": giver_operation.tos_leg_id,
            "che_id": equipment.tos_che_id,
            "container_visit_id": order.container_visit_id,
            "container_number": order.container_number or None,
            **handoff_data,
        },
    }
    command.save(update_fields=["payload"])
    metrics = _base_metrics(command, assignment, session, order, equipment, expires_at)
    metrics.append({"name": "Command/LegId", "type": "Int64", "value": giver_operation.tos_leg_id})
    if order.container_visit_id is not None:
        metrics.append({
            "name": "Command/ContainerVisitId", "type": "Int64",
            "value": order.container_visit_id,
        })
    if order.container_number:
        metrics.append({
            "name": "Command/ContainerNumber", "type": "String",
            "value": order.container_number,
        })
    metrics.extend(_handoff_metrics(handoff_data))
    _queue_command(command, metrics)
    return command


def queue_cancel_dcmd(command, *, reason, anchor_sim_ms=None):
    """Queue the "normal cancel command" (T-007, TCL-014a) for ``command``'s CHE.

    Format agreed with Godot TCL-014a (HeadlessSimulator.gd:11, :314-330, :383-423):
    ``Command/Type = cancel``, ``Command/CancelCommandId`` = the target, and the
    usual envelope incl. ``AssignmentId`` and ``ExpiresAtMs``. The cancel id is
    derived from the target, so a retried cancel is the same message and Godot
    replays the same ``cancelled`` result instead of cancelling a newer command.
    """
    assignment = command.assignment
    session = command.simulation_session
    order = assignment.operation.order
    equipment = assignment.equipment
    cancel_id = derived_id("cancel", command.command_id)
    existing = EquipmentCommand.objects.filter(pk=cancel_id).first()
    if existing is not None:
        return existing
    expires_at = command_expiry_sim_ms(session, anchor_sim_ms)
    cancel = EquipmentCommand.objects.create(
        command_id=cancel_id,
        assignment=assignment,
        simulation_session=session,
        command_type=COMMAND_CANCEL,
        topic=command.topic,
        expires_at_sim_ms=expires_at,
    )
    cancel.payload = {
        "schema": "scms.equipment.command.v1",
        "command_id": str(cancel.command_id),
        "site": {"id": str(order.site.source_id), "code": order.site.code},
        "session": {
            "id": str(session.pk),
            "configuration_revision": session.configuration_revision,
            "expires_at_sim_ms": expires_at,
        },
        "data": {
            "command": COMMAND_CANCEL,
            "cancel_command_id": str(command.command_id),
            "reason": reason,
            "che_id": equipment.tos_che_id,
            "order_id": order.tos_order_id,
        },
    }
    cancel.save(update_fields=["payload"])
    metrics = _base_metrics(cancel, assignment, session, order, equipment, expires_at)
    metrics.extend([
        {"name": "Command/CancelCommandId", "type": "String", "value": str(command.command_id)},
        {"name": "Command/Reason", "type": "String", "value": reason or "cancelled"},
    ])
    _queue_command(cancel, metrics)
    return cancel


def _create_handoff(session, order, giver_operation, receiver_operation, giver, receiver):
    parts = [
        "handoff", session.pk, order.tos_order_id,
        giver_operation.tos_leg_id, receiver_operation.tos_leg_id,
    ]
    # POL-13 / F1: a transfer re-dispatched after a premature rejection is a
    # new transfer and gets a new HandoffId (the rejected attempt's command
    # rows are kept as FAILED, so the count is the attempt number). Zero for
    # every transfer that was never rejected, so existing ids are unchanged.
    attempts = EquipmentCommand.objects.filter(
        assignment__operation__in=[giver_operation, receiver_operation],
        status=EquipmentCommand.FAILED,
    ).count()
    if attempts:
        parts.append(f"retry{attempts}")
    handoff_id = derived_id(*parts)
    return Handoff.objects.create(
        handoff_id=handoff_id,
        simulation_session=session,
        order=order,
        giver_operation=giver_operation,
        receiver_operation=receiver_operation,
        giver_equipment=giver,
        receiver_equipment=receiver,
        container_visit_id=order.container_visit_id,
        container_number=order.container_number,
        transfer_position_id=(
            giver_operation.destination_position_id or receiver_operation.source_position_id
        ),
    )


def _transfer_sim_ms(session, giver_operation):
    incoming = giver_operation.incoming_handoffs.first()
    if incoming is None or incoming.transferred_event_ms is None:
        return None
    if session.start_epoch_ms is None:
        return None
    return incoming.transferred_event_ms - session.start_epoch_ms


def _assign(operation, equipment):
    """The operation's assignment for ``equipment``.

    An operation rolled back after a premature rejection keeps its (failed or
    cancelled) assignment row, because the assignment is one-to-one with the
    operation; the retry reuses it, with the earlier attempt's commands kept
    on it as history, and clears the "will retry" marker on the operation.
    """
    assignment = DispatchAssignment.objects.filter(operation=operation).first()
    if assignment is None:
        return DispatchAssignment.objects.create(operation=operation, equipment=equipment)
    assignment.equipment = equipment
    assignment.status = DispatchAssignment.ASSIGNED
    assignment.accepted_at = None
    assignment.started_at = None
    assignment.completed_at = None
    assignment.failure_reason = ""
    assignment.failure_detail = ""
    assignment.save()
    operation.failure_reason = ""
    operation.failure_detail = ""
    operation.save(update_fields=["failure_reason", "failure_detail"])
    return assignment


def _mark_dispatched(order, operation, equipment):
    operation.status = ExecutionOperation.DISPATCHED
    operation.save(update_fields=["status"])
    equipment.is_dispatched = True
    equipment.is_available = False
    equipment.save(update_fields=["is_dispatched", "is_available"])
    event = queue_execution_event(
        order, "leg_dispatched", operation=operation, equipment=equipment,
    )
    finalize_outbox_event(event)


def _lock_active_session(site_id):
    """Lock and return the Site's connected, running session, or ``None``.

    Lock hierarchy (OES deadlock fix): the ``SimulationSession`` row is always
    locked *before* any order, operation, command or CHE row, the same way the
    Sparkplug ingest (``process_sparkplug_message``) takes it first. Locking the
    order first and the session second deadlocked against a concurrent DDATA
    result for the same order (ABBA on ``execution_simulationsession``).
    """
    return SimulationSession.objects.select_for_update().defer("bootstrap_payload").filter(
        site_id=site_id,
        desired_state=SimulationSession.RUNNING_DESIRED,
        actual_state=SimulationSession.RUNNING,
        node_connected=True,
    ).first()


def _lock_command_session(command_id):
    """Lock the ``SimulationSession`` row of a command, before the command itself.

    The session id is read without a lock; a command never changes session. A
    command without a session has nothing to lock. An unknown command raises
    ``EquipmentCommand.DoesNotExist``, as the locking read after it would.
    """
    session_id = EquipmentCommand.objects.values_list(
        "simulation_session_id", flat=True,
    ).get(pk=command_id)
    if session_id is not None:
        return SimulationSession.objects.select_for_update().defer("bootstrap_payload").get(pk=session_id)
    return None


def closed_visits_of(order, *, lock=False):
    """D-127: the projections of the order's vessel visits that are no longer
    In Operation. An order released before D-127 has no ``carrier_visit_ids``
    and is never refused; a visit OES has no status for is not closed.

    When ``lock=True`` (inside ``dispatch_next_operation``), every projection
    row for ``carrier_visit_ids`` is locked in ``source_visit_id`` order before
    checking ``CLOSED_STATUSES`` in Python. Filtering by closed status in SQL
    would let PostgreSQL READ COMMITTED skip a row still committed as
    ``InOperation`` while a concurrent ``ingest_visit_status_changed`` is
    committing ``Complete`` or ``Departed`` (QA #161 m-1).
    """
    return [
        projection
        for projection in tied_visits_of(order, lock=lock)
        if projection.status in CarrierVisitProjection.CLOSED_STATUSES
    ]


def tied_visits_of(order, *, lock=False):
    """The projections OES has for the vessel visits ``order`` is tied to
    (``carrier_visit_ids``), by source_visit_id. A visit OES has no status for
    has no row here and is never refused.

    When ``lock=True`` every such projection row is locked in
    ``source_visit_id`` order (see ``closed_visits_of``).
    """
    visit_ids = (order.source_payload or {}).get("carrier_visit_ids") or []
    try:
        visit_ids = [int(visit_id) for visit_id in visit_ids]
    except (TypeError, ValueError):
        return []
    if not visit_ids:
        return []
    queryset = CarrierVisitProjection.objects.filter(
        site_id=order.site_id, source_visit_id__in=visit_ids,
    ).order_by("source_visit_id")
    if lock:
        queryset = queryset.select_for_update()
    return list(queryset)


def _refuse_closed_visit(order):
    """D-127: refuse a released order (nothing dispatched yet) of a closed visit.

    An order already in progress keeps going, so a box that is already lifted
    is never stranded (conservative; open question for Yael).

    Lock order: SimulationSession -> ExecutionOrder -> CarrierVisitProjection
    (by source_visit_id). ``ingest_visit_status_changed`` locks only
    CarrierVisitProjection, so this serializes without ABBA deadlock.
    """
    if order.status != ExecutionOrder.RELEASED:
        return
    tied = tied_visits_of(order, lock=True)
    closed = [
        visit for visit in tied if visit.status in CarrierVisitProjection.CLOSED_STATUSES
    ]
    if closed:
        visits = ", ".join(f"{visit.source_visit_id} is {visit.status}" for visit in closed)
        raise ValidationError(
            f"TOS order {order.tos_order_id} is not dispatched: vessel visit {visits}. Work "
            "instructions are only dispatched while the visit is In Operation.",
            code=DISPATCH_VISIT_NOT_IN_OPERATION,
        )
    # D-131 (D-127 Q2 C): MiniTOS may release a work instruction before its
    # visit is In Operation (pre-planning); OES holds the dispatch until then.
    early = [
        visit for visit in tied
        if visit.status != CarrierVisitProjection.IN_OPERATION
    ]
    if early:
        visits = ", ".join(f"{visit.source_visit_id} is {visit.status}" for visit in early)
        raise ValidationError(
            f"TOS order {order.tos_order_id} is not dispatched: vessel visit {visits}. The "
            "visit is not yet In Operation; work instructions are only dispatched while "
            "the visit is In Operation.",
            code=DISPATCH_VISIT_NOT_IN_OPERATION,
        )


@transaction.atomic
def dispatch_next_operation(order_id, *, equipment_id=None, _sweep_context=None):
    """Dispatch the next step of an order and return the first new assignment.

    T-006/B1: a leg that ends in a hand-off is dispatched together with the
    receiving leg; both DCMDs carry the same HandoffId and each other's CHE.
    Q18: the TT→RTG hand-off is dispatched only after QC→TT has transferred.
    """
    # Lock order: session, then order (see ``_lock_active_session``). The Site is
    # read without a lock; an order never changes Site.
    site_id = ExecutionOrder.objects.only("site_id").get(pk=order_id).site_id
    session = _lock_active_session(site_id)
    order = ExecutionOrder.objects.select_for_update().get(pk=order_id)
    if order.status not in {ExecutionOrder.RELEASED, ExecutionOrder.IN_PROGRESS}:
        raise ValidationError(
            "Only released or active orders can be dispatched.", code=DISPATCH_ORDER_NOT_RELEASED,
        )
    _refuse_closed_visit(order)
    first, receiver_operation, chained = _plan_dispatch(order)
    if session is None:
        raise ValidationError(
            "The Site has no connected, running Sparkplug simulation.", code=DISPATCH_NO_SIMULATION,
        )

    if chained:
        giver = first.assignment.equipment
        if _pending_handoff_for(giver, session):
            raise ValidationError(
                "Q18: the CHE already has an active hand-off.", code=DISPATCH_WAITING_FOR_HANDOFF,
            )
        if equipment_id is not None:
            _refuse_wrong_block_rtg(equipment_id, order, receiver_operation, session)
        receiver = (
            _explicit_equipment(equipment_id, order, receiver_operation, session)
            if equipment_id is not None
            else _choose(
                receiver_operation, session, order, exclude={giver.pk}, sweep_context=_sweep_context,
            )
        )
        if receiver is None:
            raise ValidationError(EQUIPMENT_INVALID_MESSAGE, code=DISPATCH_EQUIPMENT_INVALID)
        handoff = _create_handoff(session, order, first, receiver_operation, giver, receiver)
        anchor = _transfer_sim_ms(session, first)
        _issue_assign_handoff(session, order, first, handoff, receiver, anchor_sim_ms=anchor)
        assignment = _assign(receiver_operation, receiver)
        _issue_leg_command(
            session, order, receiver_operation, receiver, assignment,
            handoffs=[(handoff, Handoff.RECEIVER, giver)], anchor_sim_ms=anchor,
            sweep_context=_sweep_context,
        )
        _mark_dispatched(order, receiver_operation, receiver)
        if _sweep_context is not None:
            _sweep_context.last_assigned_equipment_ids = [receiver.pk]
        return assignment

    if equipment_id is None:
        equipment = _choose(first, session, order, sweep_context=_sweep_context)
    else:
        _refuse_wrong_block_rtg(equipment_id, order, first, session)
        equipment = _explicit_equipment(equipment_id, order, first, session)
    if equipment is None:
        raise ValidationError(EQUIPMENT_INVALID_MESSAGE, code=DISPATCH_EQUIPMENT_INVALID)
    if equipment.simulation_session_id != session.pk:
        raise ValidationError(
            "The selected CHE does not belong to the active simulation session.",
            code=DISPATCH_EQUIPMENT_INVALID,
        )

    receiver = None
    handoff = None
    if receiver_operation is not None:
        receiver = _choose(receiver_operation, session, order, exclude={equipment.pk}, sweep_context=_sweep_context)
        handoff = _create_handoff(session, order, first, receiver_operation, equipment, receiver)

    assignment = _assign(first, equipment)
    _issue_leg_command(
        session, order, first, equipment, assignment,
        handoffs=[(handoff, Handoff.GIVER, receiver)] if handoff else (),
        sweep_context=_sweep_context,
    )
    if order.status == ExecutionOrder.RELEASED:
        order.status = ExecutionOrder.IN_PROGRESS
        order.started_at = timezone.now()
        order.save(update_fields=["status", "started_at", "updated_at"])
    _mark_dispatched(order, first, equipment)
    if handoff is not None:
        receiver_assignment = _assign(receiver_operation, receiver)
        _issue_leg_command(
            session, order, receiver_operation, receiver, receiver_assignment,
            handoffs=[(handoff, Handoff.RECEIVER, equipment)],
            sweep_context=_sweep_context,
        )
        _mark_dispatched(order, receiver_operation, receiver)
    if _sweep_context is not None:
        _sweep_context.last_assigned_equipment_ids = (
            [equipment.pk, receiver.pk] if receiver is not None else [equipment.pk]
        )
    return assignment


@transaction.atomic
def apply_command_event(
    command_id, event, *, position_id=None, reason="", detail="", event_ms=None, source=None,
    notify_che=False, skip_flags=None, qc_geometry_fallback=None,
):
    """Apply one command result or operator event.

    ``notify_che`` is set by the OES API: an operator ``cancelled`` must also
    tell the CHE (B10/TCL-028), so a cancel DCMD is queued. Results that come
    from the CHE itself never echo a DCMD back.

    ``skip_flags`` (D-056 BE-1) is ``{"synthetic": True, "skip_id": ...}`` for
    a result of a simulator skip; it is added to ``container_dropped`` and
    ``leg_completed`` only (§3.3).

    Lock hierarchy (see ``_lock_active_session``): the command's
    ``SimulationSession`` row is locked first, then the command with its joined
    assignment, operation, order and CHE rows. The Sparkplug ingest already holds
    the session (re-locking it in the same transaction is a no-op); the operator
    API path has no session lock of its own, and without this it deadlocked with
    ``dispatch_next_operation`` (operation before order against order before
    operation on the same order).
    """
    locked_session = _lock_command_session(command_id)
    command = EquipmentCommand.objects.select_for_update().select_related(
        "assignment__operation__order", "assignment__equipment",
    ).get(pk=command_id)
    if locked_session is not None:
        command.simulation_session = locked_session
    assignment = command.assignment
    operation = assignment.operation
    order = operation.order
    equipment = assignment.equipment
    now = timezone.now()
    occurred_at = event_time(event_ms)

    terminal_statuses = {
        "completed": EquipmentCommand.COMPLETE,
        "failed": EquipmentCommand.FAILED,
        "cancelled": EquipmentCommand.CANCELLED,
    }
    if event in terminal_statuses and command.status == terminal_statuses[event]:
        return command
    if command.status in {
        EquipmentCommand.COMPLETE,
        EquipmentCommand.FAILED,
        EquipmentCommand.CANCELLED,
    }:
        raise ValidationError("A terminal command cannot transition to another result.")

    if event == "acknowledged":
        if command.status == EquipmentCommand.ACKNOWLEDGED:
            return command
        command.status = EquipmentCommand.ACKNOWLEDGED
        command.acknowledged_at = now
        command.save(update_fields=["status", "acknowledged_at"])
        assignment.status = DispatchAssignment.ACCEPTED
        assignment.accepted_at = now
        assignment.save(update_fields=["status", "accepted_at"])
        return command
    if event == "started":
        command.status = EquipmentCommand.ACKNOWLEDGED
        command.acknowledged_at = command.acknowledged_at or now
        command.save(update_fields=["status", "acknowledged_at"])
        assignment.status = DispatchAssignment.EXECUTING
        assignment.started_at = assignment.started_at or now
        assignment.save(update_fields=["status", "started_at"])
        operation.status = ExecutionOperation.WORKING
        operation.actual_start = operation.actual_start or now
        operation.save(update_fields=["status", "actual_start"])
        equipment.working = True
        equipment.save(update_fields=["working"])
        # S6: leg_started carries a deep copy of the QC discharge geometry.
        from execution.services.qc_geometry import leg_started_qc_geometry

        started_geometry = leg_started_qc_geometry(command, qc_geometry_fallback)
        outgoing = queue_execution_event(
            order, "leg_started", operation=operation, equipment=equipment,
            extra={"qc_geometry": started_geometry} if started_geometry is not None else None,
            occurred_at=occurred_at,
        )
        finalize_outbox_event(outgoing)
        return command
    if event in {"container_picked_up", "container_dropped"}:
        resolved_position_id = position_id
        if event == "container_dropped" and resolved_position_id is None:
            resolved_position_id = operation.destination_inventory_position_id
        if event == "container_dropped" and resolved_position_id is None:
            raise ValidationError("container_dropped requires an inventory position.")
        if event == "container_dropped" and operation.outgoing_handoffs.exists():
            # Q8-R5: a giver hands over with handoff_completed, never by dropping.
            raise ValidationError("container_dropped is not valid for a hand-off giver.")
        extra = {"position_id": resolved_position_id} if resolved_position_id else {}
        if event == "container_dropped" and skip_flags:
            extra.update(skip_flags)
        if event == "container_picked_up":
            if source is None and command.command_type == COMMAND_QC_DISCHARGE:
                source = "VESSEL"  # D-012/T-007: the container appears on the QC.
            if source:
                extra["source"] = str(source).upper()
            if order.container_visit_id is not None:
                extra["container_visit_id"] = order.container_visit_id
            if order.container_number:
                extra["container_number"] = order.container_number
        outgoing = queue_execution_event(
            order, event, operation=operation, equipment=equipment, extra=extra or None,
            occurred_at=occurred_at,
        )
        finalize_outbox_event(outgoing)
        return command
    if event not in {"completed", "failed", "cancelled"}:
        raise ValidationError(f"Unsupported command event: {event}.")

    failed = event == "failed"
    cancelled = event == "cancelled"
    if cancelled and notify_che and order.handoffs.filter(status=Handoff.TRANSFERRED).exists():
        # D-049: only the operator API sets notify_che. A ``cancelled`` result
        # from the CHE itself answers a cancel DCMD OES already sent, so it is
        # not refused here.
        raise ValidationError(
            "The container is already on a truck; a cancel is refused and the "
            "order completes as planned (D-049).",
            code=CANCEL_REFUSED_IN_TRANSIT,
        )
    # §3.2c: the code is kept as sent (not stripped); only a missing, null or
    # blank code on a failure becomes the default.
    reason = "" if reason is None else str(reason)
    if failed and not reason.strip():
        reason = DEFAULT_FAILURE_REASON
    if failed and is_premature_dispatch_reason(reason):
        # POL-13 / F1: "equipment not ready" means try again later. The busy
        # CHE keeps its flags (it is working its real job), no sweep starts
        # (the next terminal result of that job retries), the order is not
        # failed and the TOS gets no ``leg_failed``.
        from execution.services.handoffs import roll_back_premature_dispatch

        if roll_back_premature_dispatch(command, reason=reason, event_ms=event_ms):
            return command
        logger.warning(
            "%s (%s) for command %s on %s: not retryable (leg already started).",
            DISPATCH_REJECTED_NOT_READY_LABEL, reason.strip(), command.pk, equipment.name,
        )
    if failed and reason.strip() == "SIMULATOR_FAILURE":
        # TCL-011 §8 d / S2: stall path, before leg_failed and the B-2 abort.
        # The Sparkplug router also calls this; the REST/operator path needs it too.
        from execution.services.handoffs import apply_simulator_failure

        apply_simulator_failure(command, event_ms=event_ms)
        return command
    if cancelled and notify_che and command.simulation_session_id:
        queue_cancel_dcmd(command, reason=reason)
    command.status = (
        EquipmentCommand.FAILED if failed else
        EquipmentCommand.CANCELLED if cancelled else
        EquipmentCommand.COMPLETE
    )
    command.completed_at = now
    command.save(update_fields=["status", "completed_at"])
    # An assignment can hold a leg DCMD plus an ``assign_handoff`` DCMD (H2);
    # the leg ends for all of them together. When one of them fails or is
    # cancelled while the leg DCMD is still live in Godot (e.g. Godot rejects
    # ``assign_handoff``), the leg DCMD gets a cancel DCMD (TL review B-2).
    from execution.services.handoffs import abort_handoffs_for_operation, cancel_command

    for other in assignment.commands.exclude(status__in=TERMINAL_COMMAND_STATES).exclude(
        pk=command.pk,
    ).order_by("created_at", "command_id"):
        if (failed or cancelled) and other.command_type not in {
            COMMAND_ASSIGN_HANDOFF, COMMAND_CANCEL,
        }:
            cancel_command(other, reason=reason or event)
        else:
            other.status = command.status
            other.completed_at = now
            other.save(update_fields=["status", "completed_at"])
    assignment.status = (
        DispatchAssignment.FAILED if failed else
        DispatchAssignment.CANCELLED if cancelled else
        DispatchAssignment.COMPLETE
    )
    assignment.completed_at = now
    # §3.2c: ``reason`` is the raw failure code, kept as sent; an unknown code
    # is a generic failure. ``detail`` is human text, stored, never parsed.
    # TL review N-1: detail is only kept for a failed or cancelled leg.
    # QA M2: None and whitespace-only become "" (and are left out of the event).
    detail = str(detail or "").strip() if (failed or cancelled) else ""
    assignment.failure_reason = reason
    assignment.failure_detail = detail
    assignment.save(update_fields=["status", "completed_at", "failure_reason", "failure_detail"])
    operation.status = (
        ExecutionOperation.FAILED if failed else
        ExecutionOperation.CANCELLED if cancelled else
        ExecutionOperation.COMPLETE
    )
    operation.actual_end = now
    operation.failure_reason = reason
    operation.failure_detail = detail
    operation.save(update_fields=["status", "actual_end", "failure_reason", "failure_detail"])
    equipment.working = False
    equipment.is_dispatched = False
    equipment.is_available = equipment.powered_on and not equipment.is_in_maintenance
    # D-014/T-007: idle-since on Event/TimeMs. Results without it (REST or
    # manual path) fall back to the session's sim clock (A-6, TL review S-3).
    equipment.idle_since_event_ms = session_event_ms(command.simulation_session, event_ms)
    equipment.save(update_fields=[
        "working", "is_dispatched", "is_available", "idle_since_event_ms",
    ])
    # POL-13: the CHE is free only now, on its terminal result; auto mode
    # retries a deferred H2 / starts the next order after commit.
    from execution.services.auto_dispatch import schedule_auto_dispatch

    schedule_auto_dispatch(order.site_id)

    if failed or cancelled:
        # TL review B-2: the other side of a pending hand-off can never
        # complete it; cancel the hand-off and the counterpart leg.
        abort_handoffs_for_operation(
            operation,
            reason="LEG_FAILED" if failed else "LEG_CANCELLED",
            event_ms=event_ms,
        )

    tos_event = "leg_failed" if failed else "order_cancelled" if cancelled else "leg_completed"
    extra = {}
    if reason:
        extra["reason"] = reason
    if detail and (failed or cancelled):
        extra["detail"] = detail
    if skip_flags and tos_event == "leg_completed":
        extra.update(skip_flags)
    outgoing = queue_execution_event(
        order, tos_event, operation=operation, equipment=equipment,
        extra=extra or None,
        occurred_at=occurred_at,
    )
    finalize_outbox_event(outgoing)
    if failed:
        order.status = ExecutionOrder.FAILED
        order.failure_reason = reason
        order.failure_detail = detail
        order.completed_at = now
        order.save(update_fields=[
            "status", "failure_reason", "failure_detail", "completed_at", "updated_at",
        ])
    elif cancelled:
        # TL review N-2: keep the cancel's reason/detail on the order too, as on
        # the operation, the assignment and the ``order_cancelled`` event.
        order.status = ExecutionOrder.CANCELLED
        order.failure_reason = reason
        order.failure_detail = detail
        order.completed_at = now
        order.save(update_fields=[
            "status", "failure_reason", "failure_detail", "completed_at", "updated_at",
        ])
    elif not order.operations.exclude(status=ExecutionOperation.COMPLETE).exists():
        order.status = ExecutionOrder.COMPLETE
        order.completed_at = now
        order.save(update_fields=["status", "completed_at", "updated_at"])
    return command


def complete_command(command_id, *, reason=""):
    return apply_command_event(command_id, "completed", reason=reason)
