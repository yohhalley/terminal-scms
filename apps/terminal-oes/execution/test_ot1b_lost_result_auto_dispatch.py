"""OT-1 (b) acceptance test, written before the feature (QA test first).

OT-1 (b): a quay-crane leg is left open when its results are lost, under
auto-dispatch ("Run scenario"). Sources (vault, Dev Team Notes):

* ``reviews/SME-OT-1-skip-edge-cases-2026-12-04.md`` §(b): after a W1 or W2
  hand-off skip, if the crane's ``handoff_completed`` and ``completed`` are
  lost, the truck's receiver result still transfers custody and emits
  ``step_skipped``; no cancel DCMD is sent; the crane command stays open and
  the crane stays dispatched (``skips.py`` module docstring,
  ``test_skip_results.SkipEdgeCaseTests.test_lost_giver_results_documented_outcome``).
* ``reviews/SME-postmerge-wave-bc3cd1b-2026-12-05.md`` #100 point 9 and
  ``reviews/SME-postmerge-wave-8e24cdf-2026-12-06.md`` point 9: in an auto
  run the QC stays dispatched and the run waits behind it with no message;
  the follow-up is an operator hint ("no result from QC01 since ...").
* ``Meeting Notes/2026-12-06 standup.md`` (Archer): OES surfaces "no result
  for N seconds" on a dispatched leg as an operator-visible hint, read-only
  (no state change, no contract bump unless needed). Wording: Rabbid. Design
  note: Archer, in ``Design/`` (not written yet on 8e24cdf).

What is pinned here:

1. ``OT1bTodayTests``: today's state on 8e24cdf (passes, and must keep
   passing under a read-only hint). This is the gap the hint must explain. Box 1 reaches the yard, TT and RTG go idle, but the
   order stays ``in_progress``, QC01 stays dispatched, box 2 is never
   dispatched, and the auto-dispatch status says ``running`` with no
   ``waiting_reason``.
2. ``OT1bOperatorHintTests.test_hint_names_the_crane_with_no_result``:
   the feature. After a long gap with no result from
   QC01 while its leg is dispatched, an operator-visible OES payload (the
   live equipment snapshot ``/equipment/live.json`` or the auto-dispatch
   status ``/equipment/auto-dispatch.json``) carries a hint that contains
   "no result" and names QC01. Only that common core of the two quoted forms
   is asserted. The surface, the exact wording and N are open (see the PR).
3. ``OT1bOperatorHintTests.test_no_hint_while_results_are_recent`` and
   ``test_reading_the_hint_changes_no_state`` (pass now, must keep passing):
   no hint on a healthy leg, and the hint is read-only (standup AC).
4. ``OT1bFreeTheCraneTests`` (``skip``): the SME card's step 2 (the crane leg
   closes once the receiver has transferred; QC01 free; box 2 dispatched).
   It conflicts with the standup's "read-only; no state change" scope, so it
   waits for a product decision and is skipped, not expected-failed.

Gap sizes: the last QC01 result is at sim 20 s; box 1 finishes at sim
1 250 s (more than twice the 600 s default command TTL), and the operator
reads are made one wall-clock hour later. Any N up to 20 minutes is covered.
"""

import unittest
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .models import EquipmentCommand, EquipmentState, ExecutionOrder, Handoff
from .services.auto_dispatch import auto_dispatch_sweep
from . import test_auto_dispatch as auto_tests
from .test_auto_dispatch import AutoDispatchTestBase

LIVE_URL_NAME = "equipment-live"
HINT_TOKEN = "no result"
LAST_QC_RESULT_MS = 20_000
BOX1_DONE_MS = 1_250_000
WALL_GAP = timedelta(hours=1)

DECISION_PENDING = (
    "OT-1 (b) product decision pending (Yael via TL): the SME card step 2 frees "
    "the crane once the receiver has transferred (state change); the 6 Dec "
    "standup scopes OT-1 (b) to a read-only operator hint (no state change)."
)


class OT1bBase(AutoDispatchTestBase):
    """Box 1 under auto mode (tcl-002.5); QC01's results after the skip are lost.

    Reuses the #114 helpers without inheriting (and so re-running) its tests;
    the class is not bound at module level, so the runner does not collect it here.
    """

    def setUp(self):
        super().setUp()
        self.session.contract_version = "tcl-002.5"
        self.session.save(update_fields=["contract_version"])

    def result(self, command, event, sim_ms, **extra):
        """Like process_sparkplug_message: raise the session clock, then apply (:575 then :577/:609)."""
        from execution.services.sparkplug_runtime import _advance_sim_clock
        _advance_sim_clock(self.session, {"Sim/TimeMs": sim_ms})
        return super().result(command, event, sim_ms, **extra)

    skip_metrics = auto_tests.AutoDispatchSkipInteractionTests.skip_metrics
    apply_counted = auto_tests.AutoDispatchSkipInteractionTests.apply_counted
    handoff_at = auto_tests.AutoDispatchSkipInteractionTests.handoff_at
    n_step_skipped = auto_tests.AutoDispatchSkipInteractionTests.n_step_skipped
    start_box1_h1 = auto_tests.AutoDispatchSkipInteractionTests.start_box1_h1

    def lose_qc_results_after_skip(self, wait="W1"):
        """H1 skip; QC01's handoff_completed and completed never arrive.

        W1: QC01 waits for the truck (absent truck, step tt_drive_to_source).
        W2: the truck waits for QC01 (absent crane, step qc_cycle).
        Returns ``(qc1, tt1, h1)`` after the receiver result is applied.
        """
        qc1, tt1 = self.start_box1_h1()
        h1 = self.handoff_at(self.box1, 0)
        if wait == "W1":
            skip = self.skip_metrics(tt1, h1.pk, "tt_drive_to_source", "W1",
                                     stuck_ms=LAST_QC_RESULT_MS)
            self.committed(qc1, "waiting_for_handoff", LAST_QC_RESULT_MS)
            self.committed(tt1, "arrived_at_source", 320_000, **skip)
        else:
            skip = self.skip_metrics(qc1, h1.pk, "qc_cycle", "W2", stuck_ms=30_000)
            self.committed(tt1, "arrived_at_source", 30_000)
            self.committed(tt1, "waiting_for_handoff", 30_000)
        receipt, _ = self.apply_counted(tt1, "handoff_completed", 330_000, **skip)
        self.assertEqual(receipt.status, "applied", receipt.reason)
        return qc1, tt1, self.handoff_at(self.box1, 0)

    def finish_box1_in_yard(self, tt1):
        """H2 and the RTG drop complete normally; box 1 is in the yard."""
        h2_cmd = self.assign_command(self.box1)
        rtg1 = self.leg_command(self.box1, 3)
        self.assertIsNotNone(h2_cmd)
        self.assertIsNotNone(rtg1)
        for command, event, ms in [
            (rtg1, "acknowledged", 330_000),
            (rtg1, "started", 330_000),
            (tt1, "arrived_at_destination", 400_000),
            (h2_cmd, "waiting_for_handoff", 400_000),
            (rtg1, "arrived_at_source", 410_000),
            (rtg1, "container_picked_up", 420_000),
            (h2_cmd, "handoff_completed", 420_000),
            (rtg1, "handoff_completed", 420_000),
            (tt1, "completed", 420_000),
            (rtg1, "container_dropped", BOX1_DONE_MS),
            (rtg1, "completed", BOX1_DONE_MS),
        ]:
            self.committed(command, event, ms)
        return rtg1

    def che_named(self, name):
        return EquipmentState.objects.get(site=self.site, name=name)

    def status(self):
        response = self.client.get(self.url, {"site_id": self.site.pk})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def live(self):
        response = self.client.get(reverse(LIVE_URL_NAME), {"site_id": self.site.pk})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def operator_reads(self, wall_gap=WALL_GAP):
        """(live QC01 entry, auto-dispatch status), read ``wall_gap`` later."""
        real_now = timezone.now
        with mock.patch("django.utils.timezone.now", side_effect=lambda: real_now() + wall_gap):
            live = self.live()
            status = self.status()
        qc_entry = next(e for e in live["equipment"] if e["code"] == "QC01")
        return qc_entry, status

    def hint_texts(self, qc_entry, status):
        """Every operator string that would carry an OT-1 (b) hint.

        Live: any string value in QC01's entry (the entry already names QC01).
        Status: any string in the payload that also names QC01.
        """
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for item in value.values():
                    yield from strings(item)
            elif isinstance(value, list):
                for item in value:
                    yield from strings(item)

        live_hits = [s for s in strings(qc_entry) if HINT_TOKEN in s.lower()]
        status_hits = [
            s for s in strings(status) if HINT_TOKEN in s.lower() and "QC01" in s
        ]
        return live_hits + status_hits

    def snapshot(self):
        return (
            list(EquipmentCommand.objects.order_by("pk").values_list("pk", "status")),
            list(EquipmentState.objects.order_by("pk").values_list(
                "pk", "is_dispatched", "is_available", "working")),
            list(ExecutionOrder.objects.order_by("pk").values_list("pk", "status")),
            list(Handoff.objects.order_by("pk").values_list("pk", "status")),
        )


class OT1bTodayTests(OT1bBase):
    """Today on 8e24cdf: the gap the hint has to explain (passes).

    State only, so these keep passing once a read-only hint lands. They assert
    nothing about wording (today QC01 still reads "Discharging <box> from the
    vessel" with the box already in the yard). If Yael picks the SME card's
    step 2 instead (free the crane), they flip together with
    ``OT1bFreeTheCraneTests``.
    """

    def assert_lost_qc_result_gap(self, wait):
        qc1, tt1, h1 = self.lose_qc_results_after_skip(wait)
        # SME card (b) step 1, unchanged: receiver transfers, one step_skipped, no cancel.
        self.assertEqual((h1.status, h1.synthetic), (Handoff.TRANSFERRED, True))
        self.assertEqual(self.n_step_skipped(), 1)
        self.assertEqual(EquipmentCommand.objects.filter(command_type="cancel").count(), 0)
        qc1.refresh_from_db()
        self.assertNotIn(qc1.status, {EquipmentCommand.COMPLETE, EquipmentCommand.CANCELLED})
        # The same order already goes on to the yard hand-off.
        self.finish_box1_in_yard(tt1)
        self.assertEqual(self.che_named("TT02").is_dispatched, False)
        self.assertEqual(self.che_named("RTG01").is_dispatched, False)
        # The gap: QC01 stays dispatched and unavailable, box 1 stays in progress,
        # box 2 is never dispatched, and the run reports "running" with no reason.
        qc = self.che_named("QC01")
        self.assertEqual((qc.is_dispatched, qc.is_available), (True, False))
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.IN_PROGRESS)
        self.assertFalse(
            EquipmentCommand.objects.filter(assignment__operation__order=self.box2).exists(),
        )
        qc_entry, status = self.operator_reads()
        self.assertEqual((status["state"], status["waiting_reason"]), ("running", None))
        self.assertEqual((status["active_orders"], status["remaining_orders"]), (1, 1))
        self.assertEqual(status["failures"], [])
        self.assertTrue(qc_entry["dispatched"])
        # No OES job closes the open leg: an hour later a sweep still dispatches nothing.
        real_now = timezone.now
        with mock.patch("django.utils.timezone.now", side_effect=lambda: real_now() + WALL_GAP):
            with self.captureOnCommitCallbacks(execute=True):
                result = auto_dispatch_sweep(self.site)
        self.assertEqual(result.dispatched_count, 0)
        qc1.refresh_from_db()
        self.assertNotIn(qc1.status, {EquipmentCommand.COMPLETE, EquipmentCommand.CANCELLED})
        self.assertTrue(self.che_named("QC01").is_dispatched)

    def test_w1_lost_qc_results_leave_the_run_waiting_with_no_message(self):
        self.assert_lost_qc_result_gap("W1")

    def test_w2_lost_qc_results_leave_the_run_waiting_with_no_message(self):
        self.assert_lost_qc_result_gap("W2")


class OT1bOperatorHintTests(OT1bBase):
    """The OT-1 (b) feature: a read-only operator hint (standup 6 Dec, Archer)."""

    def test_hint_names_the_crane_with_no_result(self):
        """After the gap, an operator-visible payload says "no result" and names QC01."""
        _, tt1, _ = self.lose_qc_results_after_skip("W1")
        self.finish_box1_in_yard(tt1)
        qc_entry, status = self.operator_reads()
        self.assertTrue(
            self.hint_texts(qc_entry, status),
            "No operator-visible 'no result' hint naming QC01 in /equipment/live.json "
            f"or /equipment/auto-dispatch.json. QC01 summary: "
            f"{qc_entry['current_action']['summary']!r}; status: "
            f"{status['state']!r}/{status['waiting_reason']!r}",
        )

    def test_no_hint_while_results_are_recent(self):
        """Guard: a healthy dispatched leg with a fresh result shows no hint."""
        qc1, tt1 = self.start_box1_h1()
        self.committed(qc1, "waiting_for_handoff", LAST_QC_RESULT_MS)
        qc_entry, status = self.operator_reads(wall_gap=timedelta(0))
        self.assertTrue(qc_entry["dispatched"])
        self.assertEqual(self.hint_texts(qc_entry, status), [])

    def test_reading_the_hint_changes_no_state(self):
        """Standup AC: read-only. Operator reads after the gap change nothing."""
        _, tt1, _ = self.lose_qc_results_after_skip("W1")
        self.finish_box1_in_yard(tt1)
        before = self.snapshot()
        self.operator_reads()
        self.operator_reads(wall_gap=2 * WALL_GAP)
        self.assertEqual(self.snapshot(), before)


@unittest.skip(DECISION_PENDING)
class OT1bFreeTheCraneTests(OT1bBase):
    """SME card OT-1 (b) step 2. Skipped until Yael decides (see DECISION_PENDING)."""

    def test_crane_leg_closes_once_the_receiver_has_transferred(self):
        qc1, tt1, _ = self.lose_qc_results_after_skip("W1")
        qc1.refresh_from_db()
        self.assertEqual(qc1.status, EquipmentCommand.COMPLETE)
        qc = self.che_named("QC01")
        self.assertEqual((qc.is_dispatched, qc.is_available), (False, True))
        self.assertTrue(
            EquipmentCommand.objects.filter(
                assignment__operation__order=self.box2,
                assignment__equipment__name="QC01",
            ).exists(),
            "Box 2 H1 is not dispatched to QC01 under auto mode.",
        )
        self.assertEqual(EquipmentCommand.objects.filter(command_type="cancel").count(), 0)
        self.finish_box1_in_yard(tt1)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.COMPLETE)
