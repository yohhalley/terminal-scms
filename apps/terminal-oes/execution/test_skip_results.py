"""D-056 BE-1: OES applies tcl-002.5 simulator skip results.

Design note v0.3 §2.1–§2.6, §3.2 (Archer C1–C6, Squirrel N10–N12 / E6–E8)
and the TL decision of 2 Dec on ``SkipWait=STALL`` (GD-2):

* one test per wait (W1–W4) and per stall phase (5), with the F2
  ``stuck_since_ms`` / ``affected_che_ids`` of §2.6;
* ``arrived_at_*`` / ``waiting_for_handoff`` stay informational for W1–W4
  (no ``step_skipped``, no ``skip_id``) and are the skip for ``STALL``;
* one ``step_skipped`` per ``SkipId``: duplicates, reversed arrival, a STALL
  arrival plus a same-tick transfer, the W4 / loaded-drive pair (E6), and a
  first result that is rejected (C1);
* ``SkippedCommandId`` validation (C2), closed lists and metric types (N10),
  the ``OutboxEvent`` guard (C5), OT-1 cancel vs skip (WARNING), OT-3, a lost
  result, no cancel DCMD, and ``SIMULATOR_FAULT_INJECT``.

No known-bug markers: the suite passes the same with and without
``SCMS_CONTRACT_STRICT=1``. The schema check runs once the CT-1 schema (#92)
lists ``step_skipped``.
"""

import json
import threading
import time
import uuid
from unittest import mock

from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from . import test_dispatch_lock_order as dispatch_lock_tests
from .models import (
    CommandResultReceipt,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
    SimulationSession,
)
from .services import sparkplug_runtime
from .services.dispatch import apply_command_event, derived_id, dispatch_next_operation
from .services.handoffs import _timeout_reporter_role
from .services.skips import SKIP_WAITS, SKIPPED_STEPS, expected_skip_id
from .test_contract_execution_events import SCHEMA_PATH, check_schema
from .test_handoffs import CONTAINER, QC_TYPE, HandoffTestBase

SKIP_LOGGER = "execution.services.skips"
TOKEN = "t"


class SkipTestBase(HandoffTestBase):
    """tcl-002.5 session plus Godot-shaped synthetic results."""

    def setUp(self):
        super().setUp()
        self.session.contract_version = "tcl-002.5"
        self.session.save(update_fields=["contract_version"])

    # --- helpers --------------------------------------------------------
    def skip(self, skipped_command, handoff_id, step, wait, *, stuck_ms=10_000, detail="", **override):
        metrics = {
            "Command/Result/Synthetic": True,
            "Command/Result/SkipReason": "SIMULATOR_FAILURE",
            "Command/Result/SkipWait": wait,
            "Command/Result/SkippedStep": step,
            "Command/Result/SkipId": str(expected_skip_id(self.session.pk, handoff_id, step)),
            "Command/Result/SkippedCommandId": str(skipped_command.command_id),
            "Command/Result/StuckSinceMs": stuck_ms,
        }
        if detail:
            metrics["Command/Result/SkipDetail"] = detail
        metrics.update(override)
        return metrics

    def h1(self):
        return Handoff.objects.order_by("created_at").first()

    def h2(self):
        return Handoff.objects.order_by("created_at")[1]

    def events(self, name):
        return [
            event.payload["data"] for event in OutboxEvent.objects.filter(
                schema="scms.execution.event.v1", payload__data__event=name,
            ).order_by("created_at", "event_id")
        ]

    def one_step_skipped(self):
        skipped = self.events("step_skipped")
        self.assertEqual(len(skipped), 1, skipped)
        return skipped[0]

    def cancel_dcmds(self):
        return EquipmentCommand.objects.filter(command_type="cancel").count()

    def start_h1(self, *, tt_started=True):
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        tt = self.chosen_tt()
        tt_cmd = self.command_for(tt)
        self.result(qc_cmd, "acknowledged", 0)
        self.result(qc_cmd, "started", 0)
        self.result(qc_cmd, "container_picked_up", 0, **{"Command/Result/Source": "VESSEL"})
        if tt_started:
            self.result(tt_cmd, "acknowledged", 0)
            self.result(tt_cmd, "started", 0)
        return qc_cmd, tt, tt_cmd

    def start_h2(self, *, tt_arrived=True):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        dispatch_next_operation(self.order.pk)
        h2_cmd = self.command_for(tt, "assign_handoff")
        rtg_cmd = self.command_for(self.rtg)
        self.result(rtg_cmd, "acknowledged", 20_000)
        self.result(rtg_cmd, "started", 20_000)
        if tt_arrived:
            self.result(tt_cmd, "arrived_at_destination", 80_000)
        return tt, tt_cmd, h2_cmd, rtg_cmd

    def w1_results(self, qc_cmd, tt_cmd, at_ms=320_000, reverse=False, **kw):
        """§2.1 W1: TT arrived (no waiting), QC giver + completed, TT receiver."""
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1", stuck_ms=20_000,
                         detail="no TT within 300 s", **kw)
        steps = [
            (tt_cmd, "arrived_at_source"),
            (qc_cmd, "handoff_completed"),
            (qc_cmd, "completed"),
            (tt_cmd, "handoff_completed"),
        ]
        if reverse:
            steps = list(reversed(steps))
        return [self.result(command, event, at_ms, **skip) for command, event in steps]

    def assert_receipts(self, receipts, statuses):
        self.assertEqual([r.status for r in receipts], statuses, [(r.event, r.reason) for r in receipts])
        for receipt in receipts:
            if receipt.status == CommandResultReceipt.APPLIED:
                self.assertIsNotNone(receipt.skip_id, receipt.event)
            else:
                self.assertIsNone(receipt.skip_id, receipt.event)


A = CommandResultReceipt.APPLIED
I = CommandResultReceipt.INFORMATIONAL
R = CommandResultReceipt.REJECTED


class HandoffWaitSkipTests(SkipTestBase):
    """§2.1: one test per hand-off wait, results in the real hand-off order."""

    def test_w1_qc_waits_for_an_absent_tt(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(qc_cmd, "waiting_for_handoff", 20_000)
        receipts = self.w1_results(qc_cmd, tt_cmd)
        self.assert_receipts(receipts, [I, A, A, A])
        h1 = self.h1()
        self.assertEqual(h1.status, Handoff.TRANSFERRED)
        self.assertTrue(h1.synthetic)
        self.assertEqual(h1.exception_reason, "SIMULATOR_FAILURE")
        self.assertEqual(h1.exception_detail, "no TT within 300 s")
        skipped = self.one_step_skipped()
        self.assertEqual(skipped["wait"], "W1")
        self.assertEqual(skipped["skipped_step"], "tt_drive_to_source")
        self.assertEqual(skipped["reason"], "SIMULATOR_FAILURE")
        self.assertEqual(skipped["detail"], "no TT within 300 s")
        self.assertEqual(skipped["stuck_since_ms"], 20_000)
        self.assertEqual(skipped["affected_che_ids"], [1, tt.tos_che_id])  # waiter, absent
        self.assertEqual(skipped["handoff_id"], str(h1.pk))
        self.assertEqual((skipped["from_che_id"], skipped["to_che_id"]), (1, tt.tos_che_id))
        self.assertEqual((skipped["from_che_name"], skipped["to_che_name"]), ("QC01", tt.name))
        self.assertEqual(skipped["container_visit_id"], 101)
        self.assertEqual(skipped["container_number"], CONTAINER)
        self.assertEqual(skipped["che_id"], tt.tos_che_id)  # the CHE whose step was skipped
        skip_id = str(expected_skip_id(self.session.pk, h1.pk, "tt_drive_to_source"))
        self.assertEqual(skipped["skip_id"], skip_id)
        transferred = self.events("container_transferred")
        self.assertEqual(len(transferred), 1)
        self.assertIs(transferred[0]["synthetic"], True)
        self.assertEqual(transferred[0]["skip_id"], skip_id)
        completed = self.events("leg_completed")
        self.assertEqual([(c["che_id"], c["synthetic"], c["skip_id"]) for c in completed],
                         [(1, True, skip_id)])
        # The TT leg holds the skipped step; nobody is cancelled, the order runs on.
        tt_operation = self.order.operations.get(sequence=2)
        self.assertEqual(tt_operation.skipped_step, "tt_drive_to_source")
        self.assertEqual(self.order.operations.get(sequence=1).status, ExecutionOperation.COMPLETE)
        self.assertEqual(self.cancel_dcmds(), 0)
        self.order.refresh_from_db()
        self.assertNotEqual(self.order.status, ExecutionOrder.COMPLETE)
        self.assertEqual(self.order.failure_reason, "")
        self.assertFalse(self.events("handoff_exception"))
        # The RTG leg can now be dispatched (Q18) as after a real transfer.
        dispatch_next_operation(self.order.pk)
        self.assertTrue(self.command_for(self.rtg))

    def test_w2_tt_waits_for_an_absent_qc(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(tt_cmd, "arrived_at_source", 12_000)
        self.result(tt_cmd, "waiting_for_handoff", 12_000)
        skip = self.skip(qc_cmd, self.h1().pk, "qc_cycle", "W2", stuck_ms=12_000,
                         detail="no QC within 300 s")
        receipts = [
            self.result(qc_cmd, "handoff_completed", 312_000, **skip),
            self.result(qc_cmd, "completed", 312_000, **skip),
            self.result(tt_cmd, "handoff_completed", 312_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A, A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("W2", "qc_cycle"))
        self.assertEqual(skipped["affected_che_ids"], [tt.tos_che_id, 1])
        self.assertEqual(skipped["stuck_since_ms"], 12_000)
        self.assertEqual(self.order.operations.get(sequence=1).skipped_step, "qc_cycle")
        self.assertTrue(self.h1().synthetic)
        self.assertEqual(self.cancel_dcmds(), 0)

    def test_w3_tt_waits_for_an_absent_rtg(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2()
        self.result(h2_cmd, "waiting_for_handoff", 80_000)
        h2 = self.h2()
        skip = self.skip(rtg_cmd, h2.pk, "rtg_positioning", "W3", stuck_ms=80_000,
                         detail="no RTG within 300 s")
        receipts = [
            self.result(h2_cmd, "handoff_completed", 380_000, **skip),
            self.result(tt_cmd, "completed", 380_000, **skip),
            self.result(rtg_cmd, "handoff_completed", 380_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A, A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("W3", "rtg_positioning"))
        self.assertEqual(skipped["affected_che_ids"], [tt.tos_che_id, 21])
        self.assertEqual(skipped["handoff_id"], str(h2.pk))
        h2.refresh_from_db()
        self.assertEqual((h2.status, h2.synthetic), (Handoff.TRANSFERRED, True))
        self.assertEqual(self.order.operations.get(sequence=3).skipped_step, "rtg_positioning")
        transferred = self.events("container_transferred")
        self.assertEqual([t.get("synthetic") for t in transferred], [None, True])
        tt_completed = [c for c in self.events("leg_completed") if c["che_id"] == tt.tos_che_id]
        self.assertTrue(tt_completed[0]["synthetic"])
        # The RTG then drops into the planned slot normally; the order completes.
        self.result(rtg_cmd, "container_dropped", 410_000, **{"Command/Result/PositionId": 112})
        self.result(rtg_cmd, "completed", 410_000)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.COMPLETE)
        self.assertEqual(self.order.failure_reason, "")
        self.assertEqual(self.cancel_dcmds(), 0)

    def test_w4_rtg_waits_for_an_absent_tt(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2(tt_arrived=False)
        self.result(rtg_cmd, "waiting_for_handoff", 40_000)
        h2 = self.h2()
        skip = self.skip(tt_cmd, h2.pk, "tt_drive_to_destination", "W4", stuck_ms=40_000,
                         detail="no TT within 300 s")
        receipts = [
            self.result(tt_cmd, "arrived_at_destination", 340_000, **skip),
            self.result(h2_cmd, "handoff_completed", 340_000, **skip),
            self.result(tt_cmd, "completed", 340_000, **skip),
            self.result(rtg_cmd, "handoff_completed", 340_000, **skip),
        ]
        self.assert_receipts(receipts, [I, A, A, A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("W4", "tt_drive_to_destination"))
        self.assertEqual(skipped["affected_che_ids"], [21, tt.tos_che_id])
        self.assertEqual(skipped["handoff_id"], str(h2.pk))  # live hand-off after the assign
        self.assertEqual(self.order.operations.get(sequence=2).skipped_step, "tt_drive_to_destination")
        self.assertEqual(self.cancel_dcmds(), 0)


class StallSkipTests(SkipTestBase):
    """§2.2: one test per stall phase; F2 machines per §2.6."""

    def test_stall_tt_empty_drive_alone_on_the_arrival(self):
        """TL 2 Dec: a STALL arrival is the skip (applied, skip_id, step_skipped)."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(qc_cmd, "waiting_for_handoff", 20_000)  # open W1 on the same hand-off
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "STALL", stuck_ms=5_000,
                         detail=f"no progress on {tt.name} within 600 s")
        receipt = self.result(tt_cmd, "arrived_at_source", 605_000, **skip)
        self.assert_receipts([receipt], [A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("STALL", "tt_drive_to_source"))
        self.assertEqual(skipped["affected_che_ids"], [tt.tos_che_id, 1])
        self.assertEqual(skipped["stuck_since_ms"], 5_000)
        self.assertEqual(skipped["detail"], f"no progress on {tt.name} within 600 s")
        self.assertEqual(self.order.operations.get(sequence=2).skipped_step, "tt_drive_to_source")
        self.assertEqual(self.h1().status, Handoff.PENDING)  # W2 may open now (§2.2)
        self.assertEqual(self.cancel_dcmds(), 0)

    def test_stall_tt_empty_drive_without_an_open_wait_affects_the_tt_only(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "STALL")
        self.result(tt_cmd, "arrived_at_source", 605_000, **skip)
        self.assertEqual(self.one_step_skipped()["affected_che_ids"], [tt.tos_che_id])

    def test_stall_arrival_plus_same_tick_transfer_emits_one_step_skipped(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(qc_cmd, "waiting_for_handoff", 20_000)
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "STALL")
        receipts = [
            self.result(tt_cmd, "arrived_at_source", 605_000, **skip),
            self.result(qc_cmd, "handoff_completed", 605_000, **skip),
            self.result(qc_cmd, "completed", 605_000, **skip),
            self.result(tt_cmd, "handoff_completed", 605_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A, A, A])
        self.assertEqual(len({r.skip_id for r in receipts}), 1)
        self.one_step_skipped()
        self.assertEqual(self.business_events().count("step_skipped"), 1)
        self.assertTrue(self.h1().synthetic)

    def test_stall_tt_loaded_drive(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2(tt_arrived=False)
        self.result(rtg_cmd, "waiting_for_handoff", 40_000)  # open W4
        h2 = self.h2()
        skip = self.skip(tt_cmd, h2.pk, "tt_drive_to_destination", "STALL", stuck_ms=21_000)
        receipt = self.result(tt_cmd, "arrived_at_destination", 621_000, **skip)
        self.assert_receipts([receipt], [A])
        skipped = self.one_step_skipped()
        self.assertEqual(skipped["affected_che_ids"], [tt.tos_che_id, 21])
        self.assertEqual(skipped["handoff_id"], str(h2.pk))
        self.assertEqual(skipped["stuck_since_ms"], 21_000)

    def test_stall_qc_discharge_cycle(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(tt_cmd, "arrived_at_source", 12_000)
        self.result(tt_cmd, "waiting_for_handoff", 12_000)  # open W2
        skip = self.skip(qc_cmd, self.h1().pk, "qc_cycle", "STALL", stuck_ms=1_000,
                         detail="no progress on QC01 within 600 s")
        receipts = [
            self.result(qc_cmd, "handoff_completed", 601_000, **skip),
            self.result(qc_cmd, "completed", 601_000, **skip),
            self.result(tt_cmd, "handoff_completed", 601_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A, A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("STALL", "qc_cycle"))
        self.assertEqual(skipped["affected_che_ids"], [1, tt.tos_che_id])
        self.assertEqual(skipped["stuck_since_ms"], 1_000)
        self.assertEqual(self.order.operations.get(sequence=1).skipped_step, "qc_cycle")

    def test_stall_rtg_positioning(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2()
        self.result(h2_cmd, "waiting_for_handoff", 80_000)  # open W3
        h2 = self.h2()
        skip = self.skip(rtg_cmd, h2.pk, "rtg_positioning", "STALL", stuck_ms=20_000)
        receipts = [
            self.result(h2_cmd, "handoff_completed", 620_000, **skip),
            self.result(tt_cmd, "completed", 620_000, **skip),
            self.result(rtg_cmd, "handoff_completed", 620_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A, A])
        skipped = self.one_step_skipped()
        self.assertEqual(skipped["affected_che_ids"], [21, tt.tos_che_id])
        self.assertEqual(self.order.operations.get(sequence=3).skipped_step, "rtg_positioning")

    def test_stall_rtg_set_down(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2()
        self.result(h2_cmd, "handoff_completed", 95_000)
        self.result(rtg_cmd, "handoff_completed", 95_000)
        self.result(tt_cmd, "completed", 95_000)
        h2 = self.h2()
        skip = self.skip(rtg_cmd, h2.pk, "rtg_drop", "STALL", stuck_ms=100_000,
                         detail="no progress on RTG01 within 600 s")
        receipts = [
            self.result(rtg_cmd, "container_dropped", 700_000,
                        **{"Command/Result/PositionId": 112}, **skip),
            self.result(rtg_cmd, "completed", 700_000, **skip),
        ]
        self.assert_receipts(receipts, [A, A])
        skipped = self.one_step_skipped()
        self.assertEqual((skipped["wait"], skipped["skipped_step"]), ("STALL", "rtg_drop"))
        self.assertEqual(skipped["affected_che_ids"], [21])
        self.assertEqual(skipped["handoff_id"], str(h2.pk))
        skip_id = skipped["skip_id"]
        dropped = self.events("container_dropped")
        self.assertEqual([(d["position_id"], d["synthetic"], d["skip_id"]) for d in dropped],
                         [(112, True, skip_id)])
        rtg_completed = [c for c in self.events("leg_completed") if c["che_id"] == 21]
        self.assertEqual((rtg_completed[0]["synthetic"], rtg_completed[0]["skip_id"]), (True, skip_id))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.COMPLETE)
        self.assertEqual(self.order.failure_reason, "")
        self.assertEqual(self.order.operations.get(sequence=3).skipped_step, "rtg_drop")
        self.assertFalse(self.events("leg_exception"))


class InformationalWaitSkipTests(SkipTestBase):
    """TL 2 Dec: W1–W4 on an arrival or waiting_for_handoff stay informational."""

    def test_wait_skips_on_arrivals_store_nothing_and_emit_nothing(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        h1 = self.h1().pk
        for wait in ("W1", "W2", "W3", "W4"):
            for event in ("arrived_at_source", "arrived_at_destination", "waiting_for_handoff"):
                with self.subTest(wait=wait, event=event):
                    receipt = self.result(
                        tt_cmd, event, 300_000,
                        **self.skip(tt_cmd, h1, "tt_drive_to_source", wait),
                    )
                    self.assertEqual(receipt.status, I)
                    self.assertIsNone(receipt.skip_id)
        self.assertFalse(self.events("step_skipped"))
        self.assertEqual(self.order.operations.get(sequence=2).skipped_step, "")

    def test_stall_waiting_for_handoff_alone_is_the_skip(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipt = self.result(
            tt_cmd, "waiting_for_handoff", 600_000,
            **self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "STALL"),
        )
        self.assert_receipts([receipt], [A])
        self.one_step_skipped()

    def test_a_synthetic_arrival_does_not_open_a_wait_for_f2(self):
        """E7: only a real waiting_for_handoff counts as an open wait (§2.6)."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        h1 = self.h1().pk
        self.result(qc_cmd, "waiting_for_handoff", 20_000,
                    **self.skip(qc_cmd, h1, "qc_cycle", "W2"))  # informational, synthetic
        self.result(tt_cmd, "arrived_at_source", 605_000,
                    **self.skip(tt_cmd, h1, "tt_drive_to_source", "STALL"))
        self.assertEqual(self.one_step_skipped()["affected_che_ids"], [tt.tos_che_id])


class SkipIdDedupeTests(SkipTestBase):
    def test_redelivered_result_is_a_receipt_noop(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipts = self.w1_results(qc_cmd, tt_cmd)
        before = OutboxEvent.objects.count()
        sparkplug_runtime._apply_command_result(receipts[1].raw_metrics, self.session)
        self.assertEqual(OutboxEvent.objects.count(), before)
        self.one_step_skipped()

    def test_every_result_of_one_skip_shares_the_skip_id_and_emits_once(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipts = self.w1_results(qc_cmd, tt_cmd)
        applied = [r for r in receipts if r.status == A]
        self.assertEqual(len({r.skip_id for r in applied}), 1)
        self.assertEqual(
            CommandResultReceipt.objects.filter(skip_id=applied[0].skip_id).count(), 3,
        )
        self.one_step_skipped()

    def skip_events(self, run):
        before = set(OutboxEvent.objects.values_list("event_id", flat=True))
        receipts = run()
        new = OutboxEvent.objects.filter(schema="scms.execution.event.v1").exclude(
            event_id__in=before,
        )
        names = sorted(e.payload["data"]["event"] for e in new)
        ids = set(new.filter(
            payload__data__event__in=["step_skipped", "container_transferred"],
        ).values_list("event_id", flat=True))
        return receipts, names, ids

    def test_reversed_arrival_gives_the_same_events(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        _receipts, forward, forward_ids = self.skip_events(lambda: self.w1_results(qc_cmd, tt_cmd))
        self.assertEqual(forward, ["container_transferred", "leg_completed", "step_skipped"])
        # Same skip again on a fresh order, results in reverse order.
        self.reset_order()
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipts, backward, backward_ids = self.skip_events(
            lambda: self.w1_results(qc_cmd, tt_cmd, reverse=True),
        )
        self.assertEqual([r.status for r in receipts], [A, A, A, I])
        self.assertEqual(backward, forward)
        self.assertEqual(backward_ids, forward_ids)  # deterministic ids, same skip

    def reset_order(self):
        """Reset the order so the same skip can be replayed from scratch."""
        OutboxEvent.objects.all().delete()
        CommandResultReceipt.objects.all().delete()
        Handoff.objects.all().delete()
        EquipmentCommand.objects.all().delete()
        for operation in self.order.operations.all():
            operation.status = ExecutionOperation.PLANNED
            operation.skipped_step = ""
            operation.save()
            if hasattr(operation, "assignment"):
                operation.assignment.delete()
        self.order.status = ExecutionOrder.RELEASED
        self.order.save(update_fields=["status"])
        EquipmentState.objects.update(is_dispatched=False, is_available=True, working=False)

    def test_first_result_rejected_then_applied_emits_one_step_skipped(self):
        """C1: a rejected receipt does not store skip_id and does not block the skip."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        rejected = self.result(qc_cmd, "handoff_completed", 320_000,
                               **{"Command/Result/ContainerNumber": "TGHU0000000"}, **skip)
        self.assertEqual((rejected.status, rejected.reason), (R, "container_number_mismatch"))
        self.assertIsNone(rejected.skip_id)
        self.assertFalse(self.events("step_skipped"))
        applied = self.result(qc_cmd, "handoff_completed", 320_000, **skip)
        self.assertEqual(applied.status, A)
        self.assertEqual(str(applied.skip_id), skip["Command/Result/SkipId"])
        self.one_step_skipped()

    def test_wait_and_stall_share_a_skip_id_w4_loaded_drive_pair(self):
        """N12 / E6: SkipWait is not part of SkipId; W4 and the loaded-drive stall emit once."""
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2(tt_arrived=False)
        self.result(rtg_cmd, "waiting_for_handoff", 40_000)
        h2 = self.h2().pk
        stall = self.skip(tt_cmd, h2, "tt_drive_to_destination", "STALL")
        wait = self.skip(tt_cmd, h2, "tt_drive_to_destination", "W4")
        self.assertEqual(stall["Command/Result/SkipId"], wait["Command/Result/SkipId"])
        self.result(tt_cmd, "arrived_at_destination", 340_000, **stall)
        self.result(h2_cmd, "handoff_completed", 340_000, **wait)
        self.result(rtg_cmd, "handoff_completed", 340_000, **wait)
        self.assertEqual(self.one_step_skipped()["wait"], "STALL")  # the first applied wins

    def test_outbox_guard_when_the_event_already_exists(self):
        """C5: an existing OutboxEvent with the derived id is not re-created."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        skip_id = skip["Command/Result/SkipId"]
        OutboxEvent.objects.create(
            event_id=derived_id("step_skipped", skip_id), topic="x", schema="other", payload={},
        )
        receipt = self.result(qc_cmd, "handoff_completed", 320_000, **skip)
        self.assertEqual(receipt.status, A)
        self.assertFalse(self.events("step_skipped"))
        self.assertEqual(Handoff.objects.get().status, Handoff.TRANSFERRED)


class SkipValidationTests(SkipTestBase):
    def assert_rejected(self, receipt, reason):
        self.assertEqual((receipt.status, receipt.reason), (R, reason))
        self.assertIsNone(receipt.skip_id)

    def test_skipped_command_id_must_be_a_known_live_leg_of_this_session_and_order(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        h1 = self.h1().pk
        qc02 = self.che(2, "QC02", QC_TYPE, "STS")
        other_order = self.release(42)
        dispatch_next_operation(other_order.pk)
        other_cmd = self.command_for(qc02)
        self.assertIsNotNone(other_cmd)
        unknown = self.result(qc_cmd, "handoff_completed", 320_000, **self.skip(
            tt_cmd, h1, "tt_drive_to_source", "W1",
            **{"Command/Result/SkippedCommandId": str(uuid.uuid4())},
        ))
        self.assert_rejected(unknown, "skipped_command_mismatch")
        another_order = self.result(qc_cmd, "handoff_completed", 320_000, **self.skip(
            other_cmd, h1, "tt_drive_to_source", "W1",
        ))
        self.assert_rejected(another_order, "skipped_command_mismatch")
        other_session = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="a" * 64,
            sparkplug_group_id="ENTERPRISE_A", sparkplug_node_id="OTHER",
            actual_state=SimulationSession.STOPPED,
        )
        EquipmentCommand.objects.filter(pk=other_cmd.pk).update(simulation_session=other_session)
        another_session = self.result(qc_cmd, "handoff_completed", 320_000, **self.skip(
            other_cmd, h1, "tt_drive_to_source", "W1",
        ))
        self.assert_rejected(another_session, "skipped_command_mismatch")
        self.assertFalse(self.events("step_skipped"))
        self.assertEqual(self.h1().status, Handoff.PENDING)

    def test_skipped_command_id_is_never_the_assign_handoff(self):
        tt, tt_cmd, h2_cmd, rtg_cmd = self.start_h2()
        receipt = self.result(h2_cmd, "handoff_completed", 380_000, **self.skip(
            h2_cmd, self.h2().pk, "rtg_positioning", "W3",
        ))
        self.assert_rejected(receipt, "skipped_command_mismatch")

    def test_closed_lists_and_metric_types(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        h1 = self.h1().pk
        cases = {
            "wait W5": {"Command/Result/SkipWait": "W5"},
            "wait lower": {"Command/Result/SkipWait": "w1"},
            "step qc_hold": {"Command/Result/SkippedStep": "qc_hold"},
            "reason": {"Command/Result/SkipReason": "WRONG_BLOCK"},
            "stuck string": {"Command/Result/StuckSinceMs": "10000"},
            "skip id": {"Command/Result/SkipId": "not-a-uuid"},
            "skipped id": {"Command/Result/SkippedCommandId": "nope"},
            "synthetic string": {"Command/Result/Synthetic": "true"},
            "synthetic false with skip metrics": {"Command/Result/Synthetic": False},
        }
        for label, override in cases.items():
            with self.subTest(label):
                receipt = self.result(qc_cmd, "handoff_completed", 320_000,
                                      **self.skip(tt_cmd, h1, "tt_drive_to_source", "W1", **override))
                self.assert_rejected(receipt, "skip_metrics_invalid")
        missing = self.skip(tt_cmd, h1, "tt_drive_to_source", "W1")
        missing.pop("Command/Result/StuckSinceMs")
        self.assert_rejected(self.result(qc_cmd, "handoff_completed", 320_000, **missing),
                             "skip_metrics_invalid")
        self.assertFalse(self.events("step_skipped"))
        self.assertEqual(self.h1().status, Handoff.PENDING)
        self.assertEqual(SKIP_WAITS, ("W1", "W2", "W3", "W4", "STALL"))
        self.assertNotIn("qc_hold", SKIPPED_STEPS)

    def test_synthetic_false_alone_is_a_normal_result(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipt = self.result(qc_cmd, "handoff_completed", 20_000,
                              **{"Command/Result/Synthetic": False})
        self.assertEqual(receipt.status, A)
        self.assertIsNone(receipt.skip_id)
        self.assertFalse(self.h1().synthetic)
        self.assertNotIn("synthetic", self.events("container_transferred")[0])

    def test_a_skip_never_reports_failed_or_a_time_out(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        for event in ("failed", "handoff_timed_out", "cancelled"):
            with self.subTest(event):
                self.assert_rejected(self.result(qc_cmd, event, 320_000, **skip),
                                     "synthetic_event_unsupported")
        self.assertEqual(self.cancel_dcmds(), 0)

    def test_002_4_session_still_rejects_skip_metrics(self):
        self.session.contract_version = "tcl-002.4"
        self.session.save(update_fields=["contract_version"])
        qc_cmd, tt, tt_cmd = self.start_h1()
        receipt = self.result(qc_cmd, "handoff_completed", 320_000,
                              **self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1"))
        self.assert_rejected(receipt, "synthetic_unsupported_version")


class SkipDetailTests(SkipTestBase):
    """E8 detail when Godot sends no SkipDetail."""

    def test_switch_on_wait_uses_the_no_show_timeout(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(qc_cmd, "handoff_completed", 320_000,
                    **self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1"))
        self.assertEqual(self.one_step_skipped()["detail"], "no TT within 300 s")
        self.assertEqual(self.h1().exception_detail, "no TT within 300 s")

    def test_switch_off_wait_uses_the_leg_stall_timeout(self):
        self.session.no_show_timeout_enabled = False
        self.session.leg_stall_timeout_s = 600
        self.session.save(update_fields=["no_show_timeout_enabled", "leg_stall_timeout_s"])
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(qc_cmd, "handoff_completed", 620_000,
                    **self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1"))
        self.assertEqual(self.one_step_skipped()["detail"], "no TT within 600 s")

    def test_stall_names_the_stuck_che(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.result(tt_cmd, "arrived_at_source", 605_000,
                    **self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "STALL"))
        self.assertEqual(self.one_step_skipped()["detail"], f"no progress on {tt.name} within 600 s")


class CancelVersusSkipTests(SkipTestBase):
    """OT-1: whichever is applied first wins (sequential, both orders)."""

    def test_cancel_first_rejects_late_synthetic_results_with_a_warning(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        h1 = self.h1()
        apply_command_event(tt_cmd.pk, "cancelled", notify_che=True)
        with self.assertLogs(SKIP_LOGGER, "WARNING") as logs:
            receipts = self.w1_results(qc_cmd, tt_cmd)
        self.assertEqual({(r.status, r.reason) for r in receipts}, {(R, "handoff_not_pending")})
        warning = "\n".join(logs.output)
        self.assertIn("OT-1", warning)
        self.assertIn(CONTAINER, warning)
        self.assertIn(str(h1.pk), warning)
        self.assertIn("QC01", warning)
        self.assertFalse(self.events("step_skipped"))
        self.assertFalse(CommandResultReceipt.objects.exclude(skip_id=None).exists())
        h1.refresh_from_db()
        self.assertEqual(h1.status, Handoff.CANCELLED)
        self.assertFalse(h1.synthetic)

    def test_skip_first_leaves_a_transferred_synthetic_handoff_and_refuses_a_late_cancel(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.w1_results(qc_cmd, tt_cmd)
        with self.assertRaises(ValidationError):
            apply_command_event(qc_cmd.pk, "cancelled", notify_che=True)
        h1 = self.h1()
        # D-049 / #39: a transferred H1 is what refuses an operator cancel in transit.
        self.assertEqual((h1.status, h1.synthetic), (Handoff.TRANSFERRED, True))
        self.one_step_skipped()


class SkipEdgeCaseTests(SkipTestBase):
    def test_absent_che_never_acked_or_started(self):
        """OT-3: an OES-side loss of the absent CHE's ack/start still applies the skip."""
        qc_cmd, tt, tt_cmd = self.start_h1(tt_started=False)
        receipts = self.w1_results(qc_cmd, tt_cmd)
        self.assert_receipts(receipts, [I, A, A, A])
        self.assertEqual(self.h1().status, Handoff.TRANSFERRED)
        self.one_step_skipped()

    def test_lost_giver_results_documented_outcome(self):
        """A lost QC handoff_completed + completed: the receiver side transfers and
        fires step_skipped; the QC leg stays live until its TTL (no cancel)."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        receipt = self.result(tt_cmd, "handoff_completed", 320_000, **skip)
        self.assertEqual(receipt.status, A)
        self.assertEqual(self.h1().status, Handoff.TRANSFERRED)
        self.one_step_skipped()
        qc_cmd.refresh_from_db()
        self.assertNotIn(qc_cmd.status, {EquipmentCommand.COMPLETE, EquipmentCommand.CANCELLED})
        self.assertEqual(self.cancel_dcmds(), 0)

    def test_event_ids_are_deterministic(self):
        """step_skipped = derived_id(step_skipped, skip_id); container_transferred keeps
        derived_id(container_transferred, handoff_id), as handoffs.py (QA #92 S-2)."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.w1_results(qc_cmd, tt_cmd)
        h1 = self.h1()
        skip_id = expected_skip_id(self.session.pk, h1.pk, "tt_drive_to_source")
        step = OutboxEvent.objects.get(payload__data__event="step_skipped")
        self.assertEqual(step.event_id, derived_id("step_skipped", skip_id))
        self.assertEqual(step.payload["event_id"], str(step.event_id))
        transfer = OutboxEvent.objects.get(payload__data__event="container_transferred")
        self.assertEqual(transfer.event_id, derived_id("container_transferred", h1.pk))

    def test_step_skipped_comes_before_the_synthetic_transfer(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        before = OutboxEvent.objects.filter(schema="scms.execution.event.v1").count()
        self.w1_results(qc_cmd, tt_cmd)
        self.assertEqual(
            self.business_events()[before:],
            ["step_skipped", "container_transferred", "leg_completed"],
        )

    def test_skip_lock_order_session_command_then_handoff(self):
        """#71: session, then command (+ joined rows), then hand-off."""
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        metrics = {
            "Command/Result/Id": str(uuid.uuid4()),
            "Command/Result/CommandId": str(qc_cmd.command_id),
            "Command/Result/Event": "handoff_completed",
            "Command/Result/HandoffId": str(self.h1().pk),
            "Command/Result/HandoffRole": "giver",
            "Event/TimeMs": 1, **skip,
        }
        with dispatch_lock_tests.RecordedLocks() as locks:
            with transaction.atomic():
                session = SimulationSession.objects.select_for_update().get(pk=self.session.pk)
                sparkplug_runtime._apply_command_result(metrics, session)
        self.assertEqual(locks.models[0], SimulationSession)
        self.assertLess(locks.first_index(EquipmentCommand), locks.first_index(Handoff))
        self.one_step_skipped()

    def test_produced_skip_events_validate_against_the_contract_schema(self):
        if not SCHEMA_PATH.exists():
            self.skipTest(f"{SCHEMA_PATH} is not available (app-only Docker image)")
        schema = json.loads(SCHEMA_PATH.read_text())
        enum = schema["properties"]["data"]["properties"]["event"]["enum"]
        if "step_skipped" not in enum:
            self.skipTest("step_skipped lands in the schema with CT-1 (#92)")
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.w1_results(qc_cmd, tt_cmd)
        errors = []
        for event in OutboxEvent.objects.filter(schema="scms.execution.event.v1"):
            errors.extend(
                f"{event.payload['data']['event']}: {error}"
                for error in check_schema(event.payload, schema)
            )
        self.assertEqual(errors, [])


class TimeoutPinningTests(SkipTestBase):
    """BE N9: exception-on-transferred keeps the 002.4 helpers honest."""

    def test_late_handoff_timed_out_after_a_synthetic_transfer_is_rejected(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.w1_results(qc_cmd, tt_cmd)
        late = self.result(qc_cmd, "handoff_timed_out", 330_000)
        self.assertEqual((late.status, late.reason), (R, "handoff_not_pending"))
        h1 = self.h1()
        self.assertEqual(h1.status, Handoff.TRANSFERRED)
        self.assertEqual(h1.conflict_count, 1)
        self.assertFalse(self.events("handoff_exception"))

    def test_timeout_reporter_role_reads_the_synthetic_detail(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        self.w1_results(qc_cmd, tt_cmd)
        self.assertEqual(_timeout_reporter_role(self.h1()), Handoff.GIVER)  # "no TT": QC waited


class FaultInjectSettingTests(SkipTestBase):
    def test_fault_inject_is_forwarded_and_auto_is_not(self):
        names = django_settings.SIMULATOR_SIM_SETTING_NAMES
        self.assertIn("SIMULATOR_FAULT_INJECT", names)
        self.assertFalse([name for name in names if "AUTO" in name], names)  # D-101 / D-102

    def test_fault_inject_reaches_the_launch_environment(self):
        from .services.simulations import launch_environment

        configured = {"SIMULATOR_FAULT_INJECT": "stall:TT01@60", "SIMULATOR_TIMING_PROFILE": "fast"}
        with self.settings(SIMULATOR_SIM_SETTINGS=configured):
            environment = launch_environment(self.session, "placeholder-token")
        self.assertEqual(environment["SIMULATOR_FAULT_INJECT"], "stall:TT01@60")


class CancelVersusSkipRaceTests(TransactionTestCase):
    """OT-1 on Postgres: the real operator endpoint against the real skip ingest,
    both orders, with a pause hook (skipped elsewhere, like CI's SQLite run)."""

    tt_ids = HandoffTestBase.tt_ids
    che = HandoffTestBase.che
    release = HandoffTestBase.release
    result = HandoffTestBase.result
    command_for = HandoffTestBase.command_for
    chosen_tt = HandoffTestBase.chosen_tt
    start_h1 = SkipTestBase.start_h1
    skip = SkipTestBase.skip
    h1 = SkipTestBase.h1
    waiting_on_a_lock = dispatch_lock_tests.DispatchVersusResultIngestRaceTests.waiting_on_a_lock
    rounds = 10

    def setUp(self):
        HandoffTestBase.setUp(self)
        self.session.contract_version = "tcl-002.5"
        self.session.save(update_fields=["contract_version"])

    def wait_for_a_waiter(self, label):
        deadline = time.monotonic() + 10
        while not self.waiting_on_a_lock():
            if time.monotonic() > deadline:
                raise AssertionError(f"{label}: nobody ever waited on a lock")
            time.sleep(0.05)

    def skip_metrics(self, qc_cmd, tt_cmd):
        h1 = self.h1()
        return {
            "Command/Result/Id": str(uuid.uuid4()),
            "Command/Result/CommandId": str(qc_cmd.command_id),
            "Command/Result/Event": "handoff_completed",
            "Command/Result/HandoffId": str(h1.pk),
            "Command/Result/HandoffRole": "giver",
            "Session/Id": str(self.session.pk),
            "Event/TimeMs": 1_790_000_320_000,
            **self.skip(tt_cmd, h1.pk, "tt_drive_to_source", "W1"),
        }

    def race(self, *, skip_first):
        with transaction.atomic():
            qc_cmd, _tt, tt_cmd = self.start_h1()
        metrics = self.skip_metrics(qc_cmd, tt_cmd)
        first_holds = threading.Event()
        errors, out = {}, {}
        original = sparkplug_runtime._route_skip_result

        def paused_skip(*args, **kwargs):
            first_holds.set()
            self.wait_for_a_waiter("skip")
            return original(*args, **kwargs)

        def ingest():
            try:
                if not skip_first:
                    first_holds.wait(10)
                with transaction.atomic():
                    session = SimulationSession.objects.select_for_update().get(pk=self.session.pk)
                    if skip_first:
                        with mock.patch.object(sparkplug_runtime, "_route_skip_result", paused_skip):
                            out["receipt"] = sparkplug_runtime._apply_command_result(metrics, session)
                    else:
                        out["receipt"] = sparkplug_runtime._apply_command_result(metrics, session)
            except Exception as exc:  # noqa: BLE001
                errors["ingest"] = exc
            finally:
                connections.close_all()

        def operator_cancel():
            from .services import dispatch as dispatch_module

            original_lock = dispatch_module._lock_command_session

            def paused_lock(command_id):
                locked = original_lock(command_id)
                first_holds.set()
                self.wait_for_a_waiter("cancel")
                return locked

            try:
                if skip_first:
                    first_holds.wait(10)
                    patcher = mock.patch.object(dispatch_module, "_lock_command_session", original_lock)
                else:
                    patcher = mock.patch.object(dispatch_module, "_lock_command_session", paused_lock)
                with patcher:
                    out["cancel"] = APIClient().post(
                        reverse("equipment-command-event", args=[tt_cmd.pk]),
                        {"event": "cancelled"}, format="json", HTTP_X_OES_TOKEN=TOKEN,
                    )
            except Exception as exc:  # noqa: BLE001
                errors["cancel"] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=ingest), threading.Thread(target=operator_cancel)]
        with self.settings(OES_API_TOKEN=TOKEN):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads), "a thread hung")
        self.assertEqual(errors, {}, errors)
        return out

    def reset(self):
        OutboxEvent.objects.all().delete()
        CommandResultReceipt.objects.all().delete()
        Handoff.objects.all().delete()
        EquipmentCommand.objects.all().delete()
        for operation in ExecutionOperation.objects.all():
            if hasattr(operation, "assignment"):
                operation.assignment.delete()
        ExecutionOperation.objects.update(status=ExecutionOperation.PLANNED, skipped_step="")
        ExecutionOrder.objects.update(status=ExecutionOrder.RELEASED, failure_reason="",
                                      failure_detail="", completed_at=None)
        EquipmentState.objects.update(is_dispatched=False, is_available=True, working=False)
        self.seq = 0

    def test_skip_wins_then_cancel_cannot_undo_it(self):
        if connection.vendor != "postgresql":
            self.skipTest("needs Postgres row locks to interleave two transactions")
        for round_ in range(self.rounds):
            with self.subTest(round=round_):
                out = self.race(skip_first=True)
                self.assertEqual(out["receipt"].status, CommandResultReceipt.APPLIED)
                h1 = Handoff.objects.get()
                self.assertEqual((h1.status, h1.synthetic), (Handoff.TRANSFERRED, True))
                self.assertEqual(OutboxEvent.objects.filter(
                    payload__data__event="step_skipped").count(), 1)
                # Without #39 the TT cancel is accepted (200); with #39 it is
                # refused in transit (409). Either way the skip is not undone.
                self.assertIn(out["cancel"].status_code, {200, 409}, out["cancel"].content)
                self.reset()

    def test_cancel_wins_then_the_skip_is_rejected(self):
        if connection.vendor != "postgresql":
            self.skipTest("needs Postgres row locks to interleave two transactions")
        for round_ in range(self.rounds):
            with self.subTest(round=round_):
                with self.assertLogs(SKIP_LOGGER, "WARNING"):
                    out = self.race(skip_first=False)
                self.assertEqual(out["cancel"].status_code, 200, out["cancel"].content)
                receipt = out["receipt"]
                self.assertEqual((receipt.status, receipt.reason),
                                 (CommandResultReceipt.REJECTED, "handoff_not_pending"))
                self.assertIsNone(receipt.skip_id)
                self.assertFalse(OutboxEvent.objects.filter(
                    payload__data__event="step_skipped").exists())
                self.assertEqual(Handoff.objects.get().status, Handoff.CANCELLED)
                self.reset()
