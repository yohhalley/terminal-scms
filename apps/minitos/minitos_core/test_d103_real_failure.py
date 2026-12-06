"""QA-1 / D-103 #1 (F1): documenting test for a real (non-stuck) failure, MiniTOS side.

Source: D-056 design note v0.3, section 2.3 (F1) and section 5 invariant 10;
``03 Decisions.md`` D-103 #1. This file **pins today's behaviour on main
8e24cdf**; the recovery work is a separate follow-up backlog card (shared with
the OT-1 "no box-clearing cancel" follow-up). It is not a fix and makes no
product decision.

Agreed target (D-103 #1 = A): the order ends as a visible failure with its
reason; the slot is freed if the truck does not have the box yet; otherwise
the box stays on its machine and an operator decides (section 2.3 recovery:
box on the holding CHE in all three systems, that CHE held undispatchable,
order left FAILED, an operator tool).

Input: the exact ``scms.execution.event.v1`` sequence OES emits today for the
same two cases, as pinned in ``apps/terminal-oes/execution/test_d103_real_failure.py``
(OES sends one ``leg_failed`` and nothing for the counterpart leg it cancels).

Today (assertions marked TODAY):

* ``leg_failed`` sets the order **FAILED**, the leg FAILED and the failing CHE
  **unavailable** (OES marks the same CHE available: mismatch).
* After the TT pickup the box **stays on the TT** in MiniTOS (``current_che``
  unchanged) and the planned slot stays reserved (BE-3). In Godot the box is
  gone (OES cancel DCMD to the TT, see ``test_headless_sim.gd``
  ``_test_d103_f1_real_failure_box_cleared``).
* The counterpart leg that OES cancelled is **not** cancelled here: its leg
  and CHE keep the last state OES sent (dispatched / working), while OES shows
  that CHE free and can give it new work.

CANCELLED vs FAILED: OES never sends ``order_cancelled`` after ``leg_failed``
on this path (pinned in the OES test), so the order ends **FAILED**. If an
``order_cancelled`` does arrive later (only possible through the MiniTOS MES
execution callback), today:

* after the TT pickup it is **refused** (``cancel_refused_in_transit``, D-049)
  and the order stays FAILED;
* before the TT pickup it is **accepted**: FAILED becomes **CANCELLED** and the
  FAILED leg is rewritten to CANCELLED. Whether a failed order may be cancelled
  afterwards is an open question for Yael (raised via the Tech Lead).
"""

from django.core.exceptions import ValidationError
from django.utils import timezone

from minitos_core.models import Che, ContainerVisit, Order, OrderLeg
from minitos_core.services import yard_planning
from minitos_core.services.order_execution import (
    CANCEL_REFUSED_IN_TRANSIT,
    apply_execution_event,
    release_order,
)
from minitos_core.test_discharge_planning import DischargePlanningTestBase
from minitos_core.test_yard_planning import drop_seeded_orders

REASON_RTG_BLOCK_MISMATCH = 'rtg_block_mismatch'
REASON_CONTAINER_VISIT_ID_MISSING = 'container_visit_id_missing'


class D103RealFailureMiniTosTests(DischargePlanningTestBase):
    def setUp(self):
        super().setUp()
        drop_seeded_orders()
        self.move_to_in_operation()
        self.order = self.discharge_orders().first()
        release_order(self.order.pk)
        self.order.refresh_from_db()
        self.legs = list(self.order.order_legs.order_by('sequence'))
        self.qc = Che.objects.get(name='QC01')
        self.tt = Che.objects.get(name='TT01')
        self.rtg = Che.objects.get(name='RTG01')
        self.slot = self.order.to_position.stack_position
        self.box = self.order.container_number

    def send(self, event, leg=None, che=None, **details):
        """One OES execution event, in the shape OES queues it."""
        return apply_execution_event(
            self.order.pk, event, leg_id=leg.pk if leg else None,
            che_id=che.pk if che else None, occurred_at=timezone.now(), details=details,
        )

    def refresh(self, *objects):
        for item in objects:
            item.refresh_from_db()

    def free_slot_pks(self):
        return [item.pk for item in yard_planning.free_yard_slots(self.slot.pile.storage_grid)]

    def test_after_tt_pickup_leg_failed_keeps_the_box_on_the_tt(self):
        """H2: OES sequence up to the RTG rejection (rtg_block_mismatch)."""
        qc_leg, tt_leg, rtg_leg = self.legs
        self.send('leg_dispatched', qc_leg, self.qc)
        self.send('leg_dispatched', tt_leg, self.tt)
        self.send('leg_started', qc_leg, self.qc)
        self.send('container_picked_up', qc_leg, self.qc, source='VESSEL',
                  container_visit_id=self.box.pk)
        self.send('leg_started', tt_leg, self.tt)
        self.send('container_transferred', tt_leg, self.tt,
                  from_che_id=self.qc.pk, to_che_id=self.tt.pk, container_visit_id=self.box.pk)
        self.send('leg_completed', qc_leg, self.qc)
        self.send('leg_dispatched', rtg_leg, self.rtg)
        self.refresh(self.box)
        self.assertEqual(self.box.current_che, self.tt)  # precondition: the TT has the box

        self.send('leg_failed', rtg_leg, self.rtg, reason=REASON_RTG_BLOCK_MISMATCH)

        self.refresh(self.order, self.box, self.slot, self.rtg, self.tt, rtg_leg, tt_leg)
        # Target and today agree: visible failure, box stays on its machine,
        # slot kept reserved (BE-3).
        self.assertEqual(self.order.status, Order.FAILED)
        self.assertEqual(rtg_leg.status, OrderLeg.FAILED)
        self.assertEqual(self.box.status, ContainerVisit.ON_EQUIPMENT)
        self.assertEqual(self.box.current_che, self.tt)
        self.assertTrue(self.slot.is_reserved)
        self.assertIsNone(self.slot.container_visit_id)
        self.assertNotIn(self.slot.pk, self.free_slot_pks())
        # TODAY: the failing RTG is unavailable here (OES: available).
        self.assertFalse(self.rtg.is_available)
        self.assertFalse(self.rtg.is_dispatched)
        # TODAY: OES cancelled the TT leg but sent nothing, so MiniTOS still has
        # the TT leg working and the TT dispatched (OES: TT free, offered new work).
        self.assertEqual(tt_leg.status, OrderLeg.WORKING)
        self.assertTrue(self.tt.is_dispatched)
        self.assertTrue(self.tt.working)
        self.assertFalse(self.tt.is_available)

        # CANCELLED vs FAILED: a later order_cancelled is refused (D-049).
        with self.assertRaises(ValidationError) as caught:
            self.send('order_cancelled')
        self.assertEqual(caught.exception.code, CANCEL_REFUSED_IN_TRANSIT)
        self.refresh(self.order, self.box, self.slot)
        self.assertEqual(self.order.status, Order.FAILED)
        self.assertEqual(self.box.current_che, self.tt)
        self.assertTrue(self.slot.is_reserved)

    def test_before_tt_pickup_leg_failed_frees_the_slot(self):
        """H1: OES sequence up to the QC rejection (container_visit_id_missing)."""
        qc_leg, tt_leg, _rtg_leg = self.legs
        self.send('leg_dispatched', qc_leg, self.qc)
        self.send('leg_dispatched', tt_leg, self.tt)
        box_status_before = self.box.status  # still on the vessel (seed status)
        self.assertIsNone(self.box.current_che)

        self.send('leg_failed', qc_leg, self.qc, reason=REASON_CONTAINER_VISIT_ID_MISSING)

        self.refresh(self.order, self.box, self.slot, self.qc, self.tt, qc_leg, tt_leg)
        # Target and today agree: visible failure, slot freed (box not on a truck).
        self.assertEqual(self.order.status, Order.FAILED)
        self.assertEqual(qc_leg.status, OrderLeg.FAILED)
        self.assertEqual(self.box.status, box_status_before)
        self.assertIsNone(self.box.current_che)
        self.assertFalse(self.slot.is_reserved)
        self.assertIn(self.slot.pk, self.free_slot_pks())
        # TODAY: failing QC unavailable here (OES: available).
        self.assertFalse(self.qc.is_available)
        # TODAY: the TT leg OES cancelled stays dispatched here (OES: TT free).
        self.assertEqual(tt_leg.status, OrderLeg.DISPATCHED)
        self.assertTrue(self.tt.is_dispatched)
        self.assertFalse(self.tt.is_available)

        # CANCELLED vs FAILED: a later order_cancelled is accepted today and
        # turns the FAILED order into CANCELLED (open question for Yael).
        self.send('order_cancelled')
        self.refresh(self.order, qc_leg, tt_leg, self.slot)
        self.assertEqual(self.order.status, Order.CANCELLED)
        self.assertEqual(qc_leg.status, OrderLeg.CANCELLED)
        self.assertEqual(tt_leg.status, OrderLeg.CANCELLED)
        self.assertFalse(self.slot.is_reserved)
