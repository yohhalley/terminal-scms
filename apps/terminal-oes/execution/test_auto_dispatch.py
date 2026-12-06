"""POL-13 / D-101: OES auto-dispatch ("Run scenario").

Follows ``Design/POL-13-sim-check.md`` §5: CHEs are only reused after a
terminal result, every DCMD has a fresh Command/Id and every transfer a fresh
HandoffId, a deferred H2 is retried when RTG01 completes, premature DCMDs are
labelled "dispatch rejected: equipment not ready", and no AUTO key ever
reaches the simulator launch environment.

Each Godot-shaped result runs in ``captureOnCommitCallbacks(execute=True)`` so
the ``transaction.on_commit`` sweep runs after that result, as it does after
each committed DDATA in the MQTT consumer.
"""

import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
    SimulationSession,
    SiteProjection,
)
from .serializers import ExecutionOperationSerializer, ExecutionOrderSerializer
from .services.auto_dispatch import (
    AUTO_DISPATCH_DISABLED,
    auto_dispatch_sweep,
    run_scheduled_sweep,
)
from .services.dispatch import (
    DISPATCH_NO_EQUIPMENT,
    DISPATCH_NO_SIMULATION,
    DISPATCH_REJECTED_NOT_READY_LABEL,
    DISPATCH_WAITING_FOR_HANDOFF,
    FAILURE_CATEGORY_DISPATCH_REJECTED,
    FAILURE_CATEGORY_EQUIPMENT,
    derived_id,
    dispatch_next_operation,
    failure_category,
    failure_label,
)
from .services.ingestion import ingest_released_order
from .services.skips import expected_skip_id
from .services.sparkplug_runtime import _apply_command_result, process_sparkplug_message
from .sparkplug import encode_payload
from .test_handoffs import CONTAINER, QC_TYPE, START_EPOCH_MS, RESULT_NS, RTG_TYPE, TT_TYPE, HandoffTestBase

SECOND_CONTAINER = "QZXU7654321"
URL_NAME = "equipment-auto-dispatch"


class AutoDispatchTestBase(HandoffTestBase):
    """Two released boxes, QC01, TT01, TT02 and RTG01 (the POL-13 sim-check run)."""

    def release_box(self, order_id, container, slot, inventory_position):
        legs = [
            {"id": order_id * 100 + 1, "sequence": 1, "equipment_type": QC_TYPE,
             "start_position": 5, "end_position": 6},
            {"id": order_id * 100 + 2, "sequence": 2, "equipment_type": TT_TYPE,
             "start_position": 6, "end_position": 7,
             "source_latitude": 17.94, "source_longitude": -102.15,
             "destination_latitude": 17.941, "destination_longitude": -102.149},
            {"id": order_id * 100 + 3, "sequence": 3, "equipment_type": RTG_TYPE,
             "start_position": 7, "end_position": slot,
             "destination_inventory_position_id": inventory_position,
             "destination_latitude": 17.9408, "destination_longitude": -102.1494},
        ]
        for leg in legs:
            leg.update({"leg_kind": "move", "status": "planned", "movement_mode": "road"})
        return ingest_released_order(
            f"scms/v2/enterprise-a/site-a/tos/orders/{order_id}/released",
            {
                "schema": "scms.order.released.v1",
                "event_id": str(uuid.uuid5(RESULT_NS, f"release:{order_id}")),
                "occurred_at": timezone.now().isoformat(),
                "enterprise": {"id": str(self.enterprise.source_id), "code": "enterprise-a",
                               "name": "Enterprise A"},
                "site": {"id": str(self.site.source_id), "code": "site-a", "name": "Site A",
                         "source_location_id": 1},
                "terminal": {"id": 1, "code": "site-a"},
                "data": {
                    "order": {"id": order_id, "status": "released", "priority": 20,
                              "container_number": order_id + 60,
                              "container_unit_number": container,
                              "released_at": timezone.now().isoformat()},
                    "legs": legs,
                },
            },
        )

    def setUp(self):
        super().setUp()
        self.box1 = self.order  # tos order 41, CONTAINER
        self.box2 = self.release_box(42, SECOND_CONTAINER, 13, 113)
        self.user = User.objects.create_user(username="pol13-oes", password="test-password")
        self.client.force_login(self.user)
        self.url = reverse(URL_NAME)

    def enable(self, enabled=True, **extra):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url, json.dumps({"site_id": self.site.pk, "enabled": enabled, **extra}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def committed(self, command, event, sim_ms, **extra):
        """Apply one result and run its after-commit sweep, like the MQTT consumer."""
        with self.captureOnCommitCallbacks(execute=True):
            receipt = self.result(command, event, sim_ms, **extra)
        self.assertNotEqual(receipt.status, "rejected", (event, receipt.reason))
        return receipt

    def op(self, order, sequence):
        return ExecutionOperation.objects.get(order=order, sequence=sequence)

    def leg_command(self, order, sequence):
        """The latest leg DCMD of the operation (a retry adds a new one)."""
        return EquipmentCommand.objects.filter(
            assignment__operation__order=order, assignment__operation__sequence=sequence,
        ).exclude(command_type__in=["assign_handoff", "cancel"]).order_by("created_at").last()

    def assign_command(self, order):
        return EquipmentCommand.objects.filter(
            assignment__operation__order=order, command_type="assign_handoff",
        ).order_by("created_at").last()

    def counts(self):
        return (
            Handoff.objects.count(),
            EquipmentCommand.objects.count(),
            ExecutionOperation.objects.filter(assignment__isnull=False).count(),
        )


class AutoDispatchTwoTruckFlowTests(AutoDispatchTestBase):
    def test_two_box_two_truck_run_follows_the_sim_check(self):
        # Auto mode off by default: released orders are not dispatched.
        self.assertFalse(SiteProjection.objects.get(pk=self.site.pk).auto_dispatch_enabled)
        self.assertEqual(EquipmentCommand.objects.count(), 0)

        # 1. Switch on -> Box 1 H1 (QC01 + one TT). Box 2 waits for QC01.
        body = self.enable()
        self.assertTrue(body["auto_dispatch_enabled"])
        self.assertEqual(body["dispatched_count"], 1)
        self.assertEqual(body["dispatched_order_ids"], [self.box1.pk])
        self.assertEqual(body["dispatched_tos_order_ids"], [41])
        self.assertIsNone(body["sweep_reason"])
        self.assertEqual(body["state"], "running")
        self.assertEqual((body["remaining_orders"], body["active_orders"]), (1, 1))
        qc1 = self.leg_command(self.box1, 1)
        tt1_cmd = self.leg_command(self.box1, 2)
        tt_a = tt1_cmd.assignment.equipment
        tt_b = next(tt for tt in self.tts if tt.pk != tt_a.pk)
        self.assertEqual(qc1.assignment.equipment, self.qc)
        self.assertFalse(EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists())

        # Box 1 H1 runs.
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "started", 0)
        self.committed(qc1, "container_picked_up", 0, **{"Command/Result/Source": "VESSEL"})
        self.committed(tt1_cmd, "acknowledged", 0)
        self.committed(tt1_cmd, "started", 0)
        self.committed(tt1_cmd, "arrived_at_source", 12_000)
        self.committed(tt1_cmd, "waiting_for_handoff", 12_000)
        self.assertEqual(EquipmentCommand.objects.count(), 2)

        # 2. Box 1 H1 transfers (QC handoff_completed) -> Box 1 H2 (TT + RTG01).
        #    handoff_completed frees no CHE: QC01 is busy until its completed,
        #    so Box 2 H1 is NOT dispatched yet.
        self.committed(qc1, "handoff_completed", 20_000)
        h2_box1 = self.assign_command(self.box1)
        rtg1 = self.leg_command(self.box1, 3)
        self.assertEqual(h2_box1.assignment.equipment, tt_a)
        self.assertEqual(rtg1.assignment.equipment, self.rtg)
        self.assertFalse(EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists())
        self.qc.refresh_from_db()
        self.assertTrue(self.qc.is_dispatched)

        # 3. QC01 completes Box 1 -> Box 2 H1 (QC01 + the other TT), RTG01 still busy.
        self.committed(qc1, "completed", 20_000)
        qc2 = self.leg_command(self.box2, 1)
        tt2_cmd = self.leg_command(self.box2, 2)
        self.assertEqual(qc2.assignment.equipment, self.qc)
        self.assertEqual(tt2_cmd.assignment.equipment, tt_b)
        self.assertNotEqual(qc2.command_id, qc1.command_id)
        self.committed(tt1_cmd, "container_picked_up", 20_000)
        self.committed(tt1_cmd, "handoff_completed", 20_000)

        # Box 1 H2 runs; the RTG pick (handoff_completed) keeps RTG01 busy.
        self.committed(rtg1, "acknowledged", 20_000)
        self.committed(rtg1, "started", 20_000)
        self.committed(qc2, "acknowledged", 20_000)
        self.committed(qc2, "started", 20_000)
        self.committed(qc2, "container_picked_up", 20_000, **{"Command/Result/Source": "VESSEL"})
        self.committed(tt2_cmd, "acknowledged", 20_000)
        self.committed(tt2_cmd, "started", 20_000)
        self.committed(tt1_cmd, "arrived_at_destination", 42_000)
        self.committed(h2_box1, "handoff_completed", 50_000)
        self.committed(rtg1, "handoff_completed", 50_000)
        self.committed(tt1_cmd, "completed", 50_000)
        self.rtg.refresh_from_db()
        self.assertTrue(self.rtg.is_dispatched)
        self.committed(tt2_cmd, "arrived_at_source", 32_000)
        self.committed(tt2_cmd, "waiting_for_handoff", 32_000)

        # 4. Box 2 H1 transfers while RTG01 is still busy on Box 1: H2 defers
        #    cleanly (no hand-off, no assign_handoff, no RTG command left).
        before = self.counts()
        self.committed(qc2, "handoff_completed", 80_000)
        self.assertEqual(self.counts(), before)
        self.assertFalse(
            EquipmentCommand.objects.filter(
                assignment__operation__order=self.box2, command_type="assign_handoff",
            ).exists()
        )
        self.assertEqual(self.op(self.box2, 3).status, ExecutionOperation.PLANNED)
        sweep = auto_dispatch_sweep(self.site)
        self.assertEqual(sweep.dispatched_order_ids, [])
        self.assertEqual(sweep.skipped[self.box2.pk], DISPATCH_NO_EQUIPMENT)
        self.assertEqual(sweep.skipped[self.box1.pk], "nothing_to_dispatch")
        self.assertEqual(self.counts(), before)
        self.committed(qc2, "completed", 80_000)
        self.committed(tt2_cmd, "container_picked_up", 80_000)
        self.committed(tt2_cmd, "handoff_completed", 80_000)
        self.assertEqual(self.counts(), before)

        # 5. RTG01 completes Box 1 -> Box 2 H2 retried automatically, with a
        #    fresh Command/Id and a fresh HandoffId.
        self.committed(rtg1, "container_dropped", 110_000, **{"Command/Result/PositionId": 112})
        self.assertFalse(
            EquipmentCommand.objects.filter(
                assignment__operation__order=self.box2, assignment__operation__sequence=3,
            ).exists()
        )
        self.committed(rtg1, "completed", 110_000)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.COMPLETE)
        h2_box2 = self.assign_command(self.box2)
        rtg2 = self.leg_command(self.box2, 3)
        self.assertEqual(h2_box2.assignment.equipment, tt_b)
        self.assertEqual(rtg2.assignment.equipment, self.rtg)
        self.assertNotIn(rtg2.command_id, {rtg1.command_id, h2_box1.command_id})
        self.assertNotEqual(h2_box2.command_id, h2_box1.command_id)
        self.assertEqual(self.dcmd_metrics(rtg2)["Command/Id"], str(rtg2.command_id))
        handoff_ids = list(Handoff.objects.values_list("handoff_id", flat=True))
        self.assertEqual(len(handoff_ids), 4)
        self.assertEqual(len(set(handoff_ids)), 4)
        box2_h2 = Handoff.objects.get(giver_operation=self.op(self.box2, 2))
        self.assertEqual(rtg2.payload["data"]["handoff_id"], str(box2_h2.handoff_id))
        self.assertEqual(self.dcmd_metrics(rtg2)["Command/HandoffId"], str(box2_h2.handoff_id))
        box1_h2 = Handoff.objects.get(giver_operation=self.op(self.box1, 2))
        self.assertNotEqual(box2_h2.handoff_id, box1_h2.handoff_id)
        # ExpiresAtMs stamped at send, on the H1 transfer that caused it.
        self.assertEqual(self.dcmd_metrics(rtg2)["Command/ExpiresAtMs"], 80_000 + 600_000)

        # Box 2 finishes; nothing failed, nothing rejected.
        self.committed(rtg2, "acknowledged", 110_000)
        self.committed(rtg2, "started", 110_000)
        self.committed(tt2_cmd, "arrived_at_destination", 102_000)
        self.committed(h2_box2, "handoff_completed", 140_000)
        self.committed(rtg2, "handoff_completed", 140_000)
        self.committed(tt2_cmd, "completed", 140_000)
        self.committed(rtg2, "container_dropped", 170_000, **{"Command/Result/PositionId": 113})
        self.committed(rtg2, "completed", 170_000)
        self.box2.refresh_from_db()
        self.assertEqual(self.box2.status, ExecutionOrder.COMPLETE)
        self.assertFalse(EquipmentCommand.objects.filter(status=EquipmentCommand.FAILED).exists())
        self.assertEqual(
            {self.leg_command(self.box1, 2).assignment.equipment_id,
             self.leg_command(self.box2, 2).assignment.equipment_id},
            {tt.pk for tt in self.tts},
        )
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual(status["completed_orders"], 2)
        self.assertEqual((status["remaining_orders"], status["active_orders"]), (0, 0))
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["failed_orders"], 0)


class AutoDispatchTriggerTests(AutoDispatchTestBase):
    def test_sweep_does_nothing_while_auto_mode_is_off(self):
        sweep = auto_dispatch_sweep(self.site)
        self.assertEqual(sweep.reason, AUTO_DISPATCH_DISABLED)
        self.assertEqual(sweep.dispatched_order_ids, [])
        self.assertEqual(EquipmentCommand.objects.count(), 0)

    def test_ingested_released_order_is_dispatched_after_commit_when_on(self):
        ExecutionOrder.objects.all().delete()
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            order = self.release_box(43, CONTAINER, 14, 114)
            # Not dispatched inside the ingest transaction.
            self.assertFalse(EquipmentCommand.objects.exists())
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(self.leg_command(order, 1).assignment.equipment, self.qc)

    def test_ingest_with_auto_mode_off_dispatches_nothing(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.release_box(43, CONTAINER, 14, 114)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_sweep_is_idempotent(self):
        self.enable()
        before = self.counts()
        again = auto_dispatch_sweep(self.site)
        self.assertEqual(again.dispatched_order_ids, [])
        self.assertEqual(self.counts(), before)
        body = self.enable()
        self.assertEqual(body["dispatched_count"], 0)
        self.assertEqual(self.counts(), before)

    def test_switching_off_stops_new_dispatches_but_leaves_legs_alone(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        body = self.enable(False)
        self.assertFalse(body["auto_dispatch_enabled"])
        self.assertEqual(body["dispatched_count"], 0)
        self.assertEqual(body["state"], "off")
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "started", 0)
        self.committed(qc1, "failed", 5_000, **{"Command/Result/Reason": "motor_fault"})
        self.assertFalse(EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists())

    def test_terminal_failure_frees_the_qc_for_the_next_order(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "failed", 5_000, **{"Command/Result/Reason": "motor_fault"})
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.FAILED)
        self.assertEqual(self.leg_command(self.box2, 1).assignment.equipment, self.qc)

    def test_no_running_session_is_reported(self):
        SimulationSession.objects.filter(pk=self.session.pk).update(node_connected=False)
        body = self.enable()
        self.assertTrue(body["auto_dispatch_enabled"])
        self.assertEqual(body["dispatched_count"], 0)
        self.assertEqual(body["sweep_reason"], DISPATCH_NO_SIMULATION)
        self.assertFalse(body["simulation_running"])
        self.assertEqual(body["state"], "waiting")
        self.assertEqual(body["waiting_reason"], "no_simulation")
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_manual_dispatch_alongside_auto_mode_never_double_dispatches(self):
        dispatch_next_operation(self.box1.pk)
        before = self.counts()
        body = self.enable()
        self.assertEqual(body["dispatched_count"], 0)
        self.assertEqual(self.counts(), before)

    def test_q18_wait_is_kept(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt1 = self.leg_command(self.box1, 2)
        for command in (qc1, tt1):
            self.committed(command, "acknowledged", 0)
            self.committed(command, "started", 0)
        before = self.counts()
        sweep = auto_dispatch_sweep(self.site)
        self.assertEqual(sweep.skipped[self.box1.pk], DISPATCH_WAITING_FOR_HANDOFF)
        self.assertEqual(self.counts(), before)
        # The H1 receiver's handoff_completed is not the trigger: the giver's
        # report transfers it, and only then is H2 dispatched.
        self.committed(qc1, "handoff_completed", 20_000)
        self.assertEqual(self.assign_command(self.box1).assignment.equipment, tt1.assignment.equipment)

    def test_scheduled_sweep_never_raises_into_the_committer(self):
        from unittest import mock

        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        with mock.patch(
            "execution.services.auto_dispatch.dispatch_service.dispatch_next_operation",
            side_effect=RuntimeError("boom"),
        ), self.assertLogs("execution.services.auto_dispatch", level="ERROR"):
            self.assertIsNone(run_scheduled_sweep(self.site.pk))

    def test_session_argument_is_accepted(self):
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        sweep = auto_dispatch_sweep(self.session)
        self.assertEqual(sweep.site_id, self.site.pk)
        self.assertEqual(sweep.dispatched_order_ids, [self.box1.pk])


class AutoDispatchStallTriggerTests(AutoDispatchTestBase):
    """F2 / F3: no machine result is coming, so these events must start the sweep."""

    topic = "spBv1.0/ENTERPRISE_A/{}/SCMS_ENTERPRISE_A_SITE_A{}"

    def nbirth(self):
        with self.captureOnCommitCallbacks(execute=True):
            process_sparkplug_message(self.topic.format("NBIRTH", ""), encode_payload([
                {"name": "bdSeq", "type": "Int64", "value": 1},
                {"name": "Session/Id", "type": "String", "value": str(self.session.pk)},
                {"name": "Site/Id", "type": "String", "value": str(self.site.source_id)},
                {"name": "Configuration/Revision", "type": "Int64", "value": 1},
                {"name": "Configuration/Checksum", "type": "String", "value": "a" * 64},
                {"name": "Sim/Seed", "type": "Int64", "value": 4242},
                {"name": "Sim/StartEpochMs", "type": "Int64", "value": START_EPOCH_MS},
            ], sequence=0))

    def ddata(self, name, seq, *, capture=True, **states):
        metrics = [
            {"name": "Session/Id", "type": "String", "value": str(self.session.pk)},
            {"name": "State/PoweredOn", "type": "Boolean", "value": True},
            {"name": "State/IsAvailable", "type": "Boolean", "value": True},
            {"name": "State/Working", "type": "Boolean", "value": False},
            {"name": "State/IsDispatched", "type": "Boolean", "value": False},
        ]
        for key, value in states.items():
            for metric in metrics:
                if metric["name"] == key:
                    metric["value"] = value
        with self.captureOnCommitCallbacks(execute=capture) as callbacks:
            process_sparkplug_message(
                self.topic.format("DDATA", f"/{name}"), encode_payload(metrics, sequence=seq),
            )
        return callbacks

    def start_without_simulation(self):
        SimulationSession.objects.filter(pk=self.session.pk).update(
            actual_state=SimulationSession.STARTING, node_connected=False,
        )
        EquipmentState.objects.filter(site=self.site).update(
            device_connected=False, data_valid=False,
        )

    def test_enable_before_the_simulation_is_up_then_it_starts(self):
        self.start_without_simulation()
        body = self.enable()
        self.assertEqual(body["dispatched_count"], 0)
        self.assertEqual(body["sweep_reason"], DISPATCH_NO_SIMULATION)
        self.assertEqual((body["state"], body["waiting_reason"]), ("waiting", "no_simulation"))

        # The session becomes RUNNING: a sweep runs, but no machine has reported.
        self.nbirth()
        self.session.refresh_from_db()
        self.assertEqual(self.session.actual_state, SimulationSession.RUNNING)
        self.assertFalse(EquipmentCommand.objects.exists())
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("waiting", "no_ready_equipment"))

        # Each machine's first valid data may start a sweep; the last one completes the set.
        for seq, name in enumerate(["QC01", "TT01", "TT02", "RTG01"], start=1):
            self.ddata(name, seq)
        qc1 = self.leg_command(self.box1, 1)
        self.assertEqual(qc1.assignment.equipment, self.qc)
        self.assertEqual(self.op(self.box1, 2).status, ExecutionOperation.DISPATCHED)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("running", None))

    def test_session_running_with_auto_mode_off_dispatches_nothing(self):
        self.start_without_simulation()
        self.nbirth()
        for seq, name in enumerate(["QC01", "TT01", "TT02", "RTG01"], start=1):
            self.ddata(name, seq)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_nbirth_schedules_a_sweep_for_the_site(self):
        self.start_without_simulation()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            process_sparkplug_message(self.topic.format("NBIRTH", ""), encode_payload([
                {"name": "bdSeq", "type": "Int64", "value": 1},
                {"name": "Session/Id", "type": "String", "value": str(self.session.pk)},
                {"name": "Site/Id", "type": "String", "value": str(self.site.source_id)},
                {"name": "Configuration/Revision", "type": "Int64", "value": 1},
                {"name": "Configuration/Checksum", "type": "String", "value": "a" * 64},
            ], sequence=0))
        self.assertEqual(len(callbacks), 1)

    def test_a_machine_back_from_maintenance_starts_a_sweep(self):
        EquipmentState.objects.filter(pk=self.qc.pk).update(is_in_maintenance=True)
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        self.assertEqual(auto_dispatch_sweep(self.site).dispatched_order_ids, [])
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("waiting", "no_ready_equipment"))
        self.ddata("QC01", 1, **{"State/IsAvailable": True})  # still in maintenance in OES
        self.assertFalse(EquipmentCommand.objects.exists())
        EquipmentState.objects.filter(pk=self.qc.pk).update(is_in_maintenance=False, is_available=False)
        self.ddata("QC01", 2)
        self.assertEqual(self.leg_command(self.box1, 1).assignment.equipment, self.qc)

    def test_a_stale_machine_reporting_again_starts_a_sweep(self):
        EquipmentState.objects.filter(site=self.site).update(
            last_seen_at=timezone.now() - timedelta(minutes=10),
        )
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        self.assertEqual(auto_dispatch_sweep(self.site).dispatched_order_ids, [])
        for seq, name in enumerate(["QC01", "TT01", "TT02", "RTG01"], start=1):
            self.ddata(name, seq)
        self.assertEqual(self.leg_command(self.box1, 1).assignment.equipment, self.qc)

    def test_telemetry_of_a_machine_with_a_live_leg_starts_no_sweep(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        self.committed(qc1, "acknowledged", 0)
        before = self.counts()
        # The simulator already reports the QC free (e.g. IsDispatched false)
        # but OES has not seen its terminal result: only that result frees it.
        EquipmentState.objects.filter(pk=self.qc.pk).update(is_available=False, working=True)
        callbacks = self.ddata("QC01", 1, capture=False)
        self.assertEqual(callbacks, [])
        self.assertEqual(self.counts(), before)

    def test_waiting_reasons(self):
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        EquipmentState.objects.filter(pk=self.qc.pk).update(device_connected=False)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("waiting", "no_ready_equipment"))
        EquipmentState.objects.filter(pk=self.qc.pk).update(device_connected=True, working=True)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("waiting", "equipment_busy"))
        EquipmentState.objects.filter(pk=self.qc.pk).update(working=False)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("running", None))
        SimulationSession.objects.filter(pk=self.session.pk).update(node_connected=False)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("waiting", "no_simulation"))

    def test_idle_when_nothing_is_left(self):
        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        ExecutionOrder.objects.update(status=ExecutionOrder.COMPLETE)
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["state"], status["waiting_reason"]), ("idle", None))
        self.assertEqual(status["completed_orders"], 2)

    def test_handoff_timed_out_sweeps_and_dispatches_the_next_order(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt1 = self.leg_command(self.box1, 2)
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "started", 0)
        self.committed(tt1, "acknowledged", 0)
        self.committed(tt1, "started", 0)
        self.committed(qc1, "waiting_for_handoff", 20_000)
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists()
        )
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.result(qc1, "handoff_timed_out", 320_000)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(Handoff.objects.get().status, Handoff.EXCEPTION)
        # The cancels freed QC01 and the TT without any terminal result; the
        # sweep that follows the time-out puts the next box on them.
        for callback in callbacks:
            callback()
        self.assertEqual(self.leg_command(self.box2, 1).assignment.equipment, self.qc)
        self.assertEqual(self.op(self.box2, 2).status, ExecutionOperation.DISPATCHED)

    def test_simulator_failure_stall_sweeps_and_dispatches_the_next_order(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt1 = self.leg_command(self.box1, 2)
        for command in (qc1, tt1):
            self.committed(command, "acknowledged", 0)
            self.committed(command, "started", 0)
        self.committed(qc1, "waiting_for_handoff", 20_000)
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists()
        )
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.result(qc1, "failed", 320_000, **{"Command/Result/Reason": "SIMULATOR_FAILURE"})
        self.assertEqual(len(callbacks), 1)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.failure_reason, "SIMULATOR_FAILURE")
        for callback in callbacks:
            callback()
        # The stall freed QC01 and the TT without a further result; the sweep
        # that follows it puts the next box on them.
        self.assertEqual(self.leg_command(self.box2, 1).assignment.equipment, self.qc)
        self.assertEqual(self.op(self.box2, 2).status, ExecutionOperation.DISPATCHED)

    def test_simulator_failure_stall_without_auto_mode_dispatches_nothing(self):
        dispatch_next_operation(self.box1.pk)
        qc1 = self.leg_command(self.box1, 1)
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "started", 0)
        with self.captureOnCommitCallbacks(execute=True):
            self.result(qc1, "failed", 320_000, **{"Command/Result/Reason": "SIMULATOR_FAILURE"})
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists()
        )

    def test_handoff_timed_out_without_auto_mode_dispatches_nothing(self):
        dispatch_next_operation(self.box1.pk)
        qc1 = self.leg_command(self.box1, 1)
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "waiting_for_handoff", 20_000)
        self.committed(qc1, "handoff_timed_out", 320_000)
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists()
        )


class PrematureDispatchClassificationTests(AutoDispatchTestBase):
    """F1: "equipment not ready" is a retryable dispatch fault, not a failed leg."""

    def assert_rolled_back(self, reason):
        """Box 1 H1 (QC01 + one TT) is dispatched; the simulator refuses the QC
        command because QC01 still holds another command."""
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt_cmd = self.leg_command(self.box1, 2)
        tt = tt_cmd.assignment.equipment
        self.qc.refresh_from_db()
        qc_flags = (self.qc.is_dispatched, self.qc.working, self.qc.is_available)
        events_before = list(
            OutboxEvent.objects.filter(schema="scms.execution.event.v1")
            .values_list("event_id", flat=True)
        )
        with self.assertLogs("execution.services.handoffs", level="WARNING") as logs, \
                self.captureOnCommitCallbacks(execute=True) as callbacks:
            receipt = self.result(qc1, "failed", 0, **{"Command/Result/Reason": reason})
        self.assertEqual(receipt.status, "applied")
        self.assertIn(DISPATCH_REJECTED_NOT_READY_LABEL, "\n".join(logs.output))
        # No sweep was scheduled by the rejection.
        self.assertEqual(callbacks, [])

        # Order is not failed; the QC leg is planned again, and nothing of the
        # order ever ran, so it is back to released.
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.RELEASED)
        self.assertEqual(self.box1.failure_reason, "")
        self.assertEqual(self.op(self.box1, 1).status, ExecutionOperation.PLANNED)
        self.assertEqual(self.op(self.box1, 2).status, ExecutionOperation.PLANNED)
        # No leg_failed (or any new TOS event) for the rejection.
        events = OutboxEvent.objects.filter(schema="scms.execution.event.v1").exclude(
            event_id__in=events_before,
        )
        self.assertFalse([e.payload["data"]["event"] for e in events])
        self.assertFalse(
            OutboxEvent.objects.filter(payload__data__event="leg_failed").exists()
        )
        # The busy QC keeps its flags; no second order was put on it.
        self.qc.refresh_from_db()
        self.assertEqual(
            (self.qc.is_dispatched, self.qc.working, self.qc.is_available), qc_flags,
        )
        self.assertFalse(
            EquipmentCommand.objects.filter(
                assignment__operation__order=self.box2,
            ).exists()
        )
        # The counterpart TT is freed with a cancel DCMD; no pending hand-off.
        tt.refresh_from_db()
        self.assertFalse(tt.is_dispatched)
        self.assertTrue(tt.is_available)
        tt_cmd.refresh_from_db()
        self.assertEqual(tt_cmd.status, EquipmentCommand.CANCELLED)
        self.assertTrue(
            EquipmentCommand.objects.filter(
                command_type="cancel", assignment=tt_cmd.assignment,
            ).exists()
        )
        self.assertFalse(Handoff.objects.exists())
        return qc1

    def test_che_busy_is_retryable_and_cascades_nowhere(self):
        self.assert_rolled_back("che_busy")
        # Even an explicit sweep does not hand the busy QC to the next order.
        self.assertEqual(auto_dispatch_sweep(self.site).dispatched_order_ids, [])
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists()
        )

    def test_handoff_already_active_is_retryable(self):
        self.assert_rolled_back("handoff_already_active")

    def test_status_shows_a_retry_not_a_failure(self):
        self.assert_rolled_back("che_busy")
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual(status["failed_orders"], 0)
        self.assertEqual(status["dispatch_rejected_orders"], 1)
        self.assertEqual((status["remaining_orders"], status["active_orders"]), (2, 0))
        item = status["failures"][0]
        self.assertTrue(item["will_retry"])
        self.assertEqual(item["status"], "released")
        self.assertEqual(item["failure_reason"], "che_busy")
        self.assertEqual(item["failure_category"], "dispatch_rejected")
        self.assertEqual(item["failure_label"], "dispatch rejected: equipment not ready")

    def test_the_retry_uses_fresh_command_and_handoff_ids(self):
        qc1 = self.assert_rolled_back("che_busy")
        old_tt = self.leg_command(self.box1, 2)
        original_handoff = derived_id(
            "handoff", self.session.pk, self.box1.tos_order_id,
            self.op(self.box1, 1).tos_leg_id, self.op(self.box1, 2).tos_leg_id,
        )
        # The busy QC's real job ends (its terminal result / telemetry frees it)
        # and the sweep that follows dispatches the box again.
        EquipmentState.objects.filter(pk=self.qc.pk).update(is_dispatched=False, is_available=True)
        sweep = auto_dispatch_sweep(self.site)
        self.assertEqual(sweep.dispatched_order_ids, [self.box1.pk])
        new_qc = self.leg_command(self.box1, 1)
        new_tt = self.leg_command(self.box1, 2)
        self.assertNotEqual(new_qc.command_id, qc1.command_id)
        self.assertNotEqual(new_tt.command_id, old_tt.command_id)
        handoff = Handoff.objects.get()
        self.assertEqual(handoff.status, Handoff.PENDING)
        self.assertNotEqual(handoff.handoff_id, original_handoff)
        self.assertEqual(new_qc.payload["data"]["handoff_id"], str(handoff.handoff_id))
        self.assertEqual(new_tt.payload["data"]["handoff_id"], str(handoff.handoff_id))
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.IN_PROGRESS)
        self.assertEqual(self.op(self.box1, 1).failure_reason, "")
        self.assertEqual(self.op(self.box1, 1).status, ExecutionOperation.DISPATCHED)

    def test_rejection_of_the_tt_leg_resets_the_qc_too(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt_cmd = self.leg_command(self.box1, 2)
        self.committed(tt_cmd, "failed", 0, **{"Command/Result/Reason": "che_busy"})
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.RELEASED)
        qc1.refresh_from_db()
        self.assertEqual(qc1.status, EquipmentCommand.CANCELLED)
        self.assertEqual(self.op(self.box1, 1).status, ExecutionOperation.PLANNED)
        self.assertFalse(Handoff.objects.exists())
        self.assertFalse(OutboxEvent.objects.filter(payload__data__event="leg_failed").exists())

    def test_receiver_rejection_on_the_chained_h2_leaves_the_tt_running(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt1 = self.leg_command(self.box1, 2)
        for command in (qc1, tt1):
            self.committed(command, "acknowledged", 0)
            self.committed(command, "started", 0)
        self.committed(qc1, "handoff_completed", 20_000)
        h2 = self.assign_command(self.box1)
        rtg1 = self.leg_command(self.box1, 3)
        tt = tt1.assignment.equipment
        self.committed(rtg1, "failed", 20_000, **{"Command/Result/Reason": "che_busy"})
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.IN_PROGRESS)
        self.assertEqual(self.op(self.box1, 3).status, ExecutionOperation.PLANNED)
        # The TT keeps its leg with the container; only the dropped hand-off's
        # assign_handoff ends in OES, and the pending H2 hand-off is gone.
        self.assertIn(
            self.op(self.box1, 2).status,
            {ExecutionOperation.DISPATCHED, ExecutionOperation.WORKING},
        )
        h2.refresh_from_db()
        self.assertEqual(h2.status, EquipmentCommand.CANCELLED)
        self.assertFalse(Handoff.objects.filter(status=Handoff.PENDING).exists())
        self.assertFalse(OutboxEvent.objects.filter(payload__data__event="leg_failed").exists())
        tt.refresh_from_db()
        self.assertTrue(tt.is_dispatched)

    def test_equipment_failure_still_fails_the_order(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        self.committed(qc1, "failed", 0, **{"Command/Result/Reason": "motor_fault"})
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.FAILED)
        data = ExecutionOperationSerializer(self.op(self.box1, 1)).data
        self.assertEqual(data["failure_category"], FAILURE_CATEGORY_EQUIPMENT)
        self.assertEqual(data["failure_label"], "motor_fault")
        status = self.client.get(self.url, {"site_id": self.site.pk}).json()
        self.assertEqual((status["failed_orders"], status["dispatch_rejected_orders"]), (1, 0))

    def test_classifier(self):
        self.assertEqual(failure_category(" CHE_BUSY "), FAILURE_CATEGORY_DISPATCH_REJECTED)
        self.assertEqual(failure_category("che_busy-x"), FAILURE_CATEGORY_EQUIPMENT)
        self.assertIsNone(failure_category(""))
        self.assertIsNone(failure_label(None))
        self.assertEqual(failure_label("UNSPECIFIED"), "UNSPECIFIED")
        serialized = ExecutionOrderSerializer(self.box1).data
        self.assertIsNone(serialized["failure_category"])


class AutoKeyNotInSimulatorEnvironmentTests(AutoDispatchTestBase):
    def test_no_auto_key_in_sim_setting_names(self):
        names = settings.SIMULATOR_SIM_SETTING_NAMES
        self.assertFalse([name for name in names if "AUTO" in name.upper()])
        self.assertFalse([name for name in settings.SIMULATOR_SIM_SETTINGS if "AUTO" in name.upper()])

    def test_auto_mode_never_reaches_the_launch_environment(self):
        from .services.simulations import launch_environment

        self.enable()
        environment = launch_environment(self.session, "t")
        self.assertFalse([key for key in environment if "AUTO" in key.upper()])


class AutoDispatchEndpointTests(AutoDispatchTestBase):
    def post(self, payload, *, client=None, content_type="application/json"):
        body = json.dumps(payload) if not isinstance(payload, (str, bytes)) else payload
        return (client or self.client).post(self.url, body, content_type=content_type)

    def assert_bad(self, response, code="invalid_request"):
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], code)
        self.assertFalse(SiteProjection.objects.get(pk=self.site.pk).auto_dispatch_enabled)

    def test_url(self):
        self.assertEqual(self.url, "/equipment/auto-dispatch.json")

    def test_get_status_shape(self):
        response = self.client.get(self.url, {"site_id": self.site.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "site_id": self.site.pk,
            "site_code": "site-a",
            "auto_dispatch_enabled": False,
            "state": "off",
            "waiting_reason": None,
            "simulation_running": True,
            "remaining_orders": 2,
            "active_orders": 0,
            "completed_orders": 0,
            "failed_orders": 0,
            "dispatch_rejected_orders": 0,
            "cancelled_orders": 0,
            "failures": [],
            # OT-1 (b): additive, off when no dispatched leg is overdue.
            "no_result": False,
            "no_result_equipment": [],
        })

    def test_post_action_start_and_stop(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post({"site_id": self.site.pk, "action": "start"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["auto_dispatch_enabled"])
        self.assertEqual(response.json()["dispatched_count"], 1)
        response = self.post({"site_id": str(self.site.pk), "action": "stop"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["auto_dispatch_enabled"])
        self.assertIsNone(response.json()["sweep_reason"])

    def test_form_post_is_accepted(self):
        response = self.client.post(self.url, {"site_id": self.site.pk, "enabled": "true"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["auto_dispatch_enabled"])

    def test_anonymous_is_redirected_to_login(self):
        anonymous = Client()
        for response in (
            anonymous.get(self.url, {"site_id": self.site.pk}),
            self.post({"site_id": self.site.pk, "enabled": True}, client=anonymous),
        ):
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/login/"))
        self.assertFalse(SiteProjection.objects.get(pk=self.site.pk).auto_dispatch_enabled)

    def test_csrf_is_enforced_on_post(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.get(self.url, {"site_id": self.site.pk}).status_code, 200)
        response = self.post({"site_id": self.site.pk, "enabled": True}, client=client)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SiteProjection.objects.get(pk=self.site.pk).auto_dispatch_enabled)

    def test_other_methods_are_405(self):
        self.assertEqual(self.client.put(self.url, "{}", content_type="application/json").status_code, 405)
        self.assertEqual(self.client.patch(self.url, "{}", content_type="application/json").status_code, 405)
        self.assertEqual(self.client.delete(self.url).status_code, 405)

    def test_unknown_site_is_404(self):
        for response in (
            self.client.get(self.url, {"site_id": 999999}),
            self.post({"site_id": 999999, "enabled": True}),
        ):
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["code"], "site_not_found")

    def test_get_bad_site_id_is_400(self):
        self.assert_bad(self.client.get(self.url))
        self.assert_bad(self.client.get(self.url, {"site_id": "abc"}))
        self.assert_bad(self.client.get(self.url, {"site_id": "0"}))

    def test_post_bad_bodies_are_400(self):
        self.assert_bad(self.post("{not json"), "invalid_json")
        self.assert_bad(self.post("[1, 2]"), "invalid_json")
        self.assert_bad(self.post({"enabled": True}))
        self.assert_bad(self.post({"site_id": "x", "enabled": True}))
        self.assert_bad(self.post({"site_id": True, "enabled": True}))
        self.assert_bad(self.post({"site_id": self.site.pk}))
        self.assert_bad(self.post({"site_id": self.site.pk, "enabled": "maybe"}))
        self.assert_bad(self.post({"site_id": self.site.pk, "enabled": 1}))
        self.assert_bad(self.post({"site_id": self.site.pk, "action": "go"}))
        self.assert_bad(self.post({"site_id": self.site.pk, "enabled": False, "action": "start"}))

    def test_site_sync_does_not_reset_the_switch(self):
        from .services.site_sync import _project_identity

        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        _project_identity({
            "enterprise": {"id": str(self.enterprise.source_id), "code": "enterprise-a",
                           "name": "Enterprise A"},
            "site": {"id": str(self.site.source_id), "code": "site-a", "name": "Site A renamed",
                     "source_location_id": 1, "location_type": "TL"},
            "data": {"lifecycle_status": "published", "simulation_enabled": True},
        })
        site = SiteProjection.objects.get(pk=self.site.pk)
        self.assertEqual(site.name, "Site A renamed")
        self.assertTrue(site.auto_dispatch_enabled)


class AutoDispatchSkipInteractionTests(AutoDispatchTestBase):
    """#100 follow-up: skip / synthetic results next to auto mode (QA Minor-1).

    Shipped auto-dispatch and skip suites never combined the two, so a skip
    that scheduled an extra sweep, or an H2 transfer that swept, would have
    gone unnoticed. These cases pin that behaviour.
    """

    def setUp(self):
        super().setUp()
        self.session.contract_version = "tcl-002.5"
        self.session.save(update_fields=["contract_version"])

    def skip_metrics(self, skipped_command, handoff_id, step, wait, *, stuck_ms=10_000):
        return {
            "Command/Result/Synthetic": True,
            "Command/Result/SkipReason": "SIMULATOR_FAILURE",
            "Command/Result/SkipWait": wait,
            "Command/Result/SkippedStep": step,
            "Command/Result/SkipId": str(expected_skip_id(self.session.pk, handoff_id, step)),
            "Command/Result/SkippedCommandId": str(skipped_command.command_id),
            "Command/Result/StuckSinceMs": stuck_ms,
        }

    def apply_counted(self, command, event, ms, **extra):
        """Apply one result; run its after-commit callbacks; return (receipt, n)."""
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            receipt = self.result(command, event, ms, **extra)
        return receipt, len(callbacks)

    def handoff_at(self, order, n):
        return Handoff.objects.filter(order=order).order_by("created_at")[n]

    def n_step_skipped(self):
        return OutboxEvent.objects.filter(
            schema="scms.execution.event.v1", payload__data__event="step_skipped",
        ).count()

    def start_box1_h1(self):
        self.enable()
        qc1 = self.leg_command(self.box1, 1)
        tt1 = self.leg_command(self.box1, 2)
        self.committed(qc1, "acknowledged", 0)
        self.committed(qc1, "started", 0)
        self.committed(qc1, "container_picked_up", 0, **{"Command/Result/Source": "VESSEL"})
        self.committed(tt1, "acknowledged", 0)
        self.committed(tt1, "started", 0)
        return qc1, tt1

    def test_informational_wait_skips_schedule_no_sweep(self):
        qc1, tt1 = self.start_box1_h1()
        h1 = self.handoff_at(self.box1, 0).pk
        before = self.counts()
        for wait in ("W1", "W2", "W3", "W4"):
            for event in ("arrived_at_source", "arrived_at_destination", "waiting_for_handoff"):
                receipt, n = self.apply_counted(
                    tt1, event, 300_000,
                    **self.skip_metrics(tt1, h1, "tt_drive_to_source", wait),
                )
                self.assertEqual((receipt.status, n), ("informational", 0), (wait, event))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.n_step_skipped(), 0)

    def test_stall_arrival_skip_schedules_no_sweep(self):
        qc1, tt1 = self.start_box1_h1()
        before = self.counts()
        receipt, n = self.apply_counted(
            tt1, "arrived_at_source", 605_000,
            **self.skip_metrics(tt1, self.handoff_at(self.box1, 0).pk, "tt_drive_to_source", "STALL"),
        )
        self.assertEqual((receipt.status, n), ("applied", 0))
        self.assertEqual(self.n_step_skipped(), 1)
        self.assertEqual(self.counts(), before)
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists(),
        )

    def test_w1_synthetic_h1_transfer_dispatches_h2_once_and_next_box_once(self):
        qc1, tt1 = self.start_box1_h1()
        h1 = self.handoff_at(self.box1, 0).pk
        skip = self.skip_metrics(tt1, h1, "tt_drive_to_source", "W1", stuck_ms=20_000)
        self.committed(qc1, "waiting_for_handoff", 20_000)
        receipt, n = self.apply_counted(tt1, "arrived_at_source", 320_000, **skip)
        self.assertEqual((receipt.status, n), ("informational", 0))
        self.assertEqual(EquipmentCommand.objects.count(), 2)
        # QC handoff_completed (synthetic): H1 transfers, exactly one sweep, H2 dispatched.
        receipt, n = self.apply_counted(qc1, "handoff_completed", 320_000, **skip)
        self.assertEqual((receipt.status, n), ("applied", 1))
        self.assertEqual(self.handoff_at(self.box1, 0).status, Handoff.TRANSFERRED)
        self.assertTrue(self.handoff_at(self.box1, 0).synthetic)
        self.assertEqual(self.assign_command(self.box1).command_type, "assign_handoff")
        rtg1 = self.leg_command(self.box1, 3)
        self.assertIsNotNone(rtg1)
        self.assertEqual(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box1).count(), 4,
        )
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists(),
        )
        # QC completed (terminal): one sweep, box 2 H1 now.
        receipt, n = self.apply_counted(qc1, "completed", 320_000, **skip)
        self.assertEqual((receipt.status, n), ("applied", 1))
        self.assertTrue(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists(),
        )
        total = EquipmentCommand.objects.count()
        # TT receiver handoff_completed (synthetic): no sweep, nothing new.
        receipt, n = self.apply_counted(tt1, "handoff_completed", 320_000, **skip)
        self.assertEqual(receipt.status, "applied")
        self.assertEqual(EquipmentCommand.objects.count(), total)
        self.assertEqual(self.n_step_skipped(), 1)
        # No operation holds two leg commands (the skipped TT leg is not re-dispatched).
        for op in ExecutionOperation.objects.filter(assignment__isnull=False):
            legs = EquipmentCommand.objects.filter(
                assignment__operation=op,
            ).exclude(command_type__in=["assign_handoff", "cancel"]).count()
            self.assertEqual(legs, 1, (op.order_id, op.sequence))
        self.assertEqual(Handoff.objects.filter(order=self.box1).count(), 2)  # H1 + H2
        self.assertEqual(Handoff.objects.filter(order=self.box2).count(), 1)  # box 2 H1 only

    def test_w3_synthetic_h2_transfer_schedules_no_sweep(self):
        qc1, tt1 = self.start_box1_h1()
        self.committed(tt1, "arrived_at_source", 12_000)
        self.committed(tt1, "waiting_for_handoff", 12_000)
        self.committed(qc1, "handoff_completed", 20_000)
        self.committed(qc1, "completed", 20_000)
        self.committed(tt1, "container_picked_up", 20_000)
        self.committed(tt1, "handoff_completed", 20_000)
        h2_cmd = self.assign_command(self.box1)
        rtg1 = self.leg_command(self.box1, 3)
        self.committed(rtg1, "acknowledged", 20_000)
        self.committed(rtg1, "started", 20_000)
        self.committed(tt1, "arrived_at_destination", 80_000)
        self.committed(h2_cmd, "waiting_for_handoff", 80_000)
        h2 = self.handoff_at(self.box1, 1)
        skip = self.skip_metrics(rtg1, h2.pk, "rtg_positioning", "W3", stuck_ms=80_000)
        before = self.counts()
        receipt, n = self.apply_counted(h2_cmd, "handoff_completed", 380_000, **skip)
        self.assertEqual((receipt.status, n), ("applied", 0))
        receipt, n = self.apply_counted(rtg1, "handoff_completed", 380_000, **skip)
        self.assertEqual((receipt.status, n), ("applied", 0))
        h2.refresh_from_db()
        self.assertEqual((h2.status, h2.synthetic), (Handoff.TRANSFERRED, True))
        self.assertEqual(self.counts(), before)

    def test_redelivered_skip_result_schedules_nothing(self):
        qc1, tt1 = self.start_box1_h1()
        h1 = self.handoff_at(self.box1, 0).pk
        skip = self.skip_metrics(tt1, h1, "tt_drive_to_source", "W1", stuck_ms=20_000)
        self.committed(qc1, "waiting_for_handoff", 20_000)
        receipt, n = self.apply_counted(qc1, "handoff_completed", 320_000, **skip)
        self.assertEqual((receipt.status, n), ("applied", 1))
        counts, events = self.counts(), OutboxEvent.objects.count()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            _apply_command_result(receipt.raw_metrics, self.session)
        self.assertEqual(len(callbacks), 0)
        self.assertEqual(self.counts(), counts)
        self.assertEqual(OutboxEvent.objects.count(), events)


class AutoDispatchMigrationTests(TransactionTestCase):
    """The new column migrates forwards and backwards (looked up by name, so the
    test survives a renumber after other migrations land on main)."""

    name_suffix = "siteprojection_auto_dispatch_enabled"

    def columns(self):
        with connection.cursor() as cursor:
            return {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, "execution_siteprojection",
                )
            }

    def test_migration_is_reversible(self):
        executor = MigrationExecutor(connection)
        target = next(
            key for key in executor.loader.graph.nodes
            if key[0] == "execution" and key[1].endswith(self.name_suffix)
        )
        parents = [
            parent for parent in executor.loader.graph.node_map[target].parents
            if parent.key[0] == "execution"
        ]
        self.assertEqual(len(parents), 1)
        try:
            executor.migrate([parents[0].key])
            self.assertNotIn("auto_dispatch_enabled", self.columns())
            executor = MigrationExecutor(connection)
            executor.migrate([target])
            self.assertIn("auto_dispatch_enabled", self.columns())
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
