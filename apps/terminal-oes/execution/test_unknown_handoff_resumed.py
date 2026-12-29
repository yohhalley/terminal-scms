"""An unknown `Command/Result/Event` on an active QC leg is safe (D-152 T-QC).

Godot's T-QC change emits `Command/Result/Event = handoff_resumed` with
`Work/State = holding` when a truck arrives late, including on legacy
commands, and may land before OES S6 adds `handoff_resumed` to
`INFORMATIONAL_EVENTS`. Until then OES must not crash, must not change the
leg, order, equipment, work state or hand-off, and must still complete the leg
on the later `completed` result.
"""
from .models import (
    CommandResultReceipt,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
)
from .test_handoffs import HandoffTestBase

STATE_CHANGED_SCHEMA = "scms.equipment.state_changed.v1"


class UnknownHandoffResumedResultTests(HandoffTestBase):
    def snapshot_state(self):
        def rows(model, fields):
            return list(model.objects.order_by("pk").values_list(*fields))

        return {
            "commands": rows(EquipmentCommand, ["pk", "status", "acknowledged_at", "completed_at"]),
            "operations": rows(ExecutionOperation, ["pk", "status", "actual_start", "actual_end"]),
            "orders": rows(ExecutionOrder, ["pk", "status"]),
            "equipment": rows(EquipmentState, [
                "pk", "work_state", "working", "is_dispatched", "is_available",
            ]),
            "handoffs": rows(Handoff, ["pk", "status"]),
            "execution_events": list(
                OutboxEvent.objects.filter(schema="scms.execution.event.v1")
                .order_by("created_at", "event_id")
                .values_list("event_id", flat=True)
            ),
            "state_changed_events": OutboxEvent.objects.filter(schema=STATE_CHANGED_SCHEMA).count(),
        }

    def test_handoff_resumed_on_active_qc_leg_changes_nothing_and_leg_still_completes(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        # The QC picked the box and is waiting over the lane for a late truck.
        waiting = self.result(qc_cmd, "waiting_for_handoff", 15_000, **{"Work/State": "waiting_for_tt"})
        self.assertEqual(waiting.status, CommandResultReceipt.INFORMATIONAL)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "waiting_for_tt")
        qc_cmd.refresh_from_db()
        self.assertNotIn(
            qc_cmd.status,
            {EquipmentCommand.COMPLETE, EquipmentCommand.FAILED, EquipmentCommand.CANCELLED},
        )
        before = self.snapshot_state()
        receipts_before = CommandResultReceipt.objects.count()

        # Must not raise.
        receipt = self.result(qc_cmd, "handoff_resumed", 18_000, **{"Work/State": "holding"})

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt.event, "handoff_resumed")
        # The only trace is the stored receipt for the unknown result.
        self.assertEqual(CommandResultReceipt.objects.count(), receipts_before + 1)
        self.assertEqual(self.snapshot_state(), before)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "waiting_for_tt")

        # The truck arrives and the leg finishes normally.
        resumed_handoff = self.result(qc_cmd, "handoff_completed", 20_000)
        self.assertEqual(resumed_handoff.status, CommandResultReceipt.APPLIED)
        completed = self.result(qc_cmd, "completed", 20_000)
        self.assertEqual(completed.status, CommandResultReceipt.APPLIED)
        self.result(tt_cmd, "container_picked_up", 20_000)
        self.result(tt_cmd, "handoff_completed", 20_000)

        qc_cmd.refresh_from_db()
        self.assertEqual(qc_cmd.status, EquipmentCommand.COMPLETE)
        operation = qc_cmd.assignment.operation
        operation.refresh_from_db()
        self.assertEqual(operation.status, ExecutionOperation.COMPLETE)
        self.assertEqual(Handoff.objects.get().status, Handoff.TRANSFERRED)
        self.assertIn("leg_completed", self.business_events())
        self.assertFalse(
            CommandResultReceipt.objects.filter(
                command=qc_cmd, event="completed", status=CommandResultReceipt.REJECTED,
            ).exists()
        )

    def test_handoff_resumed_redelivery_is_a_no_op(self):
        from .services.sparkplug_runtime import _apply_command_result

        qc_cmd, tt, tt_cmd = self.run_h1()
        receipt = self.result(qc_cmd, "handoff_resumed", 18_000, **{"Work/State": "holding"})
        before = self.snapshot_state()
        count = CommandResultReceipt.objects.count()
        again = _apply_command_result(receipt.raw_metrics, self.session)
        self.assertEqual(again.pk, receipt.pk)
        self.assertEqual(CommandResultReceipt.objects.count(), count)
        self.assertEqual(self.snapshot_state(), before)
