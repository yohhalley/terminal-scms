import logging
import uuid

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from execution.models import (
    CommandResultReceipt,
    EquipmentCommand,
    EquipmentState,
    SimulationSession,
)
from execution.services.dispatch import COMMAND_CANCEL, TERMINAL_COMMAND_STATES, apply_command_event
from execution.services.equipment_state import record_work_state, reset_work_states
from execution.services.events import source_sim_time
from execution.services.handoffs import (
    NO_SHOW_REASON,
    ResultRejected,
    apply_handoff_completed,
    apply_handoff_timed_out,
    apply_simulator_failure,
    close_session_handoffs,
    record_conflict,
)
from execution.services.contract_version import (
    SUPPORTED_MAJORS,
    UNSUPPORTED_VERSION_REASON,
    effective_version,
    parse_contract_version,
    session_version,
    skip_only_metrics_in,
    supports_skip_results,
)
from execution.services.spreader_profile import latch_rtg_transfer, record_spreader_sample
from execution.services.skips import (
    WAIT_STALL,
    emit_step_skipped,
    parse_skip_result,
    prepare_skip,
)
from execution.sparkplug import decode_payload, metrics_by_name, parse_topic

logger = logging.getLogger(__name__)

# Results Godot publishes for observability only (contract §3.3, §4 steps 5/6/11).
INFORMATIONAL_EVENTS = {
    "arrived_at_source",
    "arrived_at_destination",
    "waiting_for_handoff",
    "wait_started",
    # D-152 T-QC: the QC left waiting_for_tt because the truck arrived late.
    # Informational; while the command is open its Work/State (holding) is
    # still recorded, which ends the waiting_for_tt span.
    "handoff_resumed",
}


NODE_ID_METRIC = "Session/Id"
SITE_ID_METRIC = "Site/Id"
REVISION_METRIC = "Configuration/Revision"
CHECKSUM_METRIC = "Configuration/Checksum"
CONTRACT_VERSION_METRIC = "Contract/Version"


def _uuid(value, label):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{label} must be a UUID.") from exc


def _active_session(topic_parts):
    try:
        return (
            SimulationSession.objects.select_for_update()
            .select_related("site__enterprise")
            .defer(
                "bootstrap_payload",
                "site__snapshot_payload",
                "site__source_payload",
                "site__enterprise__source_payload",
            )
            .get(
                sparkplug_group_id=topic_parts["group_id"],
                sparkplug_node_id=topic_parts["node_id"],
                actual_state__in=SimulationSession.ACTIVE_STATES,
            )
        )
    except SimulationSession.DoesNotExist as exc:
        raise ValidationError("Sparkplug message does not belong to an active session.") from exc


def _track_sequence(session, sequence, *, reset=False):
    if sequence is None:
        raise ValidationError("Sparkplug lifecycle and data messages require seq.")
    sequence = int(sequence)
    if not 0 <= sequence <= 255:
        raise ValidationError("Sparkplug seq must be between 0 and 255.")
    if reset:
        if sequence != 0:
            raise ValidationError("NBIRTH must reset seq to zero.")
    elif session.sparkplug_last_sequence is not None:
        expected = (session.sparkplug_last_sequence + 1) % 256
        if sequence != expected:
            session.sequence_gap_count += 1
    session.sparkplug_last_sequence = sequence


def _require_session_identity(session, metrics):
    if _uuid(metrics.get(NODE_ID_METRIC), NODE_ID_METRIC) != session.pk:
        raise ValidationError("NBIRTH session identity does not match the active session.")
    if _uuid(metrics.get(SITE_ID_METRIC), SITE_ID_METRIC) != session.site.source_id:
        raise ValidationError("NBIRTH Site identity does not match the active session.")
    if int(metrics.get(REVISION_METRIC, -1)) != session.configuration_revision:
        raise ValidationError("NBIRTH configuration revision does not match the session.")
    if str(metrics.get(CHECKSUM_METRIC, "")) != session.configuration_checksum:
        raise ValidationError("NBIRTH configuration checksum does not match the session.")


def _equipment_for_device(session, device_id, metrics=None):
    metrics = metrics or {}
    identity = metrics.get("Identity/Id")
    query = EquipmentState.objects.select_for_update().filter(site=session.site)
    if identity is not None:
        try:
            return query.get(tos_che_id=int(identity))
        except (TypeError, ValueError, EquipmentState.DoesNotExist) as exc:
            raise ValidationError("DBIRTH references an unknown CHE identity.") from exc
    try:
        return query.get(sparkplug_device_id=device_id)
    except EquipmentState.DoesNotExist as exc:
        raise ValidationError("Sparkplug Device ID is not born for this Site.") from exc


def _apply_device_metrics(equipment, session, metrics, sequence, *, birth=False):
    field_metrics = {
        "State/PoweredOn": ("powered_on", bool),
        "State/Working": ("working", bool),
        "State/IsAvailable": ("is_available", bool),
        "State/IsDispatched": ("is_dispatched", bool),
        "State/InMaintenance": ("is_in_maintenance", bool),
        "Position/Latitude": ("latitude", float),
        "Position/Longitude": ("longitude", float),
        "Position/HeadingTrueNorthDeg": ("rotation", float),
        "Fuel/LevelPercent": ("fuel_level", float),
        "Energy/LevelPercent": ("energy_level", float),
        "Motion/DrivingSpeedMps": ("speed_mps", float),
    }
    from execution.services.auto_dispatch import (
        equipment_is_ready, schedule_if_equipment_became_ready,
    )

    was_ready = equipment_is_ready(equipment)
    changed = []
    for metric_name, (field_name, caster) in field_metrics.items():
        if metric_name not in metrics:
            continue
        value = metrics[metric_name]
        if value is not None:
            setattr(equipment, field_name, caster(value))
            changed.append(field_name)
    now = timezone.now()
    equipment.simulation_session = session
    equipment.device_connected = True
    equipment.data_valid = True
    equipment.sparkplug_last_sequence = sequence
    equipment.sparkplug_bdseq = session.sparkplug_bdseq
    equipment.source_timestamp = now
    equipment.last_seen_at = now
    equipment.state_source = EquipmentState.SIMULATOR
    equipment.raw_state = metrics
    changed.extend([
        "simulation_session", "device_connected", "data_valid",
        "sparkplug_last_sequence", "sparkplug_bdseq", "source_timestamp",
        "last_seen_at", "state_source", "raw_state",
    ])
    if birth:
        equipment.last_birth_at = now
        changed.append("last_birth_at")
        if equipment.idle_since_event_ms is None and session.start_epoch_ms is not None:
            # D-014: a CHE never given an order is idle since the run started.
            equipment.idle_since_event_ms = session.start_epoch_ms
            changed.append("idle_since_event_ms")
    equipment.save(update_fields=list(dict.fromkeys(changed)))
    # Live QC/RTG spreader side-profile: keep the ~120 s sample window.
    record_spreader_sample(equipment, metrics, received_at=now, birth=birth)
    latch_rtg_transfer(equipment, metrics)
    # POL-13 / F2: first valid data, or back from stale / fault / maintenance.
    schedule_if_equipment_became_ready(equipment, was_ready)
    return equipment


def _optional_int(metrics, name):
    value = metrics.get(name)
    if value in {None, ""}:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Terminal results applied despite a container-number mismatch (flagged in
# failure_detail); every other result with a mismatch is rejected.
MISMATCH_APPLIED_EVENTS = frozenset({"failed", "cancelled"})


def _route_result(command, event, metrics, result_id, skip=None):
    """Apply one result. Returns the receipt status; raises ``ValidationError`` to reject.

    ``skip`` is the resolved ``SkipResult`` of a synthetic result (D-056 BE-1);
    it only adds the skip flags to what the normal path applies.
    """
    event_ms = _optional_int(metrics, "Event/TimeMs")
    sim_ms = _optional_int(metrics, "Sim/TimeMs")
    operation = command.assignment.operation
    if command.command_type == COMMAND_CANCEL:
        # TCL-014a: only a failed cancel is reported on the cancel's own id;
        # the cancelled command gets ``cancelled`` (HeadlessSimulator.gd `_handle_cancel`).
        logger.warning("Cancel DCMD %s reported %s: %s", command.pk, event,
                       metrics.get("Command/Result/Reason", ""))
        return CommandResultReceipt.INFORMATIONAL
    if event in INFORMATIONAL_EVENTS:
        return CommandResultReceipt.INFORMATIONAL
    expected_number = operation.order.container_number
    reported_number = str(metrics.get("Command/Result/ContainerNumber") or "")
    # QA M2: a Sparkplug null is None, not "None"; whitespace-only is empty.
    detail = str(metrics.get("Command/Result/Detail") or "").strip()
    if expected_number and reported_number and reported_number != expected_number:
        if event not in MISMATCH_APPLIED_EVENTS:
            # acknowledged / started / completed / handoff_completed / ... stay
            # strictly rejected: a success must be about the order's container.
            raise ResultRejected("container_number_mismatch")
        # TL TCL-028: a failure is still a failure. TL review N-4: so is a
        # cancel, which is terminal and never resent; rejecting it would leave
        # the command live in OES until expiry. Apply it, keep the reported
        # number (receipt raw_metrics + failure_detail) and flag the mismatch.
        logger.warning(
            "%s result %s for command %s reports container %s, order expects %s.",
            event.capitalize(), result_id, command.pk, reported_number, expected_number,
        )
        note = f"container mismatch: reported {reported_number}, expected {expected_number}"
        detail = f"{detail}; {note}" if detail else note
    if event == "handoff_completed":
        apply_handoff_completed(
            command, metrics, result_id=result_id, event_ms=event_ms, skip=skip,
        )
        return CommandResultReceipt.APPLIED
    if event == "handoff_timed_out":
        raised = apply_handoff_timed_out(command, metrics, event_ms=event_ms, sim_ms=sim_ms)
        return CommandResultReceipt.APPLIED if raised else CommandResultReceipt.INFORMATIONAL
    if event == "failed" and str(metrics.get("Command/Result/Reason") or "").strip() == NO_SHOW_REASON.value:
        # TCL-011 §8 d / S2: stall SIMULATOR_FAILURE, before the generic
        # leg_failed path and the B-2 abort.
        raised = apply_simulator_failure(command, event_ms=event_ms, sim_ms=sim_ms)
        return CommandResultReceipt.APPLIED if raised else CommandResultReceipt.INFORMATIONAL
    if event == "container_picked_up" and operation.incoming_handoffs.exists():
        # The receiver's pick is the hand-off itself; custody moves with
        # container_transferred, not with a second pick event.
        return CommandResultReceipt.INFORMATIONAL
    if event == "container_dropped" and operation.outgoing_handoffs.exists():
        raise ResultRejected("handoff_giver_drop", "A hand-off giver does not drop (Q8-R5).")
    position_id = _optional_int(metrics, "Command/Result/PositionId")
    apply_command_event(
        command.pk,
        event,
        position_id=position_id or None,
        reason=str(metrics.get("Command/Result/Reason") or ""),
        detail=detail,
        event_ms=event_ms,
        source=metrics.get("Command/Result/Source") or None,
        skip_flags=skip.flags() if skip is not None else None,
        # S6: Command/Result/QcGeometryFallback on started (invalid_command_metrics).
        qc_geometry_fallback=metrics.get("Command/Result/QcGeometryFallback"),
    )
    return CommandResultReceipt.APPLIED


class _SkipNotApplied(Exception):
    """Rolls back a ``step_skipped`` queued for a result that ended non-applied."""

    def __init__(self, status):
        super().__init__(status)
        self.status = status


def _route_skip_result(command, event, metrics, result_id, skip):
    """D-056 BE-1: apply one synthetic result (design note §2.1–§2.4, §3.2).

    ``step_skipped`` is queued first (contract order: ``step_skipped``, then
    the synthetic transfer and leg events) inside a savepoint; if the result
    then turns out informational, the savepoint is rolled back so only an
    applied result fires it (C1).
    """
    prepare_skip(command, event, metrics, skip)
    event_ms = _optional_int(metrics, "Event/TimeMs")
    if event in INFORMATIONAL_EVENTS:
        if skip.wait != WAIT_STALL:
            # W1–W4: the transfer / completion of this skip follows in the
            # same tick; the arrival stays informational and stores no skip_id.
            return CommandResultReceipt.INFORMATIONAL
        # TL 2 Dec (GD-2): a stall that snaps a drive to its lane reports only
        # the arrival, so the arrival is the skip.
        emit_step_skipped(command, skip, event_ms=event_ms)
        return CommandResultReceipt.APPLIED
    try:
        with transaction.atomic():
            emitted = emit_step_skipped(command, skip, event_ms=event_ms)
            status = _route_result(command, event, metrics, result_id, skip=skip)
            if status != CommandResultReceipt.APPLIED and emitted is not None:
                raise _SkipNotApplied(status)
    except _SkipNotApplied as exc:
        return exc.status
    return status


def _require_skip_version(session, metrics, result_id):
    """D-056 BE-0 (C6): below tcl-002.5 a result must carry no skip-only metric.

    The version is read from the result's own session (already locked), never
    from the latest NBIRTH of the site. Any skip-only metric rejects the result,
    informational ones included, so a ``Synthetic=false`` result with a
    ``SkipId`` cannot reach the skip store.
    """
    if supports_skip_results(session):
        return
    present = skip_only_metrics_in(metrics)
    if present:
        major, minor = session_version(session)
        logger.warning(
            "Result %s carries skip-only metrics %s in a tcl-%03d.%d session; rejected.",
            result_id, ", ".join(name.rsplit("/", 1)[-1] for name in present), major, minor,
        )
        raise ResultRejected(UNSUPPORTED_VERSION_REASON)


def _apply_command_result(metrics, session=None):
    """B4/B5: apply a Godot result once per ``Command/Result/Id``.

    A repeat is a no-op. A result that cannot be applied is stored as a
    ``rejected`` receipt with a reason and logged, and never rolls back the
    DDATA that carried it (telemetry and sequence tracking still apply).
    """
    if "Command/Result/Id" not in metrics:
        return None
    result_id = _uuid(metrics["Command/Result/Id"], "Command/Result/Id")
    existing = CommandResultReceipt.objects.filter(pk=result_id).first()
    if existing:
        if session is not None and existing.simulation_session_id not in {None, session.pk}:
            logger.warning("Result id %s reused across sessions; ignored.", result_id)
        return existing
    command_id = _uuid(metrics.get("Command/Result/CommandId"), "Command/Result/CommandId")
    event = str(metrics.get("Command/Result/Event", ""))
    command = EquipmentCommand.objects.select_for_update().select_related(
        "assignment__operation__order", "assignment__equipment",
    ).filter(pk=command_id).first()
    if command is None:
        logger.warning("Result %s names unknown command %s.", result_id, command_id)
        return None
    # N-2: a concurrent delivery may have stored the receipt while we waited
    # for the command row lock.
    existing = CommandResultReceipt.objects.filter(pk=result_id).first()
    if existing:
        return existing
    status = CommandResultReceipt.APPLIED
    reason = ""
    skip = None
    was_closed = command.status in TERMINAL_COMMAND_STATES
    try:
        with transaction.atomic(), source_sim_time(_optional_int(metrics, "Sim/TimeMs")):
            _require_skip_version(session or command.simulation_session, metrics, result_id)
            skip = parse_skip_result(metrics)
            if skip is None:
                status = _route_result(command, event, metrics, result_id)
            else:
                status = _route_skip_result(command, event, metrics, result_id, skip)
    except ResultRejected as exc:
        status, reason = CommandResultReceipt.REJECTED, exc.reason_code
        if exc.conflict:
            record_conflict(exc.conflict)
    except ValidationError as exc:
        status, reason = CommandResultReceipt.REJECTED, "; ".join(exc.messages)[:120]
    if status == CommandResultReceipt.REJECTED:
        logger.warning("Result %s (%s) for command %s rejected: %s",
                       result_id, event, command_id, reason)
    receipt = CommandResultReceipt.objects.create(
        result_id=result_id,
        command=command,
        simulation_session=session or command.simulation_session,
        event=event[:40],
        status=status,
        reason=reason,
        event_seq=_optional_int(metrics, "Sim/EventSeq"),
        sim_time_ms=_optional_int(metrics, "Sim/TimeMs"),
        raw_metrics=metrics,
        # C1 / N11: only an applied result stores its SkipId.
        skip_id=skip.skip_id if skip is not None and status == CommandResultReceipt.APPLIED else None,
    )
    # Slice 0 (K12): accepted receipts (applied or informational) may move the
    # CHE's Work/State; same transaction as the receipt.
    # A late informational result for a closed command (complete, failed or
    # cancelled) keeps its receipt but must not change Work/State.
    late_informational = status == CommandResultReceipt.INFORMATIONAL and was_closed
    if status != CommandResultReceipt.REJECTED and not late_informational:
        record_work_state(receipt, command, metrics, session)
    return receipt


SESSION_SCOPED_MESSAGE_TYPES = frozenset({"NDATA", "DDATA", "DBIRTH"})


def _is_stale(session, metrics):
    """B5/Q14: NDATA, DDATA and DBIRTH must carry this session's Session/Id.

    A message from another session (late replay after a restart) or one with
    no Session/Id at all is dropped (assumption A-7, aligned with Q14 in TL
    review). DDEATH carries only ``seq`` in Sparkplug and is not checked.
    """
    reported = metrics.get("Session/Id")
    if reported in {None, ""}:
        return True
    try:
        return uuid.UUID(str(reported)) != session.pk
    except ValueError:
        return True


def _advance_sim_clock(session, metrics):
    sim_ms = _optional_int(metrics, "Sim/TimeMs")
    if sim_ms is not None and sim_ms > session.last_sim_time_ms:
        session.last_sim_time_ms = sim_ms
        session.save(update_fields=["last_sim_time_ms", "updated_at"])


def _optional_positive_int(metrics, name):
    """A Sparkplug Int64 metric that must be > 0; missing or invalid is None."""
    value = _optional_int(metrics, name)
    return value if value and value > 0 else None


def _optional_bool(metrics, name):
    """A Sparkplug Boolean metric; missing or not a bool is None."""
    value = metrics.get(name)
    return value if isinstance(value, bool) else None


def _contract_version_of_nbirth(session, metrics):
    """D-056 BE-0: the raw ``Contract/Version`` to store, or raise for an unknown major.

    Runs before any session mutation. Missing or unparseable counts as
    tcl-002.4 and logs one WARNING (at NBIRTH only). An unknown major drops the
    NBIRTH with an ERROR. A rebirth that lowers the version logs an ERROR.
    """
    raw = metrics.get(CONTRACT_VERSION_METRIC)
    raw = None if raw is None else str(raw)
    parsed = parse_contract_version(raw)
    if parsed is None:
        logger.warning(
            "NBIRTH for session %s has a missing or unparseable %s (%r); "
            "treating the session as tcl-002.4.",
            session.pk, CONTRACT_VERSION_METRIC, raw,
        )
    elif parsed[0] not in SUPPORTED_MAJORS:
        logger.error(
            "NBIRTH for session %s refused: unsupported contract major version %r.",
            session.pk, raw,
        )
        raise ValidationError(f"Unsupported {CONTRACT_VERSION_METRIC} major version.")
    previous = effective_version(session.contract_version)
    current = effective_version(raw)
    if current < previous:
        logger.error(
            "NBIRTH for session %s lowers the contract version from tcl-%03d.%d to "
            "tcl-%03d.%d; skip results already acked in this session will now be rejected.",
            session.pk, *previous, *current,
        )
    limit = SimulationSession._meta.get_field("contract_version").max_length
    return raw[:limit] if raw is not None else None


def _handle_nbirth(session, document, metrics):
    _require_session_identity(session, metrics)
    if "bdSeq" not in metrics:
        raise ValidationError("NBIRTH requires bdSeq.")
    contract_version = _contract_version_of_nbirth(session, metrics)
    _track_sequence(session, document.get("seq"), reset=True)
    now = timezone.now()
    session.sparkplug_bdseq = int(metrics["bdSeq"])
    session.contract_version = contract_version
    session.node_connected = True
    session.actual_state = SimulationSession.RUNNING
    session.started_at = session.started_at or now
    session.heartbeat_at = now
    session.last_node_birth_at = now
    session.failure_reason = ""
    # D-014 tie-break seed and the Event/TimeMs origin (contract §2.1, NBIRTH only).
    seed = _optional_int(metrics, "Sim/Seed")
    if seed is not None:
        session.seed = seed
    start_epoch = _optional_int(metrics, "Sim/StartEpochMs")
    if start_epoch is not None:
        session.start_epoch_ms = start_epoch
    command_ttl_s = _optional_int(metrics, "Sim/Timing/CommandTtlS")
    session.command_ttl_s = command_ttl_s if command_ttl_s and command_ttl_s > 0 else None
    # TCL-034 / TCL-011 §6.1: persist every no-show and stall param Godot ran with.
    session.tt_no_show_timeout_s = _optional_positive_int(metrics, "Sim/Timing/TtNoShowTimeoutS")
    session.qc_no_show_timeout_s = _optional_positive_int(metrics, "Sim/Timing/QcNoShowTimeoutS")
    session.rtg_no_show_timeout_s = _optional_positive_int(metrics, "Sim/Timing/RtgNoShowTimeoutS")
    session.leg_stall_timeout_s = _optional_positive_int(metrics, "Sim/Timing/LegStallTimeoutS")
    profile = str(metrics.get("Sim/Timing/Profile") or "").strip()
    # models.SimulationSession.timing_profile max_length=32; Postgres enforces it.
    limit = SimulationSession._meta.get_field("timing_profile").max_length
    if len(profile) > limit:
        logger.warning(
            "Sim/Timing/Profile %r exceeds %s characters; truncated.", profile, limit,
        )
        profile = profile[:limit]
    session.timing_profile = profile or None
    # TCL-034e / D-053: the no-show timeout switch (NULL = not reported = on).
    session.no_show_timeout_enabled = _optional_bool(metrics, "Sim/Timing/NoShowTimeoutEnabled")
    session.save()
    # POL-13 / F2: the session is RUNNING; with auto mode on, dispatch what the
    # machines allow (machines born later start their own sweep).
    from execution.services.auto_dispatch import schedule_auto_dispatch

    schedule_auto_dispatch(session.site_id)
    # TL review B-2: hand-offs left pending by an abandoned earlier session of
    # this site are closed, so they never lock a CHE out of this run.
    close_session_handoffs(
        SimulationSession.objects.filter(site=session.site).exclude(pk=session.pk),
        reason="SESSION_ABANDONED",
    )
    # D-014/D-016 (TL review B-1): idle time is per session. CHE rows are reused
    # across sessions of a site, so a CHE first bound to this session restarts
    # idle at Sim/StartEpochMs (None when unknown; DBIRTH seeds it then). A
    # rebirth of the same session keeps the idle times it already has.
    EquipmentState.objects.filter(site=session.site).exclude(
        simulation_session=session,
    ).update(idle_since_event_ms=session.start_epoch_ms)
    EquipmentState.objects.filter(site=session.site).update(
        simulation_session=session,
        device_connected=False,
        data_valid=False,
    )
    # Slice 0 (K12): every CHE of the site restarts idle at NBIRTH.
    reset_work_states(session.site)
    return session


def _handle_ndeath(session, metrics):
    if "bdSeq" not in metrics or int(metrics["bdSeq"]) != session.sparkplug_bdseq:
        raise ValidationError("NDEATH bdSeq does not match the current node birth.")
    now = timezone.now()
    session.node_connected = False
    session.last_node_death_at = now
    session.heartbeat_at = now
    if session.desired_state == SimulationSession.STOPPED_DESIRED:
        session.actual_state = SimulationSession.STOPPED
        session.stopped_at = now
        close_session_handoffs(session, reason="SESSION_STOPPED")
    else:
        session.actual_state = SimulationSession.STARTING
        session.failure_reason = "Sparkplug Edge Node is offline; awaiting a new NBIRTH."
    session.save()
    EquipmentState.objects.filter(simulation_session=session).update(
        device_connected=False,
        data_valid=False,
        working=False,
        is_dispatched=False,
        is_available=False,
        last_death_at=now,
    )
    return session


@transaction.atomic
def process_sparkplug_message(topic, raw_payload):
    topic_parts = parse_topic(topic)
    document = decode_payload(raw_payload)
    metrics = metrics_by_name(document)
    session = _active_session(topic_parts)
    message_type = topic_parts["message_type"]

    if message_type == "NBIRTH":
        return _handle_nbirth(session, document, metrics)
    if message_type == "NDEATH":
        return _handle_ndeath(session, metrics)
    if not session.node_connected:
        raise ValidationError("Device data is invalid until a matching NBIRTH is received.")

    # TL review S-4: drop a stale message before it can touch seq tracking,
    # heartbeat or any CHE state, DBIRTH included.
    if message_type in SESSION_SCOPED_MESSAGE_TYPES and _is_stale(session, metrics):
        session.stale_message_count += 1
        session.save(update_fields=["stale_message_count", "updated_at"])
        logger.warning("Dropped %s without this session's Session/Id on %s.", message_type, topic)
        return session
    _track_sequence(session, document.get("seq"))
    session.heartbeat_at = timezone.now()
    session.save(update_fields=[
        "sparkplug_last_sequence", "sequence_gap_count", "heartbeat_at", "updated_at",
    ])
    _advance_sim_clock(session, metrics)
    if message_type == "NDATA":
        return _apply_command_result(metrics, session) or session

    device_id = topic_parts["device_id"]
    equipment = _equipment_for_device(
        session,
        device_id,
        metrics if message_type == "DBIRTH" else None,
    )
    if message_type == "DDEATH":
        now = timezone.now()
        equipment.device_connected = False
        equipment.data_valid = False
        equipment.working = False
        equipment.is_dispatched = False
        equipment.is_available = False
        equipment.last_death_at = now
        equipment.last_seen_at = now
        equipment.save(update_fields=[
            "device_connected", "data_valid", "working", "is_dispatched",
            "is_available", "last_death_at", "last_seen_at",
        ])
        return equipment
    if message_type == "DBIRTH":
        equipment.sparkplug_device_id = device_id
        equipment.save(update_fields=["sparkplug_device_id"])
    result = _apply_device_metrics(
        equipment,
        session,
        metrics,
        document["seq"],
        birth=message_type == "DBIRTH",
    )
    _apply_command_result(metrics, session)
    return result
