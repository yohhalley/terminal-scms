"""D-056 BE-1: OES applies tcl-002.5 simulator skip results.

Design note v0.3 §2.1–§2.6 and §3.2, Archer C1–C6, Squirrel N10–N12 / E6–E8.

Godot applies a skip itself and reports it with the existing result events,
each flagged ``Command/Result/Synthetic=true`` and carrying the same
``SkipId``, ``SkippedCommandId``, ``SkipWait``, ``SkippedStep``,
``SkipReason``, ``SkipDetail`` and ``StuckSinceMs`` (C3). OES checks them,
records them and derives one ``step_skipped`` per ``SkipId``:

* ``step_skipped`` is emitted when OES applies the **first** result of a new
  ``SkipId``: the receipt ends ``applied`` and no earlier *applied* receipt
  stored that ``skip_id`` (C1). Rejected and informational receipts never
  store ``skip_id``, so they can neither fire nor block it. The event id is
  ``derived_id("step_skipped", skip_id)`` and the emit is also guarded against
  an existing ``OutboxEvent`` with that id (C5).
* ``arrived_at_*`` / ``waiting_for_handoff`` stay informational for a wait
  skip (``SkipWait`` W1–W4: the transfer or completion follows in the same
  tick). TL decision 2 Dec (GD-2): with ``SkipWait=STALL`` such a result is
  the whole skip (an empty or loaded drive that snaps to the lane), so it is
  applied, stores ``skip_id`` and emits ``step_skipped``. If a transfer of the
  same skip follows, the ``SkipId`` dedupe keeps it to one ``step_skipped``.
* ``SkippedCommandId`` must name a live-leg command of the same session and
  the same order (or the same hand-off) as the carrying command; anything
  else is rejected ``skipped_command_mismatch`` (C2). It is read with a plain
  query: the session lock already serialises the ingest.
* A skip never sends a cancel DCMD and never completes the order by
  exception: the hand-off ends ``transferred`` + ``synthetic`` with
  ``exception_reason=SIMULATOR_FAILURE`` and the E8 detail, the operation
  records ``skipped_step`` and completes normally.
* OT-1 (cancel vs skip): the session lock decides. If an operator cancel was
  applied first, every later synthetic result is rejected
  ``handoff_not_pending`` with a WARNING naming the container number, the CHE
  and the HandoffId.

Lock order (#71): the ingest holds the session; ``_apply_command_result``
locks the command with its joined rows; this module locks the hand-off(s),
then writes the order / operations. The ``SkipId`` lookup and every skip write
run inside that transaction.

A lost skip result has a defined outcome (BE-1 acceptance): each result is
applied on its own, so a lost result leaves exactly the state its siblings
produced. A lost giver ``handoff_completed`` is covered by the receiver side
(the first side transfers custody); a lost leg ``completed`` leaves that leg
live in OES until its sim-time TTL expires, as for a lost normal result; and
``step_skipped`` is still emitted by whichever result of the skip is applied
first.
"""

import logging
import uuid
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import Q

from execution.models import (
    CommandResultReceipt,
    EquipmentCommand,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
)
from execution.services.contract_version import skip_only_metrics_in
from execution.services.dispatch import (
    COMMAND_ASSIGN_HANDOFF,
    COMMAND_CANCEL,
    derived_id,
    event_time,
)
from execution.services.events import finalize_outbox_event, queue_execution_event

logger = logging.getLogger(__name__)

SKIP_REASON = "SIMULATOR_FAILURE"

WAIT_W1, WAIT_W2, WAIT_W3, WAIT_W4, WAIT_STALL = "W1", "W2", "W3", "W4", "STALL"
# Closed (§3.2). Informational only: not part of SkipId (E6).
SKIP_WAITS = (WAIT_W1, WAIT_W2, WAIT_W3, WAIT_W4, WAIT_STALL)
HANDOFF_WAITS = frozenset({WAIT_W1, WAIT_W2, WAIT_W3, WAIT_W4})
# Closed (§3.2, N10). ``qc_cycle`` is the QC discharge cycle; never ``qc_hold``.
SKIPPED_STEPS = (
    "tt_drive_to_source",
    "qc_cycle",
    "rtg_positioning",
    "tt_drive_to_destination",
    "rtg_drop",
)

# §2.6: who waits in each hand-off wait (the other party is the absent CHE).
_WAITER_ROLE = {
    WAIT_W1: Handoff.GIVER,     # QC waits for the TT at H1
    WAIT_W2: Handoff.RECEIVER,  # TT waits for the QC at H1
    WAIT_W3: Handoff.GIVER,     # TT waits for the RTG at H2
    WAIT_W4: Handoff.RECEIVER,  # RTG waits for the TT at H2
}
# Results that open a hand-off wait on the waiter's side (§2.6 "already in an open W*").
_WAIT_OPEN_EVENTS = frozenset({"waiting_for_handoff", "wait_started"})
# A skip never ends a leg as a failure, and a skip has no time-out report (§3.2).
SYNTHETIC_UNSUPPORTED_EVENTS = frozenset({"failed", "cancelled", "handoff_timed_out"})

# Receipt reasons.
SKIP_METRICS_INVALID = "skip_metrics_invalid"
SKIPPED_COMMAND_MISMATCH = "skipped_command_mismatch"
SYNTHETIC_EVENT_UNSUPPORTED = "synthetic_event_unsupported"
SKIP_HANDOFF_UNKNOWN = "skip_handoff_unknown"
HANDOFF_NOT_PENDING = "handoff_not_pending"

_M = "Command/Result/"


@dataclass
class SkipResult:
    """The skip metrics of one synthetic result, parsed and then resolved."""

    skip_id: uuid.UUID
    skipped_command_id: uuid.UUID
    wait: str
    skipped_step: str
    reason: str
    detail: str
    stuck_since_ms: int
    skipped_command: EquipmentCommand = None
    handoff: Handoff = None
    extra: dict = field(default_factory=dict)

    @property
    def is_stall(self):
        return self.wait == WAIT_STALL

    def flags(self):
        """Optional fields on every business event produced from this skip (§3.3)."""
        return {"synthetic": True, "skip_id": str(self.skip_id)}


def _rejected(code, message=""):
    # Imported lazily: handoffs imports this module's constants.
    from execution.services.handoffs import ResultRejected

    return ResultRejected(code, message or code)


def _uuid_metric(metrics, name):
    value = metrics.get(_M + name)
    if not isinstance(value, str) or not value.strip():
        raise _rejected(SKIP_METRICS_INVALID, f"{name} must be a UUID string.")
    try:
        return uuid.UUID(value.strip())
    except ValueError as exc:
        raise _rejected(SKIP_METRICS_INVALID, f"{name} must be a UUID string.") from exc


def parse_skip_result(metrics):
    """The ``SkipResult`` of a synthetic result, ``None`` for a normal one.

    Metric types and closed lists are pinned (§3.2, N10). ``Synthetic=false``
    alone is a normal result; any other skip-only metric without
    ``Synthetic=true`` is rejected (C6 spirit: nothing reaches the skip store
    unless the result says it is a skip).
    """
    present = skip_only_metrics_in(metrics)
    if not present:
        return None
    synthetic = metrics.get(_M + "Synthetic")
    if synthetic is not True:
        if synthetic is False and present == [_M + "Synthetic"]:
            return None
        if not isinstance(synthetic, (bool, type(None))):
            raise _rejected(SKIP_METRICS_INVALID, "Synthetic must be a Boolean.")
        raise _rejected(SKIP_METRICS_INVALID, "Skip metrics require Synthetic=true.")
    skip_id = _uuid_metric(metrics, "SkipId")
    skipped_command_id = _uuid_metric(metrics, "SkippedCommandId")
    wait = metrics.get(_M + "SkipWait")
    if wait not in SKIP_WAITS:
        raise _rejected(SKIP_METRICS_INVALID, f"SkipWait {wait!r} is not one of {', '.join(SKIP_WAITS)}.")
    step = metrics.get(_M + "SkippedStep")
    if step not in SKIPPED_STEPS:
        raise _rejected(SKIP_METRICS_INVALID, f"SkippedStep {step!r} is not in the closed list.")
    reason = metrics.get(_M + "SkipReason")
    if reason in {None, ""}:
        reason = SKIP_REASON
    if reason != SKIP_REASON:
        raise _rejected(SKIP_METRICS_INVALID, f"SkipReason {reason!r} is not {SKIP_REASON}.")
    stuck = metrics.get(_M + "StuckSinceMs")
    if isinstance(stuck, bool) or not isinstance(stuck, int):
        raise _rejected(SKIP_METRICS_INVALID, "StuckSinceMs must be an Int64.")
    detail = metrics.get(_M + "SkipDetail")
    if detail is not None and not isinstance(detail, str):
        raise _rejected(SKIP_METRICS_INVALID, "SkipDetail must be a String.")
    return SkipResult(
        skip_id=skip_id,
        skipped_command_id=skipped_command_id,
        wait=wait,
        skipped_step=step,
        reason=reason,
        detail=(detail or "").strip(),
        stuck_since_ms=int(stuck),
    )


def expected_skip_id(session_id, handoff_id, skipped_step):
    """§3.2: ``uuid5(Session/Id, HandoffId + ":" + SkippedStep)``."""
    return uuid.uuid5(uuid.UUID(str(session_id)), f"{handoff_id}:{skipped_step}")


def _command_handoff_id(command):
    return ((command.payload or {}).get("data") or {}).get("handoff_id")


def _validate_skipped_command(command, skip, metrics):
    """C2: the skipped command exists, is a live-leg command of the same session
    and of the same order (or the same hand-off) as the carrying command."""
    skipped = EquipmentCommand.objects.select_related(
        "assignment__operation", "assignment__equipment",
    ).filter(pk=skip.skipped_command_id).first()
    if skipped is None:
        raise _rejected(SKIPPED_COMMAND_MISMATCH, f"Unknown SkippedCommandId {skip.skipped_command_id}.")
    if skipped.simulation_session_id != command.simulation_session_id:
        raise _rejected(SKIPPED_COMMAND_MISMATCH, "SkippedCommandId belongs to another session.")
    if skipped.command_type in {COMMAND_ASSIGN_HANDOFF, COMMAND_CANCEL}:
        # §3.2: the stuck CHE's live leg, never the TT assign_handoff id.
        raise _rejected(SKIPPED_COMMAND_MISMATCH, "SkippedCommandId is not a live-leg command.")
    same_order = skipped.assignment.operation.order_id == command.assignment.operation.order_id
    if not same_order:
        result_handoff = metrics.get(_M + "HandoffId") or _command_handoff_id(command)
        if not result_handoff or str(result_handoff) != str(_command_handoff_id(skipped) or ""):
            raise _rejected(SKIPPED_COMMAND_MISMATCH, "SkippedCommandId belongs to another order.")
    return skipped


def _resolve_handoff(command, skip, metrics):
    """The hand-off of this skip (stall HandoffId rule, C4 / §3.2).

    ``SkipId`` is ``uuid5(Session/Id, HandoffId:SkippedStep)`` on the live
    command's *current* hand-off, so the hand-off is the one among the skipped
    leg's hand-offs whose derived id matches. A leg that holds no hand-off (an
    RTG set-down after H2 has no pending one) still matches its transferred
    H2. Without a match (WARNING) the result's ``HandoffId`` is used, then, for
    a stall, the earliest hand-off of the leg that is not yet transferred.
    Locked here, after the command (#71 order).
    """
    operation = skip.skipped_command.assignment.operation
    candidates = list(
        Handoff.objects.select_for_update().filter(
            Q(giver_operation=operation) | Q(receiver_operation=operation),
        ).select_related(
            "giver_operation", "receiver_operation", "giver_equipment", "receiver_equipment",
        ).order_by("created_at", "handoff_id")
    )
    session_id = command.simulation_session_id
    for handoff in candidates:
        if session_id and expected_skip_id(session_id, handoff.pk, skip.skipped_step) == skip.skip_id:
            return handoff
    reported = metrics.get(_M + "HandoffId") or _command_handoff_id(command)
    logger.warning(
        "SkipId %s matches no hand-off of leg %s for step %s; falling back to HandoffId %s.",
        skip.skip_id, operation.tos_leg_id, skip.skipped_step, reported or "-",
    )
    for handoff in candidates:
        if reported and str(handoff.pk) == str(reported):
            return handoff
    if skip.is_stall:
        for handoff in candidates:
            if handoff.status != Handoff.TRANSFERRED:
                return handoff
        return None
    if reported:
        handoff = Handoff.objects.select_for_update().filter(pk=str(reported)).first()
        if handoff is not None and handoff.order_id == operation.order_id:
            return handoff
    return None


def _check_cancel_race(command, event, skip):
    """OT-1: an operator cancel applied first wins; late synthetic results are rejected."""
    order = command.assignment.operation.order
    cancelled = (
        order.status == ExecutionOrder.CANCELLED
        or command.status == EquipmentCommand.CANCELLED
        or skip.skipped_command.status == EquipmentCommand.CANCELLED
        or (skip.handoff is not None and skip.handoff.status == Handoff.CANCELLED)
    )
    if not cancelled:
        return
    equipment = command.assignment.equipment
    logger.warning(
        "OT-1 cancel vs skip: synthetic %s (SkipId %s) for container %s on CHE %s "
        "(HandoffId %s) arrived after the cancel was applied; rejected.",
        event, skip.skip_id, order.container_number or "-",
        equipment.name or equipment.tos_che_id,
        skip.handoff.handoff_id if skip.handoff is not None else "-",
    )
    raise _rejected(HANDOFF_NOT_PENDING, "Synthetic result after an applied cancel (OT-1).")


def prepare_skip(command, event, metrics, skip):
    """Validate and resolve one synthetic result before it is applied."""
    if command.command_type == COMMAND_CANCEL:
        raise _rejected(SYNTHETIC_EVENT_UNSUPPORTED, "A cancel DCMD has no skip results.")
    if event in SYNTHETIC_UNSUPPORTED_EVENTS:
        raise _rejected(
            SYNTHETIC_EVENT_UNSUPPORTED, f"A skip does not report {event} (design note §3.2).",
        )
    skip.skipped_command = _validate_skipped_command(command, skip, metrics)
    skip.handoff = _resolve_handoff(command, skip, metrics)
    if skip.wait in HANDOFF_WAITS and skip.handoff is None:
        raise _rejected(SKIP_HANDOFF_UNKNOWN, f"A {skip.wait} skip needs its hand-off.")
    _check_cancel_race(command, event, skip)
    if not skip.detail:
        skip.detail = _fallback_detail(command, skip)
    return skip


def _fallback_detail(command, skip):
    """E8 text when Godot sent no ``SkipDetail``."""
    from execution.services.handoffs import (
        _absent_type_label,
        leg_stall_timeout_s,
        no_show_detail,
        stall_detail,
    )

    session = command.simulation_session
    if skip.is_stall or skip.handoff is None:
        return stall_detail(session, skip.skipped_command.assignment.equipment)
    handoff = skip.handoff
    absent = (
        handoff.receiver_equipment
        if _WAITER_ROLE[skip.wait] == Handoff.GIVER else handoff.giver_equipment
    )
    if session is not None and session.no_show_timeout_enabled is False:
        # E8: switch off, the waiter's leg stall clock fired.
        return f"no {_absent_type_label(absent)} within {leg_stall_timeout_s(session)} s"
    return no_show_detail(session, absent_type=absent)


def _in_open_wait(equipment, handoff):
    """§2.6: the CHE already reported an open (non-synthetic) wait on this hand-off."""
    receipts = CommandResultReceipt.objects.filter(
        command__assignment__equipment=equipment,
        command__simulation_session_id=handoff.simulation_session_id,
        event__in=_WAIT_OPEN_EVENTS,
    ).select_related("command")
    for receipt in receipts:
        metrics = receipt.raw_metrics or {}
        if metrics.get(_M + "Synthetic") is True:
            continue  # E7: a synthetic arrival opens no wait
        reported = metrics.get(_M + "HandoffId") or _command_handoff_id(receipt.command)
        if reported and str(reported) == str(handoff.handoff_id):
            return True
    return False


def affected_che_ids(skip):
    """F2 (§2.6): the TOS CHE ids of the machines in the skipped step."""
    handoff = skip.handoff
    if skip.wait in HANDOFF_WAITS:
        giver = handoff.giver_equipment.tos_che_id
        receiver = handoff.receiver_equipment.tos_che_id
        ids = [giver, receiver] if _WAITER_ROLE[skip.wait] == Handoff.GIVER else [receiver, giver]
        return list(dict.fromkeys(ids))
    stuck = skip.skipped_command.assignment.equipment
    ids = [stuck.tos_che_id]
    if handoff is not None and handoff.status == Handoff.PENDING:
        counterpart = (
            handoff.receiver_equipment
            if handoff.giver_equipment_id == stuck.pk else handoff.giver_equipment
        )
        if counterpart.pk != stuck.pk and _in_open_wait(counterpart, handoff):
            ids.append(counterpart.tos_che_id)
    return ids


def emit_step_skipped(command, skip, *, event_ms=None):
    """Queue the one ``step_skipped`` of this ``SkipId``; ``None`` when already emitted."""
    if CommandResultReceipt.objects.filter(
        skip_id=skip.skip_id, status=CommandResultReceipt.APPLIED,
    ).exists():
        return None
    event_id = derived_id("step_skipped", skip.skip_id)
    if OutboxEvent.objects.filter(pk=event_id).exists():  # C5
        logger.warning("step_skipped %s for SkipId %s already queued; not re-emitted.",
                       event_id, skip.skip_id)
        return None
    skipped_operation = skip.skipped_command.assignment.operation
    stuck = skip.skipped_command.assignment.equipment
    order = command.assignment.operation.order
    handoff = skip.handoff
    extra = {
        "reason": skip.reason,
        "detail": skip.detail,
        "wait": skip.wait,
        "skipped_step": skip.skipped_step,
        "skip_id": str(skip.skip_id),
        "stuck_since_ms": skip.stuck_since_ms,
        "affected_che_ids": affected_che_ids(skip),
        "container_visit_id": (
            handoff.container_visit_id if handoff is not None and handoff.container_visit_id
            else order.container_visit_id
        ),
        "container_number": (
            (handoff.container_number if handoff is not None else "") or order.container_number
            or None
        ),
    }
    if handoff is not None:
        extra.update({
            "handoff_id": str(handoff.handoff_id),
            "from_che_id": handoff.giver_equipment.tos_che_id,
            "to_che_id": handoff.receiver_equipment.tos_che_id,
            "from_che_name": handoff.giver_equipment.name,
            "to_che_name": handoff.receiver_equipment.name,
        })
    try:
        with transaction.atomic():
            outgoing = queue_execution_event(
                order,
                "step_skipped",
                operation=skipped_operation,
                equipment=stuck,
                extra=extra,
                occurred_at=event_time(event_ms),
                event_id=event_id,
            )
            finalize_outbox_event(outgoing)
    except IntegrityError:  # C5: a concurrent or future path queued it first
        logger.warning("step_skipped %s for SkipId %s already exists.", event_id, skip.skip_id)
        return None
    if not skipped_operation.skipped_step:
        skipped_operation.skipped_step = skip.skipped_step
        skipped_operation.save(update_fields=["skipped_step"])
    logger.info(
        "Skip %s (%s, %s) on %s for container %s: %s.",
        skip.skip_id, skip.wait, skip.skipped_step, stuck.name or stuck.tos_che_id,
        extra["container_number"] or "-", skip.detail,
    )
    return outgoing
