"""Late informational results must not change an equipment's closed Work/State.

QA's #229 shadow comparison (vault 4c292ac): a late or redelivered
handoff_resumed after completion moved Work/State from done back to holding.
The receipt stays informational (AC3.7), but Work/State of a closed command
is no longer changed.
"""
from django.db import transaction

from .models import (
    CommandResultReceipt,
    EquipmentCommand,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
)
from .services.dispatch import TERMINAL_COMMAND_STATES, apply_command_event
from .services.sparkplug_runtime import INFORMATIONAL_EVENTS, _apply_command_result
from .test_handoffs import HandoffTestBase

STATE_CHANGED_SCHEMA = "scms.equipment.state_changed.v1"


class LateHandoffResumedTests(HandoffTestBase):
    def work_state(self):
        self.qc.refresh_from_db()
        return self.qc.work_state

    def state_events(self):
        events = [
            (e.payload["data"]["previous_state"], e.payload["data"]["state"],
             e.payload["data"]["sim_time_ms"])
            for e in OutboxEvent.objects.filter(schema=STATE_CHANGED_SCHEMA)
        ]
        return sorted(events, key=lambda e: e[2])

    def snapshot(self):
        snap = {
            model.__name__: list(model.objects.order_by("pk").values())
            for model in (EquipmentCommand, ExecutionOperation, ExecutionOrder, Handoff)
        }
        snap["outbox"] = list(
            OutboxEvent.objects.order_by("pk").values_list("pk", "schema")
        )
        return snap

    def assert_informational(self, receipt):
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt.status, CommandResultReceipt.INFORMATIONAL, receipt.reason)
        self.assertEqual(receipt.reason, "")
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, CommandResultReceipt.INFORMATIONAL)
        self.assertFalse(
            CommandResultReceipt.objects.filter(status=CommandResultReceipt.REJECTED).exists(),
            "informational events must not leave rejected receipts (AC3.7)",
        )

    def test_late_handoff_resumed_after_completion_keeps_work_state_done(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "handoff_completed", 10_000, **{"Work/State": "holding"})
        self.assertEqual(self.work_state(), "holding")
        done = self.result(qc_cmd, "completed", 50_000, **{"Work/State": "done"})
        self.assertEqual(done.status, CommandResultReceipt.APPLIED, done.reason)
        self.assertEqual(self.work_state(), "done")
        self.result(tt_cmd, "container_picked_up", 10_000)
        self.result(tt_cmd, "handoff_completed", 10_000)

        qc_cmd.refresh_from_db()
        operation = qc_cmd.assignment.operation
        operation.refresh_from_db()
        self.assertEqual(qc_cmd.status, EquipmentCommand.COMPLETE)
        self.assertEqual(operation.status, ExecutionOperation.COMPLETE)
        self.assertEqual(Handoff.objects.get().status, Handoff.TRANSFERRED)
        self.assertEqual(
            self.state_events(),
            [("idle", "holding", 10_000), ("holding", "done", 50_000)],
        )
        before = self.snapshot()

        late = self.result(qc_cmd, "handoff_resumed", 55_000, **{"Work/State": "holding"})

        self.assert_informational(late)
        self.assertEqual(late.event, "handoff_resumed")
        self.assertEqual(self.work_state(), "done")
        self.assertEqual(self.snapshot(), before)

        # A QoS 1 redelivery of that late result is still a no-op.
        count = CommandResultReceipt.objects.count()
        again = _apply_command_result(late.raw_metrics, self.session)
        self.assertEqual(again.pk, late.pk)
        self.assertEqual(CommandResultReceipt.objects.count(), count)
        self.assertEqual(self.work_state(), "done")
        self.assertEqual(self.snapshot(), before)

    def test_handoff_resumed_before_completion_still_ends_waiting_for_tt(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "waiting_for_handoff", 15_000, **{"Work/State": "waiting_for_tt"})
        self.assertEqual(self.work_state(), "waiting_for_tt")

        resumed = self.result(qc_cmd, "handoff_resumed", 18_000, **{"Work/State": "holding"})

        self.assert_informational(resumed)
        self.assertEqual(self.work_state(), "holding")
        self.assertEqual(
            self.state_events(),
            [("idle", "waiting_for_tt", 15_000), ("waiting_for_tt", "holding", 18_000)],
        )
        self.assertEqual(Handoff.objects.get().status, Handoff.PENDING)

        transfer = self.result(qc_cmd, "handoff_completed", 40_000, **{"Work/State": "holding"})
        self.assertEqual(transfer.status, CommandResultReceipt.APPLIED, transfer.reason)
        done = self.result(qc_cmd, "completed", 50_000, **{"Work/State": "done"})
        self.assertEqual(done.status, CommandResultReceipt.APPLIED, done.reason)
        self.assertEqual(self.work_state(), "done")

    def test_every_terminal_state_ignores_every_informational_work_state_change(self):
        terminal = {EquipmentCommand.COMPLETE, EquipmentCommand.FAILED, EquipmentCommand.CANCELLED}
        self.assertEqual(TERMINAL_COMMAND_STATES, terminal)
        qc_cmd, tt, tt_cmd = self.run_h1()
        resumed = self.result(qc_cmd, "handoff_resumed", 10_000, **{"Work/State": "done"})
        self.assert_informational(resumed)
        self.assertEqual(self.work_state(), "done")

        for state in sorted(terminal):
            EquipmentCommand.objects.filter(pk=qc_cmd.pk).update(status=state)
            # Redelivering the earlier result is a duplicate and changes nothing.
            count = CommandResultReceipt.objects.count()
            again = _apply_command_result(resumed.raw_metrics, self.session)
            self.assertEqual(again.pk, resumed.pk)
            self.assertEqual(CommandResultReceipt.objects.count(), count)

            for event in sorted(INFORMATIONAL_EVENTS):
                with self.subTest(command_status=state, event=event):
                    before = self.snapshot()
                    receipt = self.result(qc_cmd, event, 55_000 + self.seq, **{"Work/State": "holding"})
                    self.assert_informational(receipt)
                    self.assertEqual(self.work_state(), "done")
                    self.assertEqual(self.snapshot(), before)

    def test_failed_and_cancelled_results_record_their_own_state_and_close_the_command(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        for event, state in (("failed", EquipmentCommand.FAILED), ("cancelled", EquipmentCommand.CANCELLED)):
            with self.subTest(event=event), transaction.atomic():
                closing = self.result(
                    qc_cmd, event, 50_000,
                    **{"Work/State": "done", "Command/Result/Reason": "test close"},
                )
                self.assertEqual(closing.status, CommandResultReceipt.APPLIED, closing.reason)
                qc_cmd.refresh_from_db()
                self.assertEqual(qc_cmd.status, state)
                self.assertEqual(self.work_state(), "done")
                before = self.snapshot()

                late = self.result(qc_cmd, "handoff_resumed", 55_000, **{"Work/State": "holding"})

                self.assert_informational(late)
                self.assertEqual(self.work_state(), "done")
                self.assertEqual(self.snapshot(), before)
                transaction.set_rollback(True)

    def test_every_open_state_still_records_informational_work_state(self):
        open_states = {EquipmentCommand.PENDING, EquipmentCommand.PUBLISHED, EquipmentCommand.ACKNOWLEDGED}
        self.assertEqual(
            {value for value, _ in EquipmentCommand.STATUS_CHOICES},
            open_states | TERMINAL_COMMAND_STATES,
        )
        qc_cmd, tt, tt_cmd = self.run_h1()
        for index, state in enumerate(sorted(open_states)):
            with self.subTest(command_status=state):
                EquipmentCommand.objects.filter(pk=qc_cmd.pk).update(status=state)
                waiting = self.result(
                    qc_cmd, "waiting_for_handoff", 15_000 + index * 10_000,
                    **{"Work/State": "waiting_for_tt"},
                )
                self.assert_informational(waiting)
                self.assertEqual(self.work_state(), "waiting_for_tt")
                resumed = self.result(
                    qc_cmd, "handoff_resumed", 16_000 + index * 10_000,
                    **{"Work/State": "holding"},
                )
                self.assert_informational(resumed)
                self.assertEqual(self.work_state(), "holding")

    def test_first_simulator_cancellation_after_operator_cancel_records_work_state(self):
        """TL #233 m-1: the operator closes the command before Godot confirms it."""
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "waiting_for_handoff", 15_000, **{"Work/State": "waiting_for_tt"})
        self.result(qc_cmd, "handoff_resumed", 18_000, **{"Work/State": "holding"})
        self.assertEqual(self.work_state(), "holding")

        apply_command_event(qc_cmd.pk, "cancelled", reason="operator", notify_che=True)

        qc_cmd.refresh_from_db()
        self.assertEqual(qc_cmd.status, EquipmentCommand.CANCELLED)
        self.assertEqual(self.work_state(), "holding")
        self.assertFalse(
            CommandResultReceipt.objects.filter(command=qc_cmd, event="cancelled").exists()
        )

        confirmation = self.result(qc_cmd, "cancelled", 20_000, **{"Work/State": "idle"})

        self.assertEqual(confirmation.status, CommandResultReceipt.APPLIED, confirmation.reason)
        self.assertEqual(self.work_state(), "idle")
        self.assertEqual(
            self.state_events(),
            [
                ("idle", "waiting_for_tt", 15_000),
                ("waiting_for_tt", "holding", 18_000),
                ("holding", "idle", 20_000),
            ],
        )
        qc_cmd.refresh_from_db()
        self.assertEqual(qc_cmd.status, EquipmentCommand.CANCELLED)
        before = self.snapshot()

        late = self.result(qc_cmd, "handoff_resumed", 21_000, **{"Work/State": "holding"})

        self.assert_informational(late)
        self.assertEqual(self.work_state(), "idle")
        self.assertEqual(self.snapshot(), before)
