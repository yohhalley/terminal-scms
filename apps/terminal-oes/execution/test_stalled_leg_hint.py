"""OT-1 (b): the read-only "No result" operator hint (design note v0.2).

Unit level (``StalledLegUnitTests``): the threshold setting, the per-kind
override, the Waiting flag, the exact boundary and Rabbid Racoon's wording.

View level (``StalledLegHintTests``): ``GET /equipment/live.json`` and
``GET /equipment/auto-dispatch.json`` on real dispatched legs:

* under, at and over N; cleared by a result; a rejected receipt does not clear;
* the sim clock, never the wall clock; a paused or stopped sim;
* separate from Stale, the no-show and the stall skip;
* Waiting lines are hinted by default (and the flag that turns that off);
* a parked truck (arrived, next step still planned) gets no hint, but the
  inverse cases still do: no later step, a later step that is not planned,
  a later planned step of another order, only an earlier planned step, or
  an arrival that is not the latest receipt (QA #127 S-1 / probes P2–P6);
* a parked truck reads "Waiting for next job since HH:MM" in the Site's
  zone, not "Driving with {box}" (QA #127 m-2);
* the setting and the per-kind override;
* additive JSON keys only; read only (no writes, no events, no state change).
"""

import re
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import (
    CommandResultReceipt,
    DispatchAssignment,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
    SimulationSession,
)
from .services import stalled_leg
from .services.dispatch import dispatch_next_operation
from .test_handoffs import CONTAINER, HandoffTestBase
from .test_skip_results import SkipTestBase

LIVE_URL = "/equipment/live.json"
AUTO_URL = "/equipment/auto-dispatch.json"

# current_action keys before OT-1 (b); they must keep their names and meaning.
OLD_ACTION_KEYS = {
    "status", "summary", "tag", "order_id", "container_number", "step_number",
    "total_steps", "handoff_partner", "handoff_role", "started_at",
    "command_type", "command_status", "idle_since",
}
NEW_ACTION_KEYS = {
    "no_result", "no_result_badge", "no_result_summary", "no_result_detail",
    "no_result_for_sim_s", "no_result_since_sim_ms", "no_result_since",
}
OLD_ROW_KEYS = {
    "id", "tos_che_id", "code", "name", "type", "site_id", "site_code",
    "enterprise_code", "powered_on", "working", "available", "dispatched",
    "in_maintenance", "override", "manual_override_at", "manual_override_by",
    "state_source", "device_connected", "data_valid", "connected", "stale",
    "last_seen", "latitude", "longitude", "heading", "speed_mps", "fuel_level",
    "energy_level", "simulation_session_id", "current_action",
}
OLD_AUTO_KEYS = {
    "site_id", "site_code", "auto_dispatch_enabled", "state", "waiting_reason",
    "simulation_running", "remaining_orders", "active_orders", "completed_orders",
    "failed_orders", "dispatch_rejected_orders", "cancelled_orders", "failures",
}
THREE_MINUTES_MS = 180_000


class StalledLegUnitTests(SimpleTestCase):
    def test_default_is_three_times_the_sixty_second_cycle(self):
        self.assertEqual(stalled_leg.DEFAULT_SECONDS, 180)
        self.assertEqual(stalled_leg.threshold_seconds("QC"), 180)
        self.assertEqual(stalled_leg.threshold_seconds("TT"), 180)
        self.assertEqual(stalled_leg.threshold_seconds("RTG"), 180)

    def test_by_kind_is_the_primary_config(self):
        self.assertEqual(
            stalled_leg.threshold_seconds("QC"), 180,
        )
        # A listed kind keeps its own limit when the fallback moves.
        with override_settings(STALLED_LEG_HINT_SECONDS=90):
            self.assertEqual(stalled_leg.threshold_seconds("QC"), 180)
            self.assertEqual(stalled_leg.threshold_seconds("TT"), 180)
            self.assertEqual(stalled_leg.threshold_seconds("RTG"), 180)
        # An unlisted kind uses the fallback.
        with override_settings(
            STALLED_LEG_HINT_SECONDS=90,
            STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 180},
        ):
            self.assertEqual(stalled_leg.threshold_seconds("QC"), 180)
            self.assertEqual(stalled_leg.threshold_seconds("TT"), 90)
            self.assertEqual(stalled_leg.threshold_seconds("YK"), 90)
            self.assertEqual(stalled_leg.threshold_seconds(None), 90)

    @override_settings(STALLED_LEG_HINT_SECONDS=90, STALLED_LEG_HINT_SECONDS_BY_KIND={})
    def test_the_fallback_applies_when_no_kind_is_listed(self):
        for kind in ("QC", "TT", "RTG", None):
            self.assertEqual(stalled_leg.threshold_seconds(kind), 90)

    @override_settings(STALLED_LEG_HINT_SECONDS=0, STALLED_LEG_HINT_SECONDS_BY_KIND={})
    def test_zero_or_less_switches_the_hint_off(self):
        self.assertIsNone(stalled_leg.threshold_seconds("QC"))
        self.assertFalse(stalled_leg.is_overdue("QC", 10**9, waiting=False))
        with override_settings(STALLED_LEG_HINT_SECONDS=-5, STALLED_LEG_HINT_SECONDS_BY_KIND={}):
            self.assertIsNone(stalled_leg.threshold_seconds("QC"))

    @override_settings(STALLED_LEG_HINT_SECONDS="not a number", STALLED_LEG_HINT_SECONDS_BY_KIND={})
    def test_a_bad_value_switches_the_hint_off_instead_of_raising(self):
        self.assertIsNone(stalled_leg.threshold_seconds("QC"))

    @override_settings(STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 120, "RTG": 0})
    def test_per_kind_override_wins_and_zero_switches_that_kind_off(self):
        self.assertEqual(stalled_leg.threshold_seconds("QC"), 120)
        self.assertEqual(stalled_leg.threshold_seconds("qc"), 120)
        self.assertEqual(stalled_leg.threshold_seconds("TT"), 180)
        self.assertIsNone(stalled_leg.threshold_seconds("RTG"))

    def test_the_exact_boundary_counts(self):
        self.assertFalse(stalled_leg.is_overdue("QC", 179_999, waiting=False))
        self.assertTrue(stalled_leg.is_overdue("QC", 180_000, waiting=False))
        self.assertTrue(stalled_leg.is_overdue("QC", 180_001, waiting=False))
        self.assertFalse(stalled_leg.is_overdue("QC", None, waiting=False))

    def test_waiting_lines_are_hinted_unless_the_flag_is_off(self):
        self.assertFalse(stalled_leg.is_overdue("TT", 179_999, waiting=True))
        self.assertTrue(stalled_leg.is_overdue("TT", 180_000, waiting=True))
        with override_settings(STALLED_LEG_HINT_ON_WAITING=False):
            self.assertFalse(stalled_leg.is_overdue("TT", 10**9, waiting=True))

    def test_elapsed_never_goes_negative_and_needs_both_clocks(self):
        self.assertEqual(stalled_leg.elapsed_ms(5_000, 2_000), 3_000)
        self.assertEqual(stalled_leg.elapsed_ms(1_000, 2_000), 0)
        self.assertIsNone(stalled_leg.elapsed_ms(None, 2_000))
        self.assertIsNone(stalled_leg.elapsed_ms(5_000, None))

    def test_elapsed_text(self):
        self.assertEqual(stalled_leg.elapsed_text(200), "3 min 20 s")
        self.assertEqual(stalled_leg.elapsed_text(180), "3 min")
        self.assertEqual(stalled_leg.elapsed_text(45), "45 s")

    def test_action_verbs_are_the_pol2_verbs_in_lower_case(self):
        self.assertEqual(stalled_leg.action_verb("Discharging", None), "discharging")
        self.assertEqual(stalled_leg.action_verb("Driving", "receiver"), "driving")
        self.assertEqual(stalled_leg.action_verb("Hand-off", "giver"), "handing over")
        self.assertEqual(stalled_leg.action_verb("Hand-off", "receiver"), "receiving")

    def test_wording_is_rabbids(self):
        since = datetime(2026, 12, 6, 10, 14, 5, tzinfo=dt_timezone.utc)
        fields = stalled_leg.no_result_fields(
            machine="QC01", tag="Discharging", role="giver", order_id=12,
            container="TEST1234567", elapsed=200_000, since_sim_ms=7_000, since_wall=since,
        )
        self.assertEqual(fields["no_result_badge"], "No result")
        self.assertEqual(fields["no_result_summary"], "No result since 10:14 UTC")
        self.assertEqual(
            fields["no_result_detail"],
            "QC01: no result for 3 min 20 s on TEST1234567 (order #12), discharging. "
            "Last progress 10:14 UTC.",
        )
        self.assertEqual(fields["no_result_for_sim_s"], 200)
        self.assertEqual(fields["no_result_since_sim_ms"], 7_000)
        self.assertEqual(fields["no_result_since"], "2026-12-06T10:14:05.000000Z")
        self.assertEqual(set(fields), set(stalled_leg.NO_RESULT_OFF))

    def test_wording_without_a_container_omits_the_on_part(self):
        fields = stalled_leg.no_result_fields(
            machine="TT01", tag="Driving", role=None, order_id=3, container="",
            elapsed=180_000, since_sim_ms=0,
            since_wall=datetime(2026, 12, 6, 9, 0, tzinfo=dt_timezone.utc),
        )
        self.assertEqual(
            fields["no_result_detail"],
            "TT01: no result for 3 min (order #3), driving. Last progress 09:00 UTC.",
        )

    def test_off_fields_are_all_null_or_false(self):
        self.assertEqual(
            {k: v for k, v in stalled_leg.NO_RESULT_OFF.items() if v not in (None, False)},
            {},
        )


class StalledLegBase(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="dispatcher", password="x")
        self.client.force_login(self.user)

    def set_sim(self, ms):
        """The simulator clock, as ``_advance_sim_clock`` would raise it."""
        SimulationSession.objects.filter(pk=self.session.pk).update(last_sim_time_ms=ms)
        self.session.refresh_from_db()

    def rows(self):
        body = self.client.get(LIVE_URL).json()
        return {row["name"]: row for row in body["equipment"]}

    def action(self, name):
        return self.rows()[name]["current_action"]

    def auto(self):
        return self.client.get(AUTO_URL, {"site_id": self.site.pk}).json()

    def start_qc(self):
        """Dispatch H1 and start the QC leg at sim 0 (acknowledged, started)."""
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        self.result(qc_cmd, "acknowledged", 0)
        self.result(qc_cmd, "started", 0)
        # The truck reported later, so only the QC is overdue at 180 s.
        tt_cmd = self.command_for(self.chosen_tt())
        self.result(tt_cmd, "acknowledged", 150_000)
        self.result(tt_cmd, "started", 150_000)
        return qc_cmd


class StalledLegHintTests(StalledLegBase):
    def test_under_the_threshold_there_is_no_hint(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS - 1)
        qc = self.action("QC01")
        self.assertFalse(qc["no_result"])
        for key in NEW_ACTION_KEYS - {"no_result"}:
            self.assertIsNone(qc[key], key)

    def test_at_the_exact_boundary_the_hint_is_on_with_rabbids_wording(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        qc = self.action("QC01")
        started = CommandResultReceipt.objects.get(
            command=self.command_for(self.qc), event="started",
        )
        clock = stalled_leg.clock_label(started.received_at)
        self.assertTrue(qc["no_result"])
        self.assertEqual(qc["no_result_badge"], "No result")
        self.assertEqual(qc["no_result_summary"], f"No result since {clock}")
        self.assertEqual(
            qc["no_result_detail"],
            f"QC01: no result for 3 min on {CONTAINER} (order #41), discharging. "
            f"Last progress {clock}.",
        )
        self.assertEqual(qc["no_result_for_sim_s"], 180)
        self.assertEqual(qc["no_result_since_sim_ms"], 0)
        self.assertTrue(qc["no_result_since"].endswith("Z"))
        # The job line underneath is untouched.
        self.assertEqual(qc["tag"], "Discharging")
        self.assertEqual(qc["summary"], f"Discharging {CONTAINER} from the vessel")

    def test_over_the_threshold_reports_the_elapsed_sim_seconds(self):
        self.start_qc()
        self.set_sim(200_000)
        qc = self.action("QC01")
        self.assertTrue(qc["no_result"])
        self.assertEqual(qc["no_result_for_sim_s"], 200)
        self.assertIn("no result for 3 min 20 s", qc["no_result_detail"])

    def test_a_result_clears_the_hint_and_restarts_the_clock(self):
        qc_cmd = self.start_qc()
        self.set_sim(200_000)
        self.assertTrue(self.action("QC01")["no_result"])
        self.result(qc_cmd, "container_picked_up", 190_000, **{"Command/Result/Source": "VESSEL"})
        cleared = self.action("QC01")
        self.assertFalse(cleared["no_result"])
        self.assertIsNone(cleared["no_result_detail"])
        self.set_sim(190_000 + THREE_MINUTES_MS - 1)
        self.assertFalse(self.action("QC01")["no_result"])
        self.set_sim(190_000 + THREE_MINUTES_MS)
        again = self.action("QC01")
        self.assertTrue(again["no_result"])
        self.assertEqual(again["no_result_since_sim_ms"], 190_000)
        self.assertEqual(again["no_result_for_sim_s"], 180)

    def test_a_rejected_receipt_is_not_progress(self):
        qc_cmd = self.start_qc()
        CommandResultReceipt.objects.create(
            result_id="00000000-0000-4000-8000-0000000000aa", command=qc_cmd,
            simulation_session=self.session, event="container_picked_up",
            status=CommandResultReceipt.REJECTED, reason="test", sim_time_ms=170_000,
        )
        self.set_sim(THREE_MINUTES_MS)
        qc = self.action("QC01")
        self.assertTrue(qc["no_result"])
        self.assertEqual(qc["no_result_since_sim_ms"], 0)

    def test_telemetry_alone_is_not_a_result(self):
        """last_seen_at keeps moving while the job result is missing."""
        self.start_qc()
        EquipmentState.objects.filter(pk=self.qc.pk).update(last_seen_at=timezone.now())
        self.set_sim(THREE_MINUTES_MS)
        row = self.rows()["QC01"]
        self.assertFalse(row["stale"])
        self.assertTrue(row["current_action"]["no_result"])

    def test_a_leg_with_no_result_yet_counts_from_its_issue_time_on_the_sim_clock(self):
        self.set_sim(50_000)
        dispatch_next_operation(self.order.pk)  # QC01 + TT, no result at all yet
        self.set_sim(50_000 + THREE_MINUTES_MS - 1)
        self.assertFalse(self.action("QC01")["no_result"])
        self.set_sim(50_000 + THREE_MINUTES_MS)
        qc = self.action("QC01")
        self.assertTrue(qc["no_result"])
        self.assertEqual(qc["no_result_since_sim_ms"], 50_000)
        self.assertIn("assigned", qc["no_result_detail"])
        self.assertEqual(qc["tag"], "Assigned")

    def test_a_leg_that_cannot_be_placed_on_the_sim_clock_gets_no_hint(self):
        qc_cmd = self.start_qc()
        CommandResultReceipt.objects.filter(command=qc_cmd).update(sim_time_ms=None)
        EquipmentCommand.objects.filter(pk=qc_cmd.pk).update(expires_at_sim_ms=None)
        self.set_sim(10**9)
        self.assertFalse(self.action("QC01")["no_result"])

    # --- the sim clock: never wall time; paused and stopped ---------------
    def test_a_paused_sim_does_not_trip_the_hint_however_long_the_wall_clock_runs(self):
        qc_cmd = self.start_qc()
        self.set_sim(100_000)
        long_ago = timezone.now() - timedelta(hours=3)
        CommandResultReceipt.objects.filter(command=qc_cmd).update(received_at=long_ago)
        EquipmentCommand.objects.filter(pk=qc_cmd.pk).update(created_at=long_ago)
        qc = self.action("QC01")
        self.assertFalse(qc["no_result"])  # 100 s of sim time, 3 h of wall time
        # Resumed: sim time moves, and only then does it trip.
        self.set_sim(THREE_MINUTES_MS)
        self.assertTrue(self.action("QC01")["no_result"])

    def test_sim_time_running_fast_trips_it_in_a_second_of_wall_time(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)  # just now, in wall time
        self.assertTrue(self.action("QC01")["no_result"])

    def test_the_hint_stays_on_while_the_sim_is_paused_and_never_goes_backwards(self):
        self.start_qc()
        self.set_sim(250_000)
        first = self.action("QC01")
        self.assertEqual(first["no_result_for_sim_s"], 250)
        self.assertEqual(self.action("QC01")["no_result_for_sim_s"], 250)

    def test_a_stopped_session_shows_no_hint(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        SimulationSession.objects.filter(pk=self.session.pk).update(
            actual_state=SimulationSession.STOPPED,
        )
        self.assertFalse(self.action("QC01")["no_result"])

    # --- separate from Stale, no-show and stall skip ----------------------
    def test_stale_and_no_result_are_independent(self):
        self.start_qc()
        old = timezone.now() - timedelta(seconds=600)
        EquipmentState.objects.filter(pk=self.qc.pk).update(last_seen_at=old)
        self.set_sim(10_000)
        row = self.rows()["QC01"]
        self.assertTrue(row["stale"])
        self.assertFalse(row["current_action"]["no_result"])  # stale, but not overdue
        self.set_sim(THREE_MINUTES_MS)
        row = self.rows()["QC01"]
        self.assertTrue(row["stale"])
        self.assertTrue(row["current_action"]["no_result"])  # both at once
        with override_settings(EQUIPMENT_STALE_SECONDS=10**6):
            row = self.rows()["QC01"]
        self.assertFalse(row["stale"])
        self.assertTrue(row["current_action"]["no_result"])  # the stale setting does not move N

    def test_the_no_show_and_stall_timeouts_do_not_move_n(self):
        self.start_qc()
        SimulationSession.objects.filter(pk=self.session.pk).update(
            tt_no_show_timeout_s=30, qc_no_show_timeout_s=30, rtg_no_show_timeout_s=30,
            leg_stall_timeout_s=60, command_ttl_s=60,
        )
        self.set_sim(THREE_MINUTES_MS - 1)
        self.assertFalse(self.action("QC01")["no_result"])
        self.set_sim(THREE_MINUTES_MS)
        self.assertTrue(self.action("QC01")["no_result"])
        with override_settings(STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 300, "TT": 180, "RTG": 180}):
            self.assertFalse(self.action("QC01")["no_result"])  # only its own setting does

    # --- Waiting lines ----------------------------------------------------
    def test_a_waiting_line_is_hinted_by_default(self):
        qc_cmd, tt, tt_cmd = self.run_h1(tt_ready_ms=12_000)
        self.set_sim(12_000 + THREE_MINUTES_MS - 1)
        self.assertFalse(self.action(tt.name)["no_result"])
        self.set_sim(12_000 + THREE_MINUTES_MS)
        waiting = self.action(tt.name)
        self.assertEqual(waiting["tag"], "Waiting")
        self.assertTrue(waiting["no_result"])
        self.assertEqual(waiting["no_result_since_sim_ms"], 12_000)
        qc = self.action("QC01")  # the QC reported nothing after picking up
        self.assertTrue(qc["no_result"])
        self.assertNotEqual(qc["tag"], "Waiting")

    @override_settings(STALLED_LEG_HINT_ON_WAITING=False)
    def test_the_waiting_flag_off_leaves_the_waiting_line_unhinted(self):
        qc_cmd, tt, tt_cmd = self.run_h1(tt_ready_ms=12_000)
        self.set_sim(1_000_000)  # far past N, hand-off still pending
        waiting = self.action(tt.name)
        self.assertEqual(waiting["tag"], "Waiting")
        self.assertFalse(waiting["no_result"])
        qc = self.action("QC01")
        self.assertTrue(qc["no_result"])
        self.assertNotEqual(qc["tag"], "Waiting")

    def test_a_truck_parked_at_the_block_lane_before_the_next_dispatch_gets_no_hint(self):
        # It has reported arrived_at_destination and waits for OES to dispatch
        # the next leg: "No result" would name the wrong cause (SME D-021).
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        self.set_sim(30_000 + 10 * THREE_MINUTES_MS)  # H2 still not dispatched
        self.assertFalse(self.action(tt.name)["no_result"])
        with override_settings(STALLED_LEG_HINT_ON_WAITING=False):
            self.assertFalse(self.action(tt.name)["no_result"])
        # Not in the auto-run status either.
        self.assertFalse(self.auto()["no_result"])
        self.assertEqual(self.auto()["no_result_equipment"], [])

    def _set_site_zone(self, name):
        self.site.snapshot_payload = {"location": {"id": 1, "name": "T", "timezone": name}}
        self.site.save(update_fields=["snapshot_payload"])

    def _set_arrival_wall(self, command, when):
        CommandResultReceipt.objects.filter(
            command=command, event="arrived_at_destination",
        ).update(received_at=when)

    def test_a_parked_truck_reads_waiting_for_next_job_since_site_time(self):
        # QA #127 m-2: not "Driving with {box}". HH:MM is the arrival result
        # in the Site's zone, with no "UTC" suffix.
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        arrived_at = datetime(2026, 12, 7, 8, 51, tzinfo=dt_timezone.utc)
        self._set_arrival_wall(tt_cmd, arrived_at)
        self._set_site_zone("Europe/Madrid")
        self.set_sim(30_000 + 10 * THREE_MINUTES_MS)
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Waiting")
        # D-120: the parked truck here is laden and waits for the RTG.
        self.assertEqual(action["summary"], "Waiting for RTG01 with QZXU1234568 since 09:51")
        self.assertNotIn("UTC", action["summary"])
        self.assertNotIn("Driving", action["summary"])
        self.assertNotIn("Running", action["summary"])
        self.assertFalse(action["no_result"])

    def test_a_parked_truck_uses_the_utc_clock_without_a_utc_suffix_when_the_site_has_no_zone(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        self._set_arrival_wall(
            tt_cmd, datetime(2026, 12, 7, 8, 51, tzinfo=dt_timezone.utc),
        )
        # HandoffTestBase sites have no snapshot zone, so site_zone falls back to UTC.
        self.set_sim(30_000 + THREE_MINUTES_MS)
        action = self.action(tt.name)
        self.assertEqual(action["summary"], "Waiting for RTG01 with QZXU1234568 since 08:51")
        self.assertNotIn("UTC", action["summary"])

    def test_the_parked_truck_line_is_the_same_with_auto_dispatch_on_or_off(self):
        from .models import SiteProjection
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        self._set_arrival_wall(
            tt_cmd, datetime(2026, 12, 7, 8, 51, tzinfo=dt_timezone.utc),
        )
        self._set_site_zone("Europe/Madrid")
        self.set_sim(30_000 + THREE_MINUTES_MS)
        expected = ("Waiting", "Waiting for RTG01 with QZXU1234568 since 09:51")
        for enabled in (False, True):
            SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=enabled)
            action = self.action(tt.name)
            self.assertEqual((action["tag"], action["summary"]), expected, enabled)

    def test_a_truck_still_driving_to_the_block_keeps_the_loaded_line(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        # Arrived at the quay, not yet at the block: still the G2 loaded line.
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Driving")
        self.assertIn("Driving", action["summary"])
        self.assertNotIn("Waiting for next job", action["summary"])

    def test_a_quay_hand_off_wait_is_not_rewritten_as_waiting_for_next_job(self):
        # arrived_at_destination at the quay, partner not yet there: keep the
        # hand-off line, even though a later step of the order is still planned.
        dispatch_next_operation(self.order.pk)
        tt = self.chosen_tt()
        tt_cmd = self.command_for(tt)
        self.result(tt_cmd, "acknowledged", 0)
        self.result(tt_cmd, "started", 0)
        self.result(tt_cmd, "arrived_at_destination", 12_000)
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Waiting")
        self.assertTrue(action["summary"].startswith("Waiting for QC01"), action["summary"])
        self.assertNotIn("Waiting for next job", action["summary"])

    def _arrive_at_the_block(self):
        """TT has reported arrived_at_destination; H2 is still planned."""
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        return tt, tt_cmd

    # --- suppression is only for a truly parked truck (QA #127 S-1, P2–P6) --
    def test_an_arrived_truck_with_no_later_step_is_hinted(self):
        # P2: the TT leg is made the last leg of the order.
        tt, _ = self._arrive_at_the_block()
        self.order.operations.filter(sequence=3).update(sequence=0)
        self.set_sim(30_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"])

    def _arrived_with_later_step_status(self, status):
        tt, _ = self._arrive_at_the_block()
        self.order.operations.filter(sequence=3).update(status=status)
        self.set_sim(30_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"], status)

    def test_an_arrived_truck_is_hinted_when_the_later_step_is_dispatched(self):
        # P3a
        self._arrived_with_later_step_status(ExecutionOperation.DISPATCHED)

    def test_an_arrived_truck_is_hinted_when_the_later_step_is_working(self):
        # P3b
        self._arrived_with_later_step_status(ExecutionOperation.WORKING)

    def test_an_arrived_truck_is_hinted_when_the_later_step_is_blocked(self):
        # P3c
        self._arrived_with_later_step_status(ExecutionOperation.BLOCKED)

    def test_an_arrived_truck_is_hinted_when_the_later_step_is_complete(self):
        # P3d
        self._arrived_with_later_step_status(ExecutionOperation.COMPLETE)

    def test_a_later_planned_step_of_another_order_does_not_suppress_the_hint(self):
        # P4: this truck's own later step is not planned; another order still is.
        tt, _ = self._arrive_at_the_block()
        other = self.release(42)
        self.assertTrue(other.operations.filter(sequence=3, status="planned").exists())
        self.order.operations.filter(sequence=3).update(status=ExecutionOperation.DISPATCHED)
        self.set_sim(30_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"])

    def test_only_an_earlier_planned_step_does_not_suppress_the_hint(self):
        # P5
        tt, _ = self._arrive_at_the_block()
        self.order.operations.filter(sequence=3).update(status=ExecutionOperation.DISPATCHED)
        self.order.operations.filter(sequence=1).update(status=ExecutionOperation.PLANNED)
        self.set_sim(30_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"])

    def test_an_arrival_that_is_not_the_latest_receipt_is_hinted(self):
        # P6: a later, non-arrival receipt means the truck has not finished reporting.
        tt, tt_cmd = self._arrive_at_the_block()
        self.result(tt_cmd, "waiting_for_handoff", 40_000)
        self.set_sim(40_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"])

    # --- settings ---------------------------------------------------------
    def test_the_setting_moves_n(self):
        # QC only: start_qc also starts the TT at 150 s, which would pin "now"
        # at 150 s when the session clock is set below that.
        dispatch_next_operation(self.order.pk)
        self.result(self.command_for(self.qc), "acknowledged", 0)
        self.result(self.command_for(self.qc), "started", 0)
        self.set_sim(60_000)
        self.assertFalse(self.action("QC01")["no_result"])
        # QC is listed in the primary config, so only its kind entry moves N.
        with override_settings(STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 60, "TT": 180, "RTG": 180}):
            qc = self.action("QC01")
            self.assertTrue(qc["no_result"])
            self.assertEqual(qc["no_result_for_sim_s"], 60)
        with override_settings(STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 0, "TT": 180, "RTG": 180}):
            self.assertFalse(self.action("QC01")["no_result"])

    def test_the_per_kind_override_moves_n_for_that_kind_only(self):
        qc_cmd, tt, tt_cmd = self.run_h1(tt_ready_ms=1_000)
        self.result(tt_cmd, "container_picked_up", 1_000)  # TT progress, not waiting-only
        self.set_sim(150_000)
        with override_settings(STALLED_LEG_HINT_SECONDS_BY_KIND={"QC": 120}):
            self.assertTrue(self.action("QC01")["no_result"])
            self.assertFalse(self.action(tt.name)["no_result"])
        self.assertFalse(self.action("QC01")["no_result"])

    # --- additive keys, read only ----------------------------------------
    def test_json_keys_are_additive_only(self):
        self.start_qc()
        for ms in (0, THREE_MINUTES_MS):
            self.set_sim(ms)
            for row in self.rows().values():
                self.assertEqual(set(row), OLD_ROW_KEYS)
                self.assertEqual(
                    set(row["current_action"]), OLD_ACTION_KEYS | NEW_ACTION_KEYS,
                )
        # Existing keys keep their meaning with the hint on.
        qc = self.action("QC01")
        self.assertEqual(qc["status"], "executing")
        self.assertEqual(qc["order_id"], 41)
        self.assertEqual(qc["container_number"], CONTAINER)
        self.assertEqual(qc["step_number"], 1)
        self.assertEqual(qc["total_steps"], 3)
        self.assertEqual(qc["command_type"], "qc_discharge")
        self.assertEqual(qc["command_status"], EquipmentCommand.ACKNOWLEDGED)
        self.assertIsNone(qc["idle_since"])
        idle = self.action("RTG01")
        self.assertEqual(idle["status"], "idle")
        self.assertFalse(idle["no_result"])

    def test_no_result_keys_and_values_are_exact_in_a_stalled_case(self):
        """The exact set of no_result* keys, and their values on one overdue QC."""
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        started = CommandResultReceipt.objects.get(
            command=self.command_for(self.qc), event="started",
        )
        clock = stalled_leg.clock_label(started.received_at)
        since = (
            started.received_at.astimezone(dt_timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
        qc = self.action("QC01")
        no_result = {key: qc[key] for key in qc if key.startswith("no_result")}
        self.assertEqual(set(no_result), NEW_ACTION_KEYS)
        self.assertEqual(
            no_result,
            {
                "no_result": True,
                "no_result_badge": "No result",
                "no_result_summary": f"No result since {clock}",
                "no_result_detail": (
                    f"QC01: no result for 3 min on {CONTAINER} (order #41), "
                    f"discharging. Last progress {clock}."
                ),
                "no_result_for_sim_s": 180,
                "no_result_since_sim_ms": 0,
                "no_result_since": since,
            },
        )
        idle = self.action("RTG01")
        self.assertEqual(
            {key: idle[key] for key in idle if key.startswith("no_result")},
            stalled_leg.NO_RESULT_OFF,
        )

    def test_an_old_session_receipt_does_not_hint_a_healthy_new_session(self):
        """Stop/start without a wipe must not show a false hint (QA S-1)."""
        from .models import DispatchAssignment
        from .test_handoffs import START_EPOCH_MS

        old = self.session
        dispatch_next_operation(self.order.pk)
        self.result(self.command_for(self.qc), "acknowledged", 3_600_000)
        SimulationSession.objects.filter(pk=old.pk).update(
            last_sim_time_ms=3_600_000,
            actual_state=SimulationSession.STOPPED,
            node_connected=False,
        )
        new = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="a" * 64,
            sparkplug_group_id="ENTERPRISE_A", sparkplug_node_id="SCMS_ENTERPRISE_A_SITE_A",
            actual_state=SimulationSession.RUNNING, node_connected=True,
            seed=4242, start_epoch_ms=START_EPOCH_MS,
        )
        EquipmentState.objects.filter(site=self.site).update(simulation_session=new)
        DispatchAssignment.objects.filter(operation__order=self.order).update(
            status=DispatchAssignment.CANCELLED,
        )
        EquipmentState.objects.filter(site=self.site).update(
            is_dispatched=False, is_available=True,
        )
        self.session = new
        order2 = self.release(42)
        dispatch_next_operation(order2.pk)
        qc2 = self.command_for(self.qc)
        self.result(qc2, "acknowledged", 1_000)
        self.result(qc2, "started", 2_000)
        SimulationSession.objects.filter(pk=new.pk).update(last_sim_time_ms=2_000)
        crane = self.action("QC01")
        self.assertFalse(crane["no_result"])
        self.assertFalse(self.auto()["no_result"])
        self.assertEqual(self.auto()["no_result_equipment"], [])

    def test_an_old_session_receipt_on_the_live_command_is_ignored(self):
        """P8 (QA m-1): a live command carrying only an old-session receipt.

        Direct-DB: real ingest never stores a receipt under another session.
        If the session filter were dropped, last progress would be 3,600,000 ms
        and the hint would wrongly disappear.
        """
        from .test_handoffs import START_EPOCH_MS

        old = self.session
        dispatch_next_operation(self.order.pk)
        self.result(self.command_for(self.qc), "acknowledged", 3_600_000)
        SimulationSession.objects.filter(pk=old.pk).update(
            last_sim_time_ms=3_600_000,
            actual_state=SimulationSession.STOPPED,
            node_connected=False,
        )
        new = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="a" * 64,
            sparkplug_group_id="ENTERPRISE_A", sparkplug_node_id="SCMS_ENTERPRISE_A_SITE_A",
            actual_state=SimulationSession.RUNNING, node_connected=True,
            seed=4242, start_epoch_ms=START_EPOCH_MS,
        )
        EquipmentState.objects.filter(site=self.site).update(simulation_session=new)
        DispatchAssignment.objects.filter(operation__order=self.order).update(
            status=DispatchAssignment.CANCELLED,
        )
        EquipmentState.objects.filter(site=self.site).update(
            is_dispatched=False, is_available=True,
        )
        self.session = new
        order2 = self.release(42)
        dispatch_next_operation(order2.pk)
        qc2 = self.command_for(self.qc)
        CommandResultReceipt.objects.create(
            result_id=uuid.uuid4(), command=qc2, simulation_session=old,
            event="started", status="applied", sim_time_ms=3_600_000,
        )
        SimulationSession.objects.filter(pk=new.pk).update(last_sim_time_ms=250_000)
        qa = self.action("QC01")
        self.assertTrue(qa["no_result"])
        self.assertNotEqual(qa["no_result_since_sim_ms"], 3_600_000)

    def test_a_closed_command_is_not_hinted(self):
        """The closed-command guard: complete/failed/cancelled never hint."""
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        self.assertTrue(self.action("QC01")["no_result"])
        EquipmentCommand.objects.filter(pk=self.command_for(self.qc).pk).update(
            status=EquipmentCommand.COMPLETE,
        )
        self.assertFalse(self.action("QC01")["no_result"])
        self.assertFalse(self.auto()["no_result"])
        # The assignment is still live and the CHE is still dispatched; only
        # the closed-command guard is what suppresses the hint.
        self.assertTrue(EquipmentState.objects.get(pk=self.qc.pk).is_dispatched)

    def test_the_hint_is_read_only(self):
        qc_cmd = self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        before = (
            EquipmentCommand.objects.count(), OutboxEvent.objects.count(),
            CommandResultReceipt.objects.count(),
            EquipmentCommand.objects.get(pk=qc_cmd.pk).status,
            EquipmentState.objects.get(pk=self.qc.pk).is_dispatched,
            ExecutionOrder.objects.get(pk=self.order.pk).status,
        )
        with CaptureQueriesContext(connection) as queries:
            self.assertTrue(self.action("QC01")["no_result"])
            self.assertTrue(self.auto()["no_result"])
        writes = [
            q["sql"] for q in queries
            if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(writes, [])
        after = (
            EquipmentCommand.objects.count(), OutboxEvent.objects.count(),
            CommandResultReceipt.objects.count(),
            EquipmentCommand.objects.get(pk=qc_cmd.pk).status,
            EquipmentState.objects.get(pk=self.qc.pk).is_dispatched,
            ExecutionOrder.objects.get(pk=self.order.pk).status,
        )
        self.assertEqual(before, after)
        self.assertTrue(after[4])  # still dispatched: the hint frees nothing

    def test_the_etag_changes_when_the_hint_turns_on(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS - 1)
        etag = self.client.get(LIVE_URL)["ETag"]
        self.assertEqual(self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=etag).status_code, 304)
        self.set_sim(THREE_MINUTES_MS)
        self.assertEqual(self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=etag).status_code, 200)

    # --- the auto-run status ---------------------------------------------
    def test_auto_dispatch_status_adds_two_keys_and_keeps_the_rest(self):
        quiet = self.auto()
        self.assertEqual(set(quiet), OLD_AUTO_KEYS | {"no_result", "no_result_equipment"})
        self.assertFalse(quiet["no_result"])
        self.assertEqual(quiet["no_result_equipment"], [])

    def test_auto_dispatch_status_lists_the_overdue_machines_and_keeps_state(self):
        from .models import SiteProjection

        SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=True)
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS - 1)
        before = self.auto()
        self.assertFalse(before["no_result"])
        self.assertEqual(before["state"], "running")
        self.set_sim(THREE_MINUTES_MS)
        after = self.auto()
        self.assertTrue(after["no_result"])
        self.assertEqual(after["state"], "running")  # the hint does not change state
        self.assertEqual(after["waiting_reason"], before["waiting_reason"])
        self.assertEqual(
            after["no_result_equipment"],
            [{
                "code": "QC01",
                "no_result_summary": self.action("QC01")["no_result_summary"],
                "no_result_detail": self.action("QC01")["no_result_detail"],
            }],
        )
        hint_keys = {"no_result", "no_result_equipment"}
        self.assertEqual(
            {k: v for k, v in after.items() if k not in hint_keys},
            {k: v for k, v in before.items() if k not in hint_keys},
        )

    def test_auto_dispatch_status_is_the_same_with_the_switch_off(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        status = self.auto()
        self.assertFalse(status["auto_dispatch_enabled"])
        self.assertTrue(status["no_result"])
        self.assertEqual([row["code"] for row in status["no_result_equipment"]], ["QC01"])

    def test_a_late_result_clears_both_endpoints(self):
        qc_cmd = self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        self.assertTrue(self.auto()["no_result"])
        self.result(qc_cmd, "container_picked_up", THREE_MINUTES_MS,
                    **{"Command/Result/Source": "VESSEL"})
        self.assertFalse(self.action("QC01")["no_result"])
        self.assertFalse(self.auto()["no_result"])
        self.assertEqual(self.auto()["no_result_equipment"], [])


class StalledLegConsoleTests(StalledLegBase):
    """OT-1 (b) UI: the console page (first paint) shows the backend's hint words."""

    CONSOLE_URL = "/equipment/"

    def console(self, equipment):
        response = self.client.get(self.CONSOLE_URL, {"equipment": equipment.pk})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    @staticmethod
    def visible(html):
        """The page without its inlined <script> and <style> text."""
        return re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)

    def test_a_stalled_leg_shows_the_badge_in_the_list_and_the_words_in_the_inspector(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS)
        qc = self.action("QC01")
        html = self.console(self.qc)
        row = html[html.index('data-equipment-id="%d"' % self.qc.pk):]
        row = row[:row.index("</tr>")]
        self.assertIn(
            'class="action-tag action-alert" data-role="no-result-tag" '
            'title="%s">No result</span>' % qc["no_result_detail"],
            row,
        )
        # The normal action pill is still there beside it.
        self.assertIn('data-role="action-tag" title="Discharging', row)
        block = html[html.index('data-role="no-result"'):html.index('data-role="action-details"')]
        self.assertNotIn(" hidden", block.split(">")[0])
        self.assertIn('data-role="no-result-tag-detail"', block)
        self.assertIn('<p class="no-result-summary" data-role="no-result-summary">%s</p>' % qc["no_result_summary"], block)
        self.assertIn('<p class="no-result-detail" data-role="no-result-detail">%s</p>' % qc["no_result_detail"], block)
        self.assertIn("Last progress", block)
        # The job line above it is unchanged, never "Running", never IN/OT or Complete.
        self.assertIn('<p class="action-summary" data-role="action-summary">Discharging %s from the vessel</p>' % CONTAINER, html)
        section = html[html.index('data-role="current-action"'):html.index('data-role="live-facts"')]
        for word in ("Running", "Complete", ">IN<", ">OT<"):
            self.assertNotIn(word, section)

    def test_no_hint_means_hidden_slots_and_no_stray_words(self):
        self.start_qc()
        self.set_sim(THREE_MINUTES_MS - 1)
        html = self.console(self.qc)
        self.assertNotIn("No result", self.visible(html))
        self.assertIn('<span data-role="no-result-tag" hidden></span>', html)
        self.assertRegex(html, r'<div class="no-result" data-role="no-result" hidden>')
        self.assertIn('<span data-role="no-result-tag-detail" hidden></span>', html)

    def test_a_truck_parked_for_its_next_dispatch_shows_no_badge_on_the_console(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        arrived_at = datetime(2026, 12, 7, 8, 51, tzinfo=dt_timezone.utc)
        CommandResultReceipt.objects.filter(
            command=tt_cmd, event="arrived_at_destination",
        ).update(received_at=arrived_at)
        self.site.snapshot_payload = {"location": {"id": 1, "name": "T", "timezone": "Europe/Madrid"}}
        self.site.save(update_fields=["snapshot_payload"])
        self.set_sim(30_000 + 10 * THREE_MINUTES_MS)  # H2 still not dispatched
        html = self.console(tt)
        self.assertNotIn("No result", self.visible(html))
        self.assertIn('<span data-role="no-result-tag" hidden></span>', html)
        line = "Waiting for RTG01 with QZXU1234568 since 09:51"
        self.assertIn(f'data-role="action-tag" title="{line}">Waiting</span>', html)
        self.assertIn(f'<p class="action-summary" data-role="action-summary">{line}</p>', html)
        section = html[html.index('data-role="current-action"'):html.index('data-role="live-facts"')]
        self.assertIn("action-wait", section)
        for word in ("Running", "Complete", ">IN<", ">OT<", "Driving"):
            self.assertNotIn(word, section)

    def test_a_late_hand_off_partner_is_still_hinted_on_the_waiting_line(self):
        qc_cmd, tt, tt_cmd = self.run_h1(tt_ready_ms=12_000)
        self.set_sim(12_000 + THREE_MINUTES_MS)
        html = self.console(tt)
        self.assertIn('data-role="action-tag"', html)
        self.assertIn(">Waiting</span>", html)
        self.assertIn('data-role="no-result-tag"', html)
        self.assertIn(">No result</span>", html)


class StalledLegSkipTests(SkipTestBase):
    """The OT-1 (b) gap: a skip leaves the crane's leg open (QC results lost)."""

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="dispatcher", password="x")
        self.client.force_login(self.user)

    def set_sim(self, ms):
        SimulationSession.objects.filter(pk=self.session.pk).update(last_sim_time_ms=ms)

    def action(self, name):
        rows = {r["name"]: r for r in self.client.get(LIVE_URL).json()["equipment"]}
        return rows[name]["current_action"]

    def test_after_a_skip_the_open_crane_is_hinted_and_the_truck_is_not(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        self.result(tt_cmd, "handoff_completed", 320_000, **skip)  # QC results lost
        self.assertEqual(self.h1().status, Handoff.TRANSFERRED)
        self.set_sim(320_000)
        crane = self.action("QC01")
        self.assertTrue(crane["no_result"])
        self.assertEqual(crane["no_result_since_sim_ms"], 0)
        self.assertEqual(crane["no_result_for_sim_s"], 320)
        self.assertFalse(self.action(tt.name)["no_result"])  # the truck just reported
        # Read only: the leg is still open, nothing was cancelled or completed.
        qc_cmd.refresh_from_db()
        self.assertNotIn(qc_cmd.status, {EquipmentCommand.COMPLETE, EquipmentCommand.CANCELLED})
        self.assertEqual(self.cancel_dcmds(), 0)
        self.assertTrue(EquipmentState.objects.get(pk=self.qc.pk).is_dispatched)
        # The truck's own clock then runs out like any other leg.
        self.set_sim(320_000 + THREE_MINUTES_MS)
        self.assertTrue(self.action(tt.name)["no_result"])

    def test_a_skip_is_not_a_no_show_copy(self):
        qc_cmd, tt, tt_cmd = self.start_h1()
        skip = self.skip(tt_cmd, self.h1().pk, "tt_drive_to_source", "W1")
        self.result(tt_cmd, "handoff_completed", 320_000, **skip)
        self.set_sim(320_000)
        crane = self.action("QC01")
        for key in ("no_result_badge", "no_result_summary", "no_result_detail"):
            self.assertNotIn("Skipped", crane[key])
            self.assertNotIn("simulator", crane[key].lower())
