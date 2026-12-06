"""QA-1 / D-103 #1 (F1): documenting test for a real (non-stuck) failure, OES side.

Source: D-056 design note v0.3, section 2.3 (F1) and section 5 invariant 10;
``03 Decisions.md`` D-103 #1. QA-1 owns this test; the recovery work is a
separate follow-up backlog card (shared with the OT-1 "no box-clearing cancel"
follow-up), so this file **pins today's behaviour on main 8e24cdf** and says
where it differs from the agreed target. It is not a fix and makes no product
decision.

Agreed target (D-103 #1 = A): a real failure (wrong block, invalid command,
any reason that is not ``SIMULATOR_FAILURE``) is **not** skipped. The order
ends as a visible failure with its reason. The slot is freed if the truck does
not have the box yet; otherwise **the box stays on its machine and an operator
decides** (full recovery per section 2.3: keep the box on the holding CHE in
all three systems, hold that CHE undispatchable, leave the order FAILED, give
an operator a tool).

Today (pinned here, every assertion marked TODAY):

* A generic ``failed`` goes through ``apply_command_event``: the failing CHE is
  marked **available** in OES (MiniTOS marks it unavailable on ``leg_failed``,
  see ``minitos_core/test_d103_real_failure.py``).
* ``abort_handoffs_for_operation`` (TL review B-2) cancels the pending hand-off
  and the **counterpart leg with a cancel DCMD**. After the TT pickup that
  counterpart is the TT that carries the box; Godot's TT cancel then clears the
  box (``test_headless_sim.gd`` ``_test_d103_f1_real_failure_box_cleared``).
* The cancelled counterpart is free in OES and can be offered new work, even
  though it still carries the box in MiniTOS.
* OES emits **one** ``leg_failed`` and nothing else to MiniTOS: no
  ``order_cancelled``, no event for the cancelled counterpart leg. The order
  ends **FAILED** in OES. Godot's ``cancelled`` answer to the cancel DCMD is an
  idempotent no-op (the command is already cancelled), so it never turns into
  ``order_cancelled``.

CANCELLED vs FAILED (QA check asked by section 2.3): on this path OES never
emits ``order_cancelled`` after ``leg_failed``, so the order ends FAILED in OES
and MiniTOS. An operator cancel through the OES command API cannot follow
either: the failed command is terminal (rejected) and the counterpart is
already cancelled (no-op). Only a direct MiniTOS ``order_cancelled`` (MES
callback) can follow; the MiniTOS test pins what that does.

The event lists asserted here are the input replayed by the MiniTOS test.
"""

from django.core.exceptions import ValidationError

from .models import (
    CommandResultReceipt,
    EquipmentCommand,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
)
from .services.dispatch import apply_command_event, dispatch_next_operation
from .test_handoffs import HandoffTestBase

# Real Godot reason codes (HeadlessSimulator.gd REASON_*), not SIMULATOR_FAILURE.
REASON_RTG_BLOCK_MISMATCH = "rtg_block_mismatch"
DETAIL_RTG_BLOCK_MISMATCH = "RTG does not serve block BLOCK01"
REASON_CONTAINER_VISIT_ID_MISSING = "container_visit_id_missing"


class D103RealFailureOesTests(HandoffTestBase):
    """F1 documenting test: a non-stuck failure before and after the TT pickup."""

    # One TT, so "the TT may be offered new work" is deterministic.
    tt_ids = (11,)

    def events_since(self, mark):
        return [
            (event.payload["data"]["event"], event.payload["data"].get("reason"))
            for event in OutboxEvent.objects.filter(
                schema="scms.execution.event.v1",
            ).order_by("created_at", "event_id")[mark:]
        ]

    def event_count(self):
        return OutboxEvent.objects.filter(schema="scms.execution.event.v1").count()

    def cancel_targets(self):
        return sorted(
            self.dcmd_metrics(cancel)["Command/CancelCommandId"]
            for cancel in EquipmentCommand.objects.filter(command_type="cancel")
        )

    def assert_no_cancel_ever_follows(self, failed_cmd, counterpart_cmd):
        """CANCELLED vs FAILED: nothing in OES turns the FAILED order into CANCELLED."""
        mark = self.event_count()
        # Godot answers the cancel DCMD with ``cancelled`` on the cancelled command.
        receipt = self.result(counterpart_cmd, "cancelled", 200_000,
                              **{"Command/Result/Reason": "LEG_FAILED"})
        # TODAY: applied (receipt kept), but the command is already CANCELLED,
        # so apply_command_event returns early and emits nothing.
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)
        # An operator cancel through the OES command API (notify_che=True) on
        # the already-cancelled counterpart is the idempotent no-op ...
        apply_command_event(counterpart_cmd.pk, "cancelled", reason="operator",
                            notify_che=True)
        # ... and on the failed command it is refused (terminal command).
        with self.assertRaisesMessage(ValidationError, "terminal command"):
            apply_command_event(failed_cmd.pk, "cancelled", reason="operator",
                                notify_che=True)
        self.assertEqual(self.events_since(mark), [], "TODAY: no order_cancelled after leg_failed")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.FAILED)

    def test_after_tt_pickup_rtg_block_mismatch_cancels_the_carrying_tt(self):
        """H2, box on the TT: RTG ``failed`` / rtg_block_mismatch (D-011)."""
        # Godot rejects an RTG leg for another block at DCMD receipt
        # (HeadlessSimulator.gd ``_rtg_leg_rejection``), so the RTG never acks.
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        dispatch_next_operation(self.order.pk)
        h2_cmd = self.command_for(tt, "assign_handoff")
        rtg_cmd = self.command_for(self.rtg)
        h1, h2 = Handoff.objects.order_by("created_at")
        self.assertEqual(h1.status, Handoff.TRANSFERRED)  # the TT has the box
        mark = self.event_count()

        receipt = self.result(rtg_cmd, "failed", 20_000, **{
            "Command/Result/Reason": REASON_RTG_BLOCK_MISMATCH,
            "Command/Result/Detail": DETAIL_RTG_BLOCK_MISMATCH,
        })
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)

        # Not skipped (target and today agree): no ExecutionSkip, no step_skipped.
        events = self.events_since(mark)
        self.assertNotIn("step_skipped", [name for name, _ in events])

        # The order ends FAILED with its reason (target and today agree).
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.FAILED)
        self.assertEqual(self.order.failure_reason, REASON_RTG_BLOCK_MISMATCH)
        rtg_op = self.order.operations.get(sequence=3)
        self.assertEqual(rtg_op.status, ExecutionOperation.FAILED)
        self.assertEqual(rtg_op.failure_detail, DETAIL_RTG_BLOCK_MISMATCH)

        # TODAY: exactly one leg_failed goes to MiniTOS; nothing for the TT leg.
        self.assertEqual(events, [("leg_failed", REASON_RTG_BLOCK_MISMATCH)])

        # TODAY: the failing RTG is available in OES (MiniTOS: unavailable).
        self.rtg.refresh_from_db()
        self.assertTrue(self.rtg.is_available)
        self.assertFalse(self.rtg.is_dispatched)

        # TODAY: B-2 cancels H2 and the carrying TT's leg with a cancel DCMD.
        # Target: the box stays on the TT, so no box-clearing cancel to the TT.
        h2.refresh_from_db()
        self.assertEqual(h2.status, Handoff.CANCELLED)
        self.assertEqual(h2.exception_reason, "LEG_FAILED")
        self.assertEqual(self.cancel_targets(), [str(tt_cmd.command_id)])
        tt_cmd.refresh_from_db()
        h2_cmd.refresh_from_db()
        self.assertEqual(tt_cmd.status, EquipmentCommand.CANCELLED)
        self.assertEqual(h2_cmd.status, EquipmentCommand.CANCELLED)
        self.assertEqual(
            self.order.operations.get(sequence=2).status, ExecutionOperation.CANCELLED,
        )

        # TODAY: the TT that still carries the box (MiniTOS) is free in OES and
        # is offered the next order. Target: held undispatchable.
        tt.refresh_from_db()
        self.assertTrue(tt.is_available)
        self.assertFalse(tt.is_dispatched)
        next_order = self.release(42)
        dispatch_next_operation(next_order.pk)
        self.assertEqual(next_order.operations.get(sequence=2).assignment.equipment, tt)

        self.assert_no_cancel_ever_follows(rtg_cmd, tt_cmd)

    def test_before_tt_pickup_qc_rejection_cancels_the_empty_tt(self):
        """H1, box still on the vessel: QC ``failed`` / container_visit_id_missing."""
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        tt = self.chosen_tt()
        tt_cmd = self.command_for(tt)
        mark = self.event_count()

        receipt = self.result(qc_cmd, "failed", 0, **{
            "Command/Result/Reason": REASON_CONTAINER_VISIT_ID_MISSING,
            "Command/Result/Detail": "qc_discharge requires Command/ContainerVisitId",
        })
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.FAILED)
        self.assertEqual(self.order.failure_reason, REASON_CONTAINER_VISIT_ID_MISSING)
        events = self.events_since(mark)
        self.assertEqual(events, [("leg_failed", REASON_CONTAINER_VISIT_ID_MISSING)])

        # TODAY: failing QC available in OES; the empty TT is cancelled (DCMD)
        # and freed. Before the pickup the TT holds no box, so this matches the
        # target except for the QC's availability (MiniTOS: unavailable).
        self.qc.refresh_from_db()
        self.assertTrue(self.qc.is_available)
        self.assertEqual(Handoff.objects.get().status, Handoff.CANCELLED)
        self.assertEqual(self.cancel_targets(), [str(tt_cmd.command_id)])
        tt.refresh_from_db()
        self.assertTrue(tt.is_available)
        self.assertFalse(tt.is_dispatched)

        self.assert_no_cancel_ever_follows(qc_cmd, tt_cmd)
