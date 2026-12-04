"""Hand-off record, no-show and stall handling (T-006, T-007, TCL-011 §6.3 / §8 d).

OES is the single writer of the hand-off record. Godot owns the timing: it
reports ``handoff_completed`` (both sides, Q21) and ``handoff_timed_out``
from either side of a hand-off once a no-show clock expires. Every function
here is idempotent; a result that cannot be applied raises
``ResultRejected`` so the caller stores a rejected receipt instead of
rolling back the DDATA.
"""

import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import F, Q
from django.utils import timezone

from execution.models import (
    DispatchAssignment,
    EquipmentCommand,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    SimulationSession,
)
from execution.services.dispatch import (
    COMMAND_ASSIGN_HANDOFF,
    COMMAND_CANCEL,
    DISPATCH_REJECTED_NOT_READY_LABEL,
    QC_EQUIPMENT_TYPE_CODES,
    TERMINAL_COMMAND_STATES,
    derived_id,
    event_time,
    is_handoff_boundary,
    queue_cancel_dcmd,
    session_event_ms,
)
from execution.services.events import finalize_outbox_event, queue_execution_event

logger = logging.getLogger(__name__)

# D-017 (Yael, 2026-10-27; closes A-1): a no-show completes the order *by
# exception* with reason SIMULATOR_FAILURE; both legs stay cancelled per T-007.
NO_SHOW_ORDER_STATUS = ExecutionOrder.COMPLETE
NO_SHOW_REASON = Handoff.ExceptionReason.SIMULATOR_FAILURE
# Godot's built-in no-show default (all three CHE types), the last fallback.
DEFAULT_NO_SHOW_TIMEOUT_S = 300
# Godot's built-in stall default (TCL-011 §8 d / Sim/Timing/LegStallTimeoutS).
DEFAULT_LEG_STALL_TIMEOUT_S = 600

# Detail / env names follow the absent CHE type (TCL-011 §6.1 / §6.3).
# QC types come from dispatch.QC_EQUIPMENT_TYPE_CODES (STS and QC).
_ABSENT_TYPE_LABEL = {"TT": "TT", "RTG": "RTG"}
_NO_SHOW_SESSION_FIELD = {
    "TT": "tt_no_show_timeout_s",
    "QC": "qc_no_show_timeout_s",
    "RTG": "rtg_no_show_timeout_s",
}
_NO_SHOW_ENV_KEY = {
    "TT": "SIMULATOR_TT_NO_SHOW_TIMEOUT_S",
    "QC": "SIMULATOR_QC_NO_SHOW_TIMEOUT_S",
    "RTG": "SIMULATOR_RTG_NO_SHOW_TIMEOUT_S",
}


def _absent_type_label(equipment_or_code):
    if equipment_or_code is None:
        logger.warning("Unknown equipment type code %r for no-show detail; falling back to TT.", None)
        return "TT"
    code = equipment_or_code
    if not isinstance(code, str):
        code = getattr(equipment_or_code, "equipment_type_code", "") or ""
    code = str(code).strip().upper()
    if code in QC_EQUIPMENT_TYPE_CODES:
        return "QC"
    if code in _ABSENT_TYPE_LABEL:
        return _ABSENT_TYPE_LABEL[code]
    logger.warning("Unknown equipment type code %r for no-show detail; falling back to TT.", code)
    return "TT"


def no_show_timeout_s(session=None, absent_type="TT"):
    """The no-show timeout Godot used for the absent CHE type (T-006).

    NBIRTH ``Sim/Timing/{Tt,Qc,Rtg}NoShowTimeoutS`` of this session, else the
    matching ``SIMULATOR_*_NO_SHOW_TIMEOUT_S`` OES forwards to the simulator,
    else 300 s.
    """
    label = _absent_type_label(absent_type)
    field = _NO_SHOW_SESSION_FIELD[label]
    if session is not None and getattr(session, field, None):
        return int(getattr(session, field))
    configured = getattr(settings, "SIMULATOR_SIM_SETTINGS", {}).get(
        _NO_SHOW_ENV_KEY[label], "",
    )
    try:
        seconds = int(str(configured).strip())
    except ValueError:
        return DEFAULT_NO_SHOW_TIMEOUT_S
    return seconds if seconds > 0 else DEFAULT_NO_SHOW_TIMEOUT_S


def no_show_detail(session=None, absent_type="TT"):
    """D-017 / TCL-011 §6.3: ``no <ABSENT_TYPE> within N s``."""
    label = _absent_type_label(absent_type)
    return f"no {label} within {no_show_timeout_s(session, absent_type=label)} s"


def leg_stall_timeout_s(session=None):
    """The stall clock Godot used for this session (TCL-011 §8 d).

    NBIRTH ``Sim/Timing/LegStallTimeoutS``, else the ``SIMULATOR_LEG_STALL_TIMEOUT_S``
    OES forwards to the simulator, else 600 s.
    """
    if session is not None and getattr(session, "leg_stall_timeout_s", None):
        return int(session.leg_stall_timeout_s)
    configured = getattr(settings, "SIMULATOR_SIM_SETTINGS", {}).get(
        "SIMULATOR_LEG_STALL_TIMEOUT_S", "",
    )
    try:
        seconds = int(str(configured).strip())
    except ValueError:
        return DEFAULT_LEG_STALL_TIMEOUT_S
    return seconds if seconds > 0 else DEFAULT_LEG_STALL_TIMEOUT_S


def stall_detail(session=None, equipment=None):
    """TCL-011 §8 d: ``no progress on <CHE> within N s`` (CHE name, else type)."""
    name = ""
    if equipment is not None:
        name = (getattr(equipment, "name", None) or "").strip()
        if not name:
            name = _absent_type_label(equipment)
    if not name:
        name = "CHE"
    return f"no progress on {name} within {leg_stall_timeout_s(session)} s"


class ResultRejected(ValidationError):
    """A command result that is stored with status ``rejected`` and a reason code."""

    def __init__(self, code, message="", conflict=None):
        super().__init__(message or code)
        self.reason_code = code
        # (handoff pk, text): recorded by the caller *after* the result's
        # savepoint is rolled back, so the flag survives the rejection.
        self.conflict = conflict


def _metric_int(metrics, name):
    value = metrics.get(name)
    if value in {None, ""}:
        return None
    return int(value)


def _load_handoff(command, metrics):
    data = (command.payload or {}).get("data", {})
    handoff_id = metrics.get("Command/Result/HandoffId") or data.get("handoff_id")
    if not handoff_id:
        raise ResultRejected("handoff_unknown", "The result carries no HandoffId.")
    handoff = Handoff.objects.select_for_update().filter(pk=str(handoff_id)).first()
    if handoff is None:
        raise ResultRejected("handoff_unknown", f"Unknown HandoffId {handoff_id}.")
    return handoff


def _role_for(handoff, command, metrics):
    equipment_id = command.assignment.equipment_id
    expected = {
        Handoff.GIVER: handoff.giver_equipment_id,
        Handoff.RECEIVER: handoff.receiver_equipment_id,
    }
    role = str(metrics.get("Command/Result/HandoffRole") or "").lower()
    if not role:
        role = Handoff.GIVER if equipment_id == handoff.giver_equipment_id else Handoff.RECEIVER
    if role not in expected or expected[role] != equipment_id:
        raise ResultRejected("handoff_role_mismatch", "The CHE does not hold that hand-off role.")
    return role


def _flag_conflict(handoff, text):
    """Log a conflicting report; return the marker for ``record_conflict``."""
    logger.warning("Hand-off %s conflict: %s", handoff.handoff_id, text)
    return (handoff.pk, text)


def record_conflict(conflict):
    """Persist a conflict flag outside the rejected result's savepoint."""
    handoff_pk, text = conflict
    Handoff.objects.filter(pk=handoff_pk).update(
        conflict_count=F("conflict_count") + 1,
        last_conflict=text[:200],
        updated_at=timezone.now(),
    )


def _check_container(handoff, metrics):
    visit_id = _metric_int(metrics, "Command/Result/ContainerVisitId")
    number = str(metrics.get("Command/Result/ContainerNumber") or "")
    if visit_id is not None and handoff.container_visit_id is not None:
        if visit_id != handoff.container_visit_id:
            raise ResultRejected("container_visit_mismatch", conflict=_flag_conflict(
                handoff, f"ContainerVisitId {visit_id} != {handoff.container_visit_id}",
            ))
    if number and handoff.container_number and number != handoff.container_number:
        raise ResultRejected("container_number_mismatch", conflict=_flag_conflict(
            handoff, f"ContainerNumber {number} != {handoff.container_number}",
        ))


def apply_handoff_completed(command, metrics, *, result_id, event_ms, skip=None):
    """Apply one side's ``handoff_completed``. Returns ``True`` when it transferred custody.

    D-056 BE-1: ``skip`` is the resolved ``SkipResult`` of a synthetic report.
    The transfer then marks the hand-off ``synthetic`` with
    ``exception_reason=SIMULATOR_FAILURE`` and the E8 detail (exception on
    transferred, §2.4), and ``container_transferred`` carries ``synthetic`` and
    ``skip_id``. Its ``event_id`` stays ``derived_id("container_transferred",
    handoff_id)``: one transfer per hand-off, synthetic or not, so a replay of
    either path keeps the same identity (QA #92 S-2).
    """
    handoff = _load_handoff(command, metrics)
    role = _role_for(handoff, command, metrics)
    if handoff.status != Handoff.PENDING and handoff.status != Handoff.TRANSFERRED:
        logger.warning(
            "Late handoff_completed for %s hand-off %s (role %s) rejected.",
            handoff.status, handoff.handoff_id, role,
        )
        raise ResultRejected("handoff_not_pending")
    _check_container(handoff, metrics)
    field = "giver_result_id" if role == Handoff.GIVER else "receiver_result_id"
    previous = getattr(handoff, field)
    if previous is not None and str(previous) != str(result_id):
        raise ResultRejected("handoff_conflict", conflict=_flag_conflict(
            handoff, f"second {role} report {result_id} (first {previous})",
        ))
    setattr(handoff, field, result_id)
    if handoff.status == Handoff.TRANSFERRED:
        if event_ms is not None and handoff.transferred_event_ms not in {None, int(event_ms)}:
            record_conflict(_flag_conflict(
                handoff, f"{role} Event/TimeMs {event_ms} != {handoff.transferred_event_ms}",
            ))
        handoff.save(update_fields=[field, "updated_at"])
        return False

    handoff.status = Handoff.TRANSFERRED
    handoff.transferred_event_ms = int(event_ms) if event_ms is not None else None
    update_fields = [field, "status", "transferred_event_ms", "updated_at"]
    if skip is not None:
        handoff.synthetic = True
        handoff.exception_reason = skip.reason
        handoff.exception_detail = skip.detail[:200]
        update_fields += ["synthetic", "exception_reason", "exception_detail"]
    handoff.save(update_fields=update_fields)
    order = handoff.order
    flags = skip.flags() if skip is not None else {}
    outgoing = queue_execution_event(
        order,
        "container_transferred",
        operation=handoff.receiver_operation,
        equipment=handoff.receiver_equipment,
        extra={
            "handoff_id": str(handoff.handoff_id),
            "from_che_id": handoff.giver_equipment.tos_che_id,
            "to_che_id": handoff.receiver_equipment.tos_che_id,
            "from_che_name": handoff.giver_equipment.name,
            "to_che_name": handoff.receiver_equipment.name,
            "giver_leg_id": handoff.giver_operation.tos_leg_id,
            "receiver_leg_id": handoff.receiver_operation.tos_leg_id,
            "container_visit_id": handoff.container_visit_id,
            "container_number": handoff.container_number or None,
            "transfer_position_id": handoff.transfer_position_id,
            **flags,
        },
        occurred_at=event_time(event_ms),
        event_id=derived_id("container_transferred", handoff.handoff_id),
    )
    finalize_outbox_event(outgoing)
    if is_handoff_boundary(handoff.receiver_operation):
        # POL-13 / Q18: H1 transferred, so the order is ready for its chained
        # H2. No CHE is freed here: the sweep only finds CHEs whose last leg
        # already ended with a terminal result.
        from execution.services.auto_dispatch import schedule_auto_dispatch

        schedule_auto_dispatch(order.site_id)
    return True


def _reset_for_retry(operation, *, assignment_status, reason, detail, free_equipment, event_ms):
    """Put ``operation`` back to ``planned`` so a later sweep dispatches it again.

    Its live commands end (a cancel DCMD is queued when ``free_equipment`` is
    set, which is for the counterpart that really holds the new command), the
    assignment row is kept for the retry (``_assign``), and the operation keeps
    the rejection reason as its "will retry" marker until it is dispatched again.
    """
    now = timezone.now()
    assignment = DispatchAssignment.objects.filter(operation=operation).first()
    if assignment is not None:
        for live in assignment.commands.exclude(command_type=COMMAND_CANCEL).exclude(
            status__in=TERMINAL_COMMAND_STATES,
        ).order_by("created_at", "command_id"):
            if free_equipment and live.command_type != COMMAND_ASSIGN_HANDOFF:
                cancel_command(live, reason=reason)
            else:
                live.status = EquipmentCommand.CANCELLED
                live.completed_at = now
                live.save(update_fields=["status", "completed_at"])
        assignment.status = assignment_status
        assignment.completed_at = now
        assignment.failure_reason = reason
        assignment.failure_detail = detail
        assignment.save(update_fields=[
            "status", "completed_at", "failure_reason", "failure_detail",
        ])
        if free_equipment:
            equipment = assignment.equipment
            equipment.working = False
            equipment.is_dispatched = False
            equipment.is_available = equipment.powered_on and not equipment.is_in_maintenance
            live_command = assignment.commands.exclude(simulation_session=None).first()
            equipment.idle_since_event_ms = session_event_ms(
                live_command.simulation_session if live_command is not None else None, event_ms,
            )
            equipment.save(update_fields=[
                "working", "is_dispatched", "is_available", "idle_since_event_ms",
            ])
    operation.status = ExecutionOperation.PLANNED
    operation.actual_start = None
    operation.actual_end = None
    operation.failure_reason = reason
    operation.failure_detail = detail
    operation.save(update_fields=[
        "status", "actual_start", "actual_end", "failure_reason", "failure_detail",
    ])


def roll_back_premature_dispatch(command, *, reason, event_ms=None):
    """POL-13 / F1: undo a dispatch the simulator refused as "equipment not ready".

    Godot answers ``che_busy`` / ``handoff_already_active`` when OES sent a DCMD
    to a CHE that still holds a command or a hand-off. That is a dispatch fault,
    not a failed leg, so:

    * the rejected command ends ``failed`` (kept as history) and its operation
      goes back to ``planned`` (the order goes back to ``released`` if nothing
      of it ever ran); the order is NOT failed and the TOS gets no ``leg_failed``;
    * the CHE that rejected keeps its flags: it is busy with its real job, and
      its own terminal result (or telemetry) frees it;
    * no sweep is started here; the next terminal result retries;
    * the pending hand-off (never transferred) is deleted, and a counterpart leg
      that was dispatched in the same step is cancelled with a cancel DCMD and
      reset too, so no half-dispatched pair and no pending hand-off is left. A
      counterpart that already carries a transferred container (the TT giver of
      an H2) is left running.

    A rejected ``assign_handoff`` leaves its giver leg alone and resets the
    receiver leg only. Returns ``False`` (nothing done) when the operation is not
    freshly ``dispatched``, so the normal failure path applies.
    """
    assignment = command.assignment
    operation = assignment.operation
    if operation.status != ExecutionOperation.DISPATCHED:
        return False
    order = ExecutionOrder.objects.select_for_update().get(pk=operation.order_id)
    now = timezone.now()
    label = DISPATCH_REJECTED_NOT_READY_LABEL
    command.status = EquipmentCommand.FAILED
    command.completed_at = now
    command.save(update_fields=["status", "completed_at"])
    pending = list(
        Handoff.objects.select_for_update().filter(
            Q(giver_operation=operation) | Q(receiver_operation=operation),
            status=Handoff.PENDING,
        ).select_related("giver_operation", "receiver_operation").order_by(
            "created_at", "handoff_id",
        )
    )
    if command.command_type != COMMAND_ASSIGN_HANDOFF:
        # The rejected leg command ends its other add-ons (if any) without a DCMD.
        _reset_for_retry(
            operation, assignment_status=DispatchAssignment.FAILED, reason=reason.strip(),
            detail=label, free_equipment=False, event_ms=event_ms,
        )
    for handoff in pending:
        counterpart = (
            handoff.receiver_operation
            if handoff.giver_operation_id == operation.pk
            else handoff.giver_operation
        )
        fresh = counterpart.status in {
            ExecutionOperation.DISPATCHED, ExecutionOperation.WORKING,
        } and not counterpart.incoming_handoffs.filter(status=Handoff.TRANSFERRED).exists()
        if fresh:
            _reset_for_retry(
                counterpart, assignment_status=DispatchAssignment.CANCELLED,
                reason=reason.strip(), detail=label, free_equipment=True, event_ms=event_ms,
            )
        elif handoff.giver_operation_id == counterpart.pk:
            # The TT giver keeps its leg; the assign_handoff it was given for
            # the dropped hand-off ends in OES (the retry sends a new one).
            giver_assignment = DispatchAssignment.objects.filter(operation=counterpart).first()
            for stale in (
                giver_assignment.commands.filter(command_type=COMMAND_ASSIGN_HANDOFF).exclude(
                    status__in=TERMINAL_COMMAND_STATES,
                ) if giver_assignment is not None else []
            ):
                if (stale.payload.get("data") or {}).get("handoff_id") == str(handoff.handoff_id):
                    stale.status = EquipmentCommand.CANCELLED
                    stale.completed_at = now
                    stale.save(update_fields=["status", "completed_at"])
        logger.warning(
            "Hand-off %s dropped (%s); leg %s will be dispatched again.",
            handoff.handoff_id, label, operation.tos_leg_id,
        )
        handoff.delete()
    if not order.operations.exclude(status=ExecutionOperation.PLANNED).exists() \
            and order.status == ExecutionOrder.IN_PROGRESS:
        order.status = ExecutionOrder.RELEASED
        order.started_at = None
        order.save(update_fields=["status", "started_at", "updated_at"])
    logger.warning(
        "%s (%s) for command %s on %s: the DCMD was sent before the CHE was free; "
        "the leg stays planned and %s keeps its flags.",
        label, reason.strip(), command.pk, assignment.equipment.name, assignment.equipment.name,
    )
    return True


def cancel_command(command, *, reason, anchor_sim_ms=None):
    """OES-initiated cancel: mark the command cancelled and queue a cancel DCMD (T-007)."""
    if command.status in TERMINAL_COMMAND_STATES:
        return None
    command.status = EquipmentCommand.CANCELLED
    command.completed_at = timezone.now()
    command.save(update_fields=["status", "completed_at"])
    return queue_cancel_dcmd(command, reason=reason, anchor_sim_ms=anchor_sim_ms)


def _cancel_operation(operation, *, reason, event_ms, anchor_sim_ms):
    now = timezone.now()
    if operation.status in {
        ExecutionOperation.COMPLETE, ExecutionOperation.CANCELLED, ExecutionOperation.FAILED,
    }:
        return False
    assignment = DispatchAssignment.objects.filter(operation=operation).first()
    if assignment is not None:
        for command in assignment.commands.exclude(command_type=COMMAND_CANCEL).order_by(
            "created_at", "command_id",
        ):
            if command.command_type == COMMAND_ASSIGN_HANDOFF:
                # Godot holds one active command per CHE: cancelling the leg
                # command clears the CHE; the H2 add-on just closes in OES.
                if command.status not in TERMINAL_COMMAND_STATES:
                    command.status = EquipmentCommand.CANCELLED
                    command.completed_at = now
                    command.save(update_fields=["status", "completed_at"])
                continue
            cancel_command(command, reason=reason, anchor_sim_ms=anchor_sim_ms)
        if assignment.status not in {DispatchAssignment.COMPLETE, DispatchAssignment.FAILED}:
            assignment.status = DispatchAssignment.CANCELLED
            assignment.completed_at = now
            assignment.failure_reason = reason
            assignment.save(update_fields=["status", "completed_at", "failure_reason"])
        equipment = assignment.equipment
        equipment.working = False
        equipment.is_dispatched = False
        equipment.is_available = equipment.powered_on and not equipment.is_in_maintenance
        live = assignment.commands.exclude(simulation_session=None).first()
        equipment.idle_since_event_ms = session_event_ms(
            live.simulation_session if live is not None else None, event_ms,
        )
        equipment.save(update_fields=[
            "working", "is_dispatched", "is_available", "idle_since_event_ms",
        ])
    if operation.status not in {
        ExecutionOperation.COMPLETE, ExecutionOperation.CANCELLED, ExecutionOperation.FAILED,
    }:
        operation.status = ExecutionOperation.CANCELLED
        operation.actual_end = now
        operation.failure_reason = reason
        operation.save(update_fields=["status", "actual_end", "failure_reason"])
        return True
    return False


def _timeout_reporter_role(handoff):
    """Role of the waiter that raised the exception, from ``exception_detail``."""
    detail = (handoff.exception_detail or "").strip()
    parts = detail.split()
    if len(parts) < 2 or parts[0] != "no":
        return None
    absent = parts[1]
    if absent == _absent_type_label(handoff.receiver_equipment):
        return Handoff.GIVER
    if absent == _absent_type_label(handoff.giver_equipment):
        return Handoff.RECEIVER
    return None


def _late_handoff_timed_out(handoff, role):
    """N3 / S-1: a timed-out report on a hand-off that is no longer pending."""
    if handoff.status == Handoff.TRANSFERRED:
        raise ResultRejected(
            "handoff_not_pending",
            f"{role} handoff_timed_out after transfer",
            conflict=_flag_conflict(handoff, f"{role} handoff_timed_out after transfer"),
        )
    if handoff.status == Handoff.EXCEPTION:
        first = _timeout_reporter_role(handoff)
        if first and first != role:
            logger.warning(
                "S1 same-tick rule did not hold at source: %s "
                "handoff_timed_out on exception hand-off %s (first report was %s).",
                role, handoff.handoff_id, first,
            )
        else:
            logger.info(
                "Idempotent no-op: late or duplicate handoff_timed_out for %s "
                "hand-off %s (role %s).",
                handoff.status, handoff.handoff_id, role,
            )
        return False
    logger.info(
        "Idempotent no-op: late or duplicate handoff_timed_out for %s "
        "hand-off %s (role %s).",
        handoff.status, handoff.handoff_id, role,
    )
    return False


def _warn_if_no_show_timeout_disabled(handoff, role):
    """TCL-034e / D-053: Godot never reports a no-show while the session's
    Sim/Timing/NoShowTimeoutEnabled is False. If one arrives anyway it is a
    Godot contradiction: OES still applies it (flow continues, D-027) and
    logs a WARNING so it is visible."""
    session = handoff.simulation_session
    if session is not None and session.no_show_timeout_enabled is False:
        logger.warning(
            "handoff_timed_out for hand-off %s from the %s while the session %s reported "
            "Sim/Timing/NoShowTimeoutEnabled=false; applying it anyway.",
            handoff.handoff_id, role, session.pk,
        )


def apply_handoff_timed_out(command, metrics, *, event_ms, sim_ms=None):
    """TCL-011 §6.3: accept ``handoff_timed_out`` from either side; raise once.

    The first report on a PENDING hand-off wins and raises the exception. The
    reporter is the waiter; the absent CHE is its counterpart, and ``detail``
    quotes that type and the session's N.

    A late report on a hand-off that is no longer pending changes nothing
    (N3 / S-1): ``exception`` or ``cancelled`` is an expected race and is a
    logged INFORMATIONAL no-op. A report from the *other* role on an
    ``exception`` hand-off means the S1 same-tick rule did not hold at the
    source, and is logged at WARNING. A report after ``transferred`` is a
    Godot contradiction: it is rejected (``handoff_not_pending``), logged at
    WARNING, and flagged on the hand-off (``conflict_count`` /
    ``last_conflict``). The transfer is not undone.

    On a same-tick tie Godot publishes the giver's report (S1 / rev 9.4).
    A CHE that keeps waiting re-reports every timeout period (D-059); each
    repeat is a same-side report on an ``exception`` hand-off and so the
    INFO no-op above (no second exception, event or conflict flag). OES
    applies reports in arrival order and cannot re-decide after the first
    has cancelled the legs; first applied is the safety net.

    Returns ``True`` when the exception was raised, ``False`` for a no-op.
    """
    handoff = _load_handoff(command, metrics)
    role = _role_for(handoff, command, metrics)
    _check_container(handoff, metrics)
    if handoff.status != Handoff.PENDING:
        return _late_handoff_timed_out(handoff, role)
    _warn_if_no_show_timeout_disabled(handoff, role)
    reason = NO_SHOW_REASON.value
    absent = (
        handoff.receiver_equipment if role == Handoff.GIVER else handoff.giver_equipment
    )
    detail = no_show_detail(handoff.simulation_session, absent_type=absent)
    handoff.status = Handoff.EXCEPTION
    handoff.exception_reason = reason
    handoff.exception_detail = detail
    handoff.exception_event_ms = int(event_ms) if event_ms is not None else None
    handoff.save(update_fields=[
        "status", "exception_reason", "exception_detail", "exception_event_ms", "updated_at",
    ])

    order = ExecutionOrder.objects.select_for_update().get(pk=handoff.order_id)
    cancelled_legs = []
    for operation in order.operations.select_for_update().order_by("sequence"):
        if _cancel_operation(
            operation, reason=reason, event_ms=event_ms, anchor_sim_ms=sim_ms,
        ):
            cancelled_legs.append(operation.tos_leg_id)
    # POL-13 / F3: the cancels above freed both machines without a terminal
    # result (the later ``cancelled`` is dropped), so auto mode sweeps here.
    from execution.services.auto_dispatch import schedule_auto_dispatch

    schedule_auto_dispatch(order.site_id)
    order.status = NO_SHOW_ORDER_STATUS
    order.failure_reason = reason
    order.completed_at = event_time(session_event_ms(handoff.simulation_session, event_ms))
    order.save(update_fields=["status", "failure_reason", "completed_at", "updated_at"])
    last_leg = order.operations.order_by("-sequence").first()
    outgoing = queue_execution_event(
        order,
        "handoff_exception",
        operation=handoff.giver_operation,
        equipment=handoff.giver_equipment,
        extra={
            "handoff_id": str(handoff.handoff_id),
            "reason": reason,
            "detail": detail,
            "from_che_id": handoff.giver_equipment.tos_che_id,
            "to_che_id": handoff.receiver_equipment.tos_che_id,
            "from_che_name": handoff.giver_equipment.name,
            "to_che_name": handoff.receiver_equipment.name,
            "giver_leg_id": handoff.giver_operation.tos_leg_id,
            "receiver_leg_id": handoff.receiver_operation.tos_leg_id,
            "cancelled_leg_ids": cancelled_legs,
            "container_visit_id": handoff.container_visit_id,
            "container_number": handoff.container_number or None,
            "destination_position_id": (
                last_leg.destination_inventory_position_id if last_leg else None
            ),
        },
        occurred_at=event_time(event_ms),
        event_id=derived_id("handoff_exception", handoff.handoff_id),
    )
    finalize_outbox_event(outgoing)
    return True


def apply_simulator_failure(command, *, event_ms=None, sim_ms=None):
    """TCL-011 §8 d / S2: a Godot ``failed`` / ``SIMULATOR_FAILURE`` stall.

    Marks the stalled leg failed. If a hand-off is still pending (including an
    H2 ``assign_handoff`` held by the TT), the hand-off is closed as
    ``exception`` and one ``handoff_exception`` is emitted; otherwise a
    ``leg_exception`` is emitted. Remaining live legs are cancelled and the
    order is completed by exception. Godot reports the stall on the live leg
    command id and closes the hand-off itself, so no ``handoff_timed_out``
    follows; a late one is the existing idempotent no-op.

    The detail quotes the CHE name and the session's ``leg_stall_timeout_s``
    (else ``SIMULATOR_LEG_STALL_TIMEOUT_S``, else 600). A duplicate or late
    result on an already-terminal command or leg is a logged no-op.

    Returns ``True`` when the stall was applied, ``False`` for a no-op.
    """
    assignment = command.assignment
    operation = assignment.operation
    equipment = assignment.equipment
    order = ExecutionOrder.objects.select_for_update().get(pk=operation.order_id)
    if command.status in TERMINAL_COMMAND_STATES or operation.status in {
        ExecutionOperation.COMPLETE, ExecutionOperation.CANCELLED, ExecutionOperation.FAILED,
    }:
        logger.info(
            "Idempotent no-op: late or duplicate SIMULATOR_FAILURE for %s "
            "command %s (leg %s).",
            command.status, command.command_id, operation.tos_leg_id,
        )
        return False

    reason = NO_SHOW_REASON.value
    detail = stall_detail(command.simulation_session, equipment)
    now = timezone.now()
    command.status = EquipmentCommand.FAILED
    command.completed_at = now
    command.save(update_fields=["status", "completed_at"])
    for other in assignment.commands.exclude(status__in=TERMINAL_COMMAND_STATES).exclude(
        pk=command.pk,
    ).order_by("created_at", "command_id"):
        # The H2 assign_handoff is an add-on on the same assignment; Godot
        # already closed the hand-off with the stall, so just end it in OES.
        if other.command_type == COMMAND_CANCEL:
            continue
        other.status = EquipmentCommand.FAILED
        other.completed_at = now
        other.save(update_fields=["status", "completed_at"])
    assignment.status = DispatchAssignment.FAILED
    assignment.completed_at = now
    assignment.failure_reason = reason
    assignment.failure_detail = detail
    assignment.save(update_fields=[
        "status", "completed_at", "failure_reason", "failure_detail",
    ])
    operation.status = ExecutionOperation.FAILED
    operation.actual_end = now
    operation.failure_reason = reason
    operation.failure_detail = detail
    operation.save(update_fields=[
        "status", "actual_end", "failure_reason", "failure_detail",
    ])
    equipment.working = False
    equipment.is_dispatched = False
    equipment.is_available = equipment.powered_on and not equipment.is_in_maintenance
    equipment.idle_since_event_ms = session_event_ms(command.simulation_session, event_ms)
    equipment.save(update_fields=[
        "working", "is_dispatched", "is_available", "idle_since_event_ms",
    ])
    # POL-13: a terminal ``failed`` frees the CHE; auto mode re-sweeps after commit.
    from execution.services.auto_dispatch import schedule_auto_dispatch

    schedule_auto_dispatch(order.site_id)

    pending = list(
        Handoff.objects.select_for_update().filter(
            Q(giver_operation=operation) | Q(receiver_operation=operation),
            status=Handoff.PENDING,
        ).select_related(
            "giver_operation", "receiver_operation",
            "giver_equipment", "receiver_equipment",
        ).order_by("created_at", "handoff_id")
    )
    for handoff in pending:
        handoff.status = Handoff.EXCEPTION
        handoff.exception_reason = reason
        handoff.exception_detail = detail
        handoff.exception_event_ms = int(event_ms) if event_ms is not None else None
        handoff.save(update_fields=[
            "status", "exception_reason", "exception_detail", "exception_event_ms", "updated_at",
        ])

    cancelled_legs = []
    for other_operation in order.operations.select_for_update().order_by("sequence"):
        if other_operation.pk == operation.pk:
            continue
        if _cancel_operation(
            other_operation, reason=reason, event_ms=event_ms, anchor_sim_ms=sim_ms,
        ):
            cancelled_legs.append(other_operation.tos_leg_id)

    order.status = NO_SHOW_ORDER_STATUS
    order.failure_reason = reason
    order.failure_detail = detail
    order.completed_at = event_time(session_event_ms(command.simulation_session, event_ms))
    order.save(update_fields=[
        "status", "failure_reason", "failure_detail", "completed_at", "updated_at",
    ])
    last_leg = order.operations.order_by("-sequence").first()
    destination = last_leg.destination_inventory_position_id if last_leg else None
    if pending:
        handoff = pending[0]
        outgoing = queue_execution_event(
            order,
            "handoff_exception",
            operation=handoff.giver_operation,
            equipment=handoff.giver_equipment,
            extra={
                "handoff_id": str(handoff.handoff_id),
                "reason": reason,
                "detail": detail,
                "from_che_id": handoff.giver_equipment.tos_che_id,
                "to_che_id": handoff.receiver_equipment.tos_che_id,
                "from_che_name": handoff.giver_equipment.name,
                "to_che_name": handoff.receiver_equipment.name,
                "giver_leg_id": handoff.giver_operation.tos_leg_id,
                "receiver_leg_id": handoff.receiver_operation.tos_leg_id,
                "cancelled_leg_ids": cancelled_legs,
                "container_visit_id": handoff.container_visit_id,
                "container_number": handoff.container_number or None,
                "destination_position_id": destination,
            },
            occurred_at=event_time(event_ms),
            event_id=derived_id("handoff_exception", handoff.handoff_id),
        )
    else:
        outgoing = queue_execution_event(
            order,
            "leg_exception",
            operation=operation,
            equipment=equipment,
            extra={
                "reason": reason,
                "detail": detail,
                "cancelled_leg_ids": cancelled_legs,
                "container_visit_id": order.container_visit_id,
                "container_number": order.container_number or None,
                "destination_position_id": destination,
            },
            occurred_at=event_time(event_ms),
            event_id=derived_id("leg_exception", command.command_id),
        )
    finalize_outbox_event(outgoing)
    return True


def abort_handoffs_for_operation(operation, *, reason, event_ms=None, sim_ms=None):
    """TL review B-2: a leg of a pending hand-off ended without a transfer.

    The hand-off goes ``cancelled`` and the counterpart leg is cancelled with a
    cancel DCMD, so neither CHE stays locked out or keeps a live command.
    Returns the cancelled hand-offs.
    """
    closed = []
    pending = Handoff.objects.select_for_update().filter(
        Q(giver_operation=operation) | Q(receiver_operation=operation),
        status=Handoff.PENDING,
    ).select_related("giver_operation", "receiver_operation")
    for handoff in pending.order_by("created_at", "handoff_id"):
        handoff.status = Handoff.CANCELLED
        handoff.exception_reason = reason[:40]
        handoff.exception_event_ms = int(event_ms) if event_ms is not None else None
        handoff.save(update_fields=[
            "status", "exception_reason", "exception_event_ms", "updated_at",
        ])
        counterpart = (
            handoff.receiver_operation
            if handoff.giver_operation_id == operation.pk
            else handoff.giver_operation
        )
        _cancel_operation(counterpart, reason=reason, event_ms=event_ms, anchor_sim_ms=sim_ms)
        logger.warning(
            "Hand-off %s cancelled (%s); counterpart leg %s cancelled.",
            handoff.handoff_id, reason, counterpart.tos_leg_id,
        )
        closed.append(handoff)
    return closed


def close_session_handoffs(sessions, *, reason):
    """TL review B-2: a stopped, failed or abandoned session leaves no pending hand-off.

    No DCMD is sent: the session's simulator is gone or going. Returns the count.
    """
    if isinstance(sessions, SimulationSession):
        sessions = [sessions]
    return Handoff.objects.filter(
        simulation_session__in=list(sessions), status=Handoff.PENDING,
    ).update(status=Handoff.CANCELLED, exception_reason=reason[:40], updated_at=timezone.now())
