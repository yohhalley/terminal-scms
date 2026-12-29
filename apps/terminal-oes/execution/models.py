import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class InboxEvent(models.Model):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"
    STATUS_CHOICES = [
        (PENDING, "Pending"),
        (PROCESSED, "Processed"),
        (FAILED, "Failed"),
    ]

    event_id = models.UUIDField(primary_key=True)
    topic = models.CharField(max_length=300)
    schema = models.CharField(max_length=100)
    payload = models.JSONField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PENDING)
    error = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["received_at"]


class EnterpriseProjection(models.Model):
    source_id = models.UUIDField(unique=True)
    code = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    source_payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class SiteProjection(models.Model):
    DRAFT = "draft"
    SYNCING = "syncing"
    READY = "ready"
    ERROR = "error"
    ARCHIVED = "archived"
    STATUS_CHOICES = [
        (DRAFT, "Draft"),
        (SYNCING, "Synchronizing"),
        (READY, "Ready"),
        (ERROR, "Error"),
        (ARCHIVED, "Archived"),
    ]

    source_id = models.UUIDField(unique=True)
    enterprise = models.ForeignKey(
        EnterpriseProjection, related_name="sites", on_delete=models.CASCADE,
    )
    source_location_id = models.PositiveBigIntegerField(db_index=True)
    code = models.SlugField(max_length=80)
    name = models.CharField(max_length=120)
    lifecycle_status = models.CharField(max_length=12, default="draft")
    projection_status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=DRAFT,
    )
    source_revision = models.PositiveIntegerField(default=0)
    snapshot_schema = models.CharField(max_length=100, blank=True)
    snapshot_checksum = models.CharField(max_length=64, blank=True)
    snapshot_path = models.CharField(max_length=300, blank=True)
    snapshot_payload = models.JSONField(default=dict)
    simulation_enabled = models.BooleanField(default=True)
    # POL-13 / D-101: OES auto-dispatch ("Run scenario") for this Site. Off by
    # default so manual steps and the s1-slice stay as they are. Kept on the
    # Site (not the session) so it survives a simulator restart; Site sync
    # never writes it, and ``scenario_reset`` wipes the row, so a reset turns
    # auto mode off again.
    auto_dispatch_enabled = models.BooleanField(default=False)
    last_reconciled_at = models.DateTimeField(blank=True, null=True)
    last_error = models.TextField(blank=True)
    source_payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["enterprise__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["enterprise", "code"], name="unique_projected_site_code",
            ),
        ]

    @property
    def is_ready(self):
        return self.projection_status == self.READY

    def __str__(self):
        return f"{self.enterprise.code}/{self.code}"


class SimulationSession(models.Model):
    RUNNING_DESIRED = "running"
    STOPPED_DESIRED = "stopped"
    DESIRED_STATE_CHOICES = [
        (RUNNING_DESIRED, "Running"),
        (STOPPED_DESIRED, "Stopped"),
    ]

    PENDING = "pending"
    CLAIMED = "claimed"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"
    ACTUAL_STATE_CHOICES = [
        (PENDING, "Pending"),
        (CLAIMED, "Claimed"),
        (STARTING, "Starting"),
        (RUNNING, "Running"),
        (STOPPING, "Stopping"),
        (STOPPED, "Stopped"),
        (FAILED, "Failed"),
    ]
    ACTIVE_STATES = [PENDING, CLAIMED, STARTING, RUNNING, STOPPING]

    RUNNER_UNCLAIMED = "unclaimed"
    RUNNER_CLAIMED = "claimed"
    RUNNER_STARTING = "starting"
    RUNNER_RUNNING = "running"
    RUNNER_STOPPED = "stopped"
    RUNNER_FAILED = "failed"
    RUNNER_STATUS_CHOICES = [
        (RUNNER_UNCLAIMED, "Unclaimed"),
        (RUNNER_CLAIMED, "Claimed"),
        (RUNNER_STARTING, "Starting"),
        (RUNNER_RUNNING, "Running"),
        (RUNNER_STOPPED, "Stopped"),
        (RUNNER_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site = models.ForeignKey(
        SiteProjection, related_name="simulation_sessions", on_delete=models.PROTECT,
    )
    configuration_revision = models.PositiveIntegerField()
    configuration_checksum = models.CharField(max_length=64)
    bootstrap_payload = models.JSONField(default=dict)
    desired_state = models.CharField(
        max_length=12, choices=DESIRED_STATE_CHOICES, default=RUNNING_DESIRED,
    )
    actual_state = models.CharField(
        max_length=12, choices=ACTUAL_STATE_CHOICES, default=PENDING,
    )
    simulator_version = models.CharField(max_length=80, default="local")
    time_scale = models.FloatField(
        default=1.0, validators=[MinValueValidator(0.01), MaxValueValidator(100.0)],
    )
    sparkplug_group_id = models.CharField(max_length=120)
    sparkplug_node_id = models.CharField(max_length=160)
    runner_identity = models.CharField(max_length=160, blank=True)
    runner_status = models.CharField(
        max_length=12, choices=RUNNER_STATUS_CHOICES, default=RUNNER_UNCLAIMED,
    )
    token_hash = models.CharField(max_length=64, blank=True)
    token_expires_at = models.DateTimeField(blank=True, null=True)
    claimed_at = models.DateTimeField(blank=True, null=True)
    started_at = models.DateTimeField(blank=True, null=True)
    stopped_at = models.DateTimeField(blank=True, null=True)
    heartbeat_at = models.DateTimeField(blank=True, null=True)
    node_connected = models.BooleanField(default=False)
    sparkplug_bdseq = models.PositiveBigIntegerField(blank=True, null=True)
    sparkplug_last_sequence = models.PositiveSmallIntegerField(blank=True, null=True)
    sequence_gap_count = models.PositiveIntegerField(default=0)
    # TCL-003a/TCL-028: run identity from NBIRTH (D-014 tie-break, contract §2.1, R4.4).
    seed = models.BigIntegerField(blank=True, null=True)
    start_epoch_ms = models.BigIntegerField(blank=True, null=True)
    # Highest Sim/TimeMs seen on any NDATA/DDATA (results and periodic telemetry);
    # anchor for sim-time command expiry.
    last_sim_time_ms = models.BigIntegerField(default=0)
    # Sim/Timing/CommandTtlS from NBIRTH (env SIMULATOR_COMMAND_TTL_S on the simulator).
    command_ttl_s = models.PositiveIntegerField(blank=True, null=True)
    # Sim/Timing/* from NBIRTH (Godot owns the timing, T-006 / TCL-034).
    tt_no_show_timeout_s = models.PositiveIntegerField(blank=True, null=True)
    qc_no_show_timeout_s = models.PositiveIntegerField(blank=True, null=True)
    rtg_no_show_timeout_s = models.PositiveIntegerField(blank=True, null=True)
    leg_stall_timeout_s = models.PositiveIntegerField(blank=True, null=True)
    timing_profile = models.CharField(max_length=32, blank=True, null=True)
    # TCL-034e / D-053: Sim/Timing/NoShowTimeoutEnabled from NBIRTH (env
    # SIMULATOR_NO_SHOW_TIMEOUT_ENABLED on the simulator). NULL = not reported,
    # read as on (the default). The *_no_show_timeout_s values above are stored
    # as reported either way; they are not marked inactive when this is False.
    no_show_timeout_enabled = models.BooleanField(blank=True, null=True)
    # D-056 BE-0: raw NBIRTH Contract/Version, parsed on read (services/contract_version.py).
    # NULL = not reported (and every row from before this field): counts as tcl-002.4.
    contract_version = models.CharField(max_length=32, blank=True, null=True)
    stale_message_count = models.PositiveIntegerField(default=0)
    last_node_birth_at = models.DateTimeField(blank=True, null=True)
    last_node_death_at = models.DateTimeField(blank=True, null=True)
    failure_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["site"],
                condition=models.Q(
                    actual_state__in=["pending", "claimed", "starting", "running", "stopping"],
                ),
                name="one_active_simulation_per_site",
            ),
        ]

    @property
    def is_active(self):
        return self.actual_state in self.ACTIVE_STATES

    def __str__(self):
        return f"{self.site} simulation {self.pk} ({self.actual_state})"


class CarrierVisitProjection(models.Model):
    """D-127: the latest MiniTOS status of a carrier visit, from
    ``scms.visit.status_changed.v1`` (the highest aggregate revision wins).

    OES has no visits of its own; dispatch reads this to refuse a released work
    instruction whose vessel visit (``data.order.carrier_visit_ids`` of the
    released event) is no longer In Operation.
    """

    # MiniTOS CarrierVisit status values (stored values, not display labels).
    IN_OPERATION = "InOperation"
    COMPLETE = "Complete"
    DEPARTED = "Departed"
    CLOSED_STATUSES = (COMPLETE, DEPARTED)

    site = models.ForeignKey(
        SiteProjection, related_name="carrier_visits", on_delete=models.CASCADE,
    )
    source_visit_id = models.PositiveBigIntegerField()
    status = models.CharField(max_length=20)
    revision = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["site", "source_visit_id"], name="unique_carrier_visit_per_site",
            ),
        ]

    @property
    def is_closed(self):
        return self.status in self.CLOSED_STATUSES

    def __str__(self):
        return f"Carrier visit {self.source_visit_id} at {self.site.code}: {self.status}"


class ExecutionOrder(models.Model):
    DRAFT = "draft"
    PLANNED = "planned"
    RELEASED = "released"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (DRAFT, "Draft"),
        (PLANNED, "Planned"),
        (RELEASED, "Released"),
        (IN_PROGRESS, "In progress"),
        (COMPLETE, "Complete"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]

    tos_order_id = models.PositiveBigIntegerField()
    site = models.ForeignKey(
        SiteProjection, related_name="orders", on_delete=models.PROTECT,
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=RELEASED)
    priority = models.PositiveSmallIntegerField(
        default=100,
        validators=[MinValueValidator(1), MaxValueValidator(999)],
    )
    container_visit_id = models.PositiveBigIntegerField(blank=True, null=True)
    container_number = models.CharField(max_length=11, blank=True)
    from_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    to_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    released_at = models.DateTimeField()
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    failure_reason = models.TextField(blank=True)
    # TCL-028/§3.2c: Godot Command/Result/Detail next to the failure code.
    failure_detail = models.TextField(blank=True)
    source_payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["priority", "released_at", "tos_order_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["site", "tos_order_id"], name="unique_order_per_site",
            ),
        ]

    def __str__(self):
        return f"TOS order {self.tos_order_id} at {self.site.code}"


class ExecutionOperation(models.Model):
    MOVE = "move"
    HANDLE = "handle"
    HANDOFF = "handoff"
    WAIT = "wait"
    KIND_CHOICES = [
        (MOVE, "Move"),
        (HANDLE, "Handle"),
        (HANDOFF, "Handoff"),
        (WAIT, "Wait"),
    ]
    PLANNED = "planned"
    DISPATCHED = "dispatched"
    WORKING = "working"
    COMPLETE = "complete"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (PLANNED, "Planned"),
        (DISPATCHED, "Dispatched"),
        (WORKING, "Working"),
        (COMPLETE, "Complete"),
        (FAILED, "Failed"),
        (BLOCKED, "Blocked"),
        (CANCELLED, "Cancelled"),
    ]

    order = models.ForeignKey(
        ExecutionOrder, related_name="operations", on_delete=models.CASCADE,
    )
    tos_leg_id = models.PositiveBigIntegerField()
    sequence = models.PositiveIntegerField()
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=MOVE)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PLANNED)
    required_equipment_type_id = models.PositiveBigIntegerField(blank=True, null=True)
    required_movement_mode = models.CharField(max_length=30, blank=True)
    source_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    destination_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    source_inventory_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    destination_inventory_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    source_latitude = models.FloatField(blank=True, null=True)
    source_longitude = models.FloatField(blank=True, null=True)
    destination_latitude = models.FloatField(blank=True, null=True)
    destination_longitude = models.FloatField(blank=True, null=True)
    planned_start = models.DateTimeField(blank=True, null=True)
    planned_end = models.DateTimeField(blank=True, null=True)
    actual_start = models.DateTimeField(blank=True, null=True)
    actual_end = models.DateTimeField(blank=True, null=True)
    failure_reason = models.TextField(blank=True)
    # TCL-028/§3.2c: Godot Command/Result/Detail next to the failure code.
    failure_detail = models.TextField(blank=True)
    # D-056 BE-1: the SkippedStep a simulator skip ended on this leg (closed
    # list in execution.services.skips.SKIPPED_STEPS); blank when none. The
    # operation still completes normally.
    skipped_step = models.CharField(max_length=32, blank=True, default="")
    source_payload = models.JSONField(default=dict)

    class Meta:
        ordering = ["order_id", "sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "sequence"], name="unique_operation_sequence_per_order",
            ),
            models.UniqueConstraint(
                fields=["order", "tos_leg_id"], name="unique_tos_leg_per_order",
            ),
        ]

    def __str__(self):
        return f"Order {self.order.tos_order_id} operation {self.sequence}"


class EquipmentState(models.Model):
    SIMULATOR = "simulator"
    MANUAL = "manual"
    IMPORT = "import"
    SOURCE_CHOICES = [
        (SIMULATOR, "Simulator"),
        (MANUAL, "Manual override"),
        (IMPORT, "Imported state"),
    ]

    site = models.ForeignKey(
        SiteProjection, related_name="equipment", on_delete=models.PROTECT,
    )
    tos_che_id = models.PositiveBigIntegerField()
    name = models.CharField(max_length=80)
    equipment_type_id = models.PositiveBigIntegerField(blank=True, null=True)
    equipment_type_code = models.CharField(max_length=30, blank=True)
    powered_on = models.BooleanField(default=False)
    working = models.BooleanField(default=False)
    is_available = models.BooleanField(default=False)
    is_dispatched = models.BooleanField(default=False)
    is_in_maintenance = models.BooleanField(default=False)
    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    rotation = models.FloatField(default=0.0)
    fuel_level = models.FloatField(blank=True, null=True)
    energy_level = models.FloatField(blank=True, null=True)
    speed_mps = models.FloatField(blank=True, null=True)
    state_source = models.CharField(
        max_length=12,
        choices=SOURCE_CHOICES,
        default=SIMULATOR,
    )
    manual_override_at = models.DateTimeField(blank=True, null=True)
    manual_override_by = models.CharField(max_length=150, blank=True)
    source_timestamp = models.DateTimeField(blank=True, null=True)
    last_seen_at = models.DateTimeField()
    simulation_session = models.ForeignKey(
        SimulationSession,
        related_name="equipment_states",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
    )
    sparkplug_device_id = models.CharField(max_length=160, blank=True)
    device_connected = models.BooleanField(default=False)
    data_valid = models.BooleanField(default=False)
    sparkplug_last_sequence = models.PositiveSmallIntegerField(blank=True, null=True)
    sparkplug_bdseq = models.PositiveBigIntegerField(blank=True, null=True)
    last_birth_at = models.DateTimeField(blank=True, null=True)
    last_death_at = models.DateTimeField(blank=True, null=True)
    raw_state = models.JSONField(default=dict)
    # D-014/T-007: Event/TimeMs (sim-based epoch ms) at which the CHE last became free of orders.
    idle_since_event_ms = models.BigIntegerField(blank=True, null=True)
    # Slice 0 (K12): last Godot ``Work/State`` reported for this CHE (``idle`` at
    # NBIRTH). Used to emit ``scms.equipment.state_changed.v1`` only on a change.
    work_state = models.CharField(max_length=40, default="idle")

    class Meta:
        ordering = ["site_id", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["site", "tos_che_id"], name="unique_equipment_per_site",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.site.code})"


class DispatchAssignment(models.Model):
    ASSIGNED = "assigned"
    ACCEPTED = "accepted"
    EXECUTING = "executing"
    COMPLETE = "complete"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (ASSIGNED, "Assigned"),
        (ACCEPTED, "Accepted"),
        (EXECUTING, "Executing"),
        (COMPLETE, "Complete"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]

    operation = models.OneToOneField(
        ExecutionOperation, related_name="assignment", on_delete=models.CASCADE,
    )
    equipment = models.ForeignKey(
        EquipmentState, related_name="assignments", on_delete=models.RESTRICT,
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=ASSIGNED)
    assigned_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(blank=True, null=True)
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    failure_reason = models.TextField(blank=True)
    # TCL-028/§3.2c: Godot Command/Result/Detail next to the failure code.
    failure_detail = models.TextField(blank=True)


class EquipmentCommand(models.Model):
    PENDING = "pending"
    PUBLISHED = "published"
    ACKNOWLEDGED = "acknowledged"
    COMPLETE = "complete"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (PENDING, "Pending"),
        (PUBLISHED, "Published"),
        (ACKNOWLEDGED, "Acknowledged"),
        (COMPLETE, "Complete"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    ]

    command_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.ForeignKey(
        DispatchAssignment, related_name="commands", on_delete=models.CASCADE,
    )
    simulation_session = models.ForeignKey(
        SimulationSession,
        related_name="commands",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
    )
    command_type = models.CharField(max_length=50)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=PENDING)
    topic = models.CharField(max_length=300)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(blank=True, null=True)
    # TCL-028: Command/ExpiresAtMs on the Sim/TimeMs clock (deterministic on rerun).
    expires_at_sim_ms = models.BigIntegerField(blank=True, null=True)
    published_at = models.DateTimeField(blank=True, null=True)
    acknowledged_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)


class OutboxEvent(models.Model):
    event_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    topic = models.CharField(max_length=300)
    schema = models.CharField(max_length=100)
    payload = models.JSONField()
    payload_bytes = models.BinaryField(blank=True, null=True)
    qos = models.PositiveSmallIntegerField(default=1)
    retain = models.BooleanField(default=False)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["created_at"]



class ScenarioResetEpoch(models.Model):
    """QA M2: the reset epoch (generation marker) of the current scenario run.

    ``make scenario-reset`` writes the same opaque value here and in MiniTOS.
    OES stamps it into every ``scms.execution.event.v1`` envelope as
    ``reset_epoch`` and ignores MiniTOS envelopes (site.created,
    configuration.published, order.released) from any other epoch. No row means
    no fence (normal operation, or a reset without ``--reset-epoch``).
    """

    epoch = models.CharField(max_length=64)
    scenario = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.scenario or 'scenario'} reset epoch {self.epoch}"

class CommandResultReceipt(models.Model):
    APPLIED = "applied"
    INFORMATIONAL = "informational"
    REJECTED = "rejected"
    STATUS_CHOICES = [
        (APPLIED, "Applied"),
        (INFORMATIONAL, "Informational"),
        (REJECTED, "Rejected"),
    ]

    result_id = models.UUIDField(primary_key=True, editable=False)
    command = models.ForeignKey(
        EquipmentCommand, related_name="result_receipts", on_delete=models.CASCADE,
    )
    simulation_session = models.ForeignKey(
        SimulationSession,
        related_name="result_receipts",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
    )
    event = models.CharField(max_length=40)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=APPLIED)
    reason = models.CharField(max_length=120, blank=True)
    event_seq = models.BigIntegerField(blank=True, null=True)
    sim_time_ms = models.BigIntegerField(blank=True, null=True)
    raw_metrics = models.JSONField(default=dict)
    # D-056 BE-1 (§3.2, Archer C1): the SkipId of an *applied* skip result.
    # Rejected and informational receipts never store it, so they cannot block
    # or fire ``step_skipped``. Many results share one skip: not unique.
    skip_id = models.UUIDField(blank=True, null=True, db_index=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["received_at"]


class HandoffExceptionReason(models.TextChoices):
    """D-017: why a hand-off ended by exception. Extend by adding members.

    ``Handoff.exception_reason`` also stores the B-2 cancel reasons
    (LEG_FAILED, SESSION_STOPPED, ...) for ``cancelled`` hand-offs, so the
    field itself carries no ``choices``.
    """

    SIMULATOR_FAILURE = "SIMULATOR_FAILURE", "Simulator failure"


class Handoff(models.Model):
    """One CHE-to-CHE container transfer (T-006, contract rev 6 Q18/Q21).

    OES is the single writer. The giver and receiver both report
    ``handoff_completed``; the first valid report transfers custody, repeats
    are idempotent and contradicting reports are flagged, never re-applied.

    D-056 BE-1 (exception on transferred): a hand-off closed by a simulator
    skip ends ``transferred`` with ``synthetic=True`` and still carries
    ``exception_reason=SIMULATOR_FAILURE`` and the E8 ``exception_detail``
    ("no TT within 300 s", "no progress on QC01 within 600 s"). So
    ``exception_reason`` is not only set on ``exception`` / ``cancelled``
    hand-offs; read ``status`` first. The tcl-002.4 path (``exception``) is
    unchanged until BE-4.
    """

    PENDING = "pending"
    TRANSFERRED = "transferred"
    EXCEPTION = "exception"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (PENDING, "Pending"),
        (TRANSFERRED, "Transferred"),
        (EXCEPTION, "Exception"),
        (CANCELLED, "Cancelled"),
    ]
    ACTIVE_STATES = [PENDING]
    ExceptionReason = HandoffExceptionReason

    GIVER = "giver"
    RECEIVER = "receiver"

    handoff_id = models.UUIDField(primary_key=True, editable=False)
    simulation_session = models.ForeignKey(
        SimulationSession, related_name="handoffs", on_delete=models.PROTECT,
    )
    order = models.ForeignKey(ExecutionOrder, related_name="handoffs", on_delete=models.CASCADE)
    giver_operation = models.ForeignKey(
        ExecutionOperation, related_name="outgoing_handoffs", on_delete=models.CASCADE,
    )
    receiver_operation = models.ForeignKey(
        ExecutionOperation, related_name="incoming_handoffs", on_delete=models.CASCADE,
    )
    giver_equipment = models.ForeignKey(
        EquipmentState, related_name="given_handoffs", on_delete=models.RESTRICT,
    )
    receiver_equipment = models.ForeignKey(
        EquipmentState, related_name="received_handoffs", on_delete=models.RESTRICT,
    )
    container_visit_id = models.PositiveBigIntegerField(blank=True, null=True)
    container_number = models.CharField(max_length=11, blank=True)
    transfer_position_id = models.PositiveBigIntegerField(blank=True, null=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PENDING)
    giver_result_id = models.UUIDField(blank=True, null=True)
    receiver_result_id = models.UUIDField(blank=True, null=True)
    transferred_event_ms = models.BigIntegerField(blank=True, null=True)
    exception_event_ms = models.BigIntegerField(blank=True, null=True)
    exception_reason = models.CharField(max_length=40, blank=True)
    exception_detail = models.CharField(max_length=200, blank=True)
    # D-056 BE-1: custody moved by a simulator skip (Godot ``Synthetic=true``).
    synthetic = models.BooleanField(default=False)
    # Latched when the RTG starts transferring for this hand-off; never cleared
    # during that leg, even if later telemetry reports an earlier phase.
    rtg_transfer_started = models.BooleanField(default=False)
    conflict_count = models.PositiveIntegerField(default=0)
    last_conflict = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["giver_operation", "receiver_operation"],
                name="one_handoff_per_operation_pair",
            ),
        ]

    def __str__(self):
        return f"Handoff {self.handoff_id} ({self.status})"


class EquipmentSpreaderSample(models.Model):
    """Live QC/RTG spreader side-profile: one retained spreader telemetry sample.

    Written on QC/RTG Sparkplug DBIRTH/DDATA ingest; kept for about 120 s of sim
    time and at most 300 rows per crane. Wiped by scenario_reset with the other
    execution tables (and with its EquipmentState by CASCADE).
    """

    equipment = models.ForeignKey(
        EquipmentState, related_name="spreader_samples", on_delete=models.CASCADE,
    )
    # PR #194 M-1: CHE rows are reused across a site's sessions, so each sample
    # keeps the session that ingested it; reads only serve the current session.
    simulation_session = models.ForeignKey(
        SimulationSession, related_name="spreader_samples", on_delete=models.CASCADE,
        blank=True, null=True,
    )
    sim_time_ms = models.BigIntegerField()
    hoist_height_m = models.FloatField(blank=True, null=True)
    trolley_offset_m = models.FloatField(blank=True, null=True)
    twistlock_locked = models.BooleanField(default=False)
    phase = models.CharField(max_length=40, blank=True)
    edge = models.BooleanField(default=False)
    received_at = models.DateTimeField()

    class Meta:
        ordering = ["sim_time_ms", "id"]
        indexes = [
            models.Index(
                fields=["equipment", "sim_time_ms"], name="spreader_sample_equip_sim",
            ),
        ]

    def __str__(self):
        return f"{self.equipment_id} spreader @ {self.sim_time_ms} ms"
