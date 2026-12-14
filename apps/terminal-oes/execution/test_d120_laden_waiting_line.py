"""D-120: the laden-truck waiting line on the OES equipment console.

Yael chose option A (Board 7 card "[#134] Parked-truck line", "Yael's answer: A"):
a laden truck waiting for the yard crane reads
"Waiting for RTG01 at BLOCK01-TL.01 with {box} since HH:MM".
"Waiting for next job since HH:MM" stays for every other parked truck (one
that still has a later planned leg). An empty truck with no planned leg left
reads "Idle since HH:MM" (Yael, 10 Dec 13:01; D-120 update).

The line is built by the backend (``services.live_equipment``) and shown as
sent by the console page and its live refresh. The Site snapshot and the
lane slot code come from the shared import-scenario fixture, read only.
"""

import json
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from .models import CommandResultReceipt, ExecutionOperation
from .services.dispatch import dispatch_next_operation
from .test_live_equipment import apply_seed_places
from .test_stalled_leg_hint import THREE_MINUTES_MS, StalledLegBase

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "scenario_import_v1_events.json"
LADEN_LINE = "Waiting for RTG01 at BLOCK01-TL.01 with QZXU1234568 since 09:51"
OLD_LINE = "Waiting for next job since 09:51"


def _fixture_snapshot():
    return json.loads(FIXTURE.read_text())["snapshot_document"]["payload"]


class D120LadenWaitingLineTests(StalledLegBase):
    CONSOLE_URL = "/equipment/"

    def console(self, equipment):
        response = self.client.get(self.CONSOLE_URL, {"equipment": equipment.pk})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def setUp(self):
        super().setUp()
        snapshot = _fixture_snapshot()
        self.site.snapshot_payload = {
            "location": {"id": 1, "name": "T", "timezone": "Europe/Madrid"},
            "equipment": snapshot["equipment"],
            "layout": snapshot["layout"],
        }
        self.site.save(update_fields=["snapshot_payload"])
        apply_seed_places(self.order)

    def park_laden_truck(self):
        """TT has the box (H1 transferred), arrived at BLOCK01-TL.01, H2 still planned."""
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        self.result(tt_cmd, "arrived_at_destination", 30_000)
        CommandResultReceipt.objects.filter(
            command=tt_cmd, event="arrived_at_destination",
        ).update(received_at=datetime(2026, 12, 7, 8, 51, tzinfo=dt_timezone.utc))
        self.set_sim(30_000 + THREE_MINUTES_MS)
        return tt, tt_cmd

    def test_a_laden_truck_waiting_for_the_rtg_names_the_rtg_the_lane_slot_and_the_box(self):
        tt, _ = self.park_laden_truck()
        self.assertEqual(self.order.operations.get(sequence=3).status, ExecutionOperation.PLANNED)
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Waiting")
        self.assertEqual(action["summary"], LADEN_LINE)
        self.assertFalse(action["no_result"])

    def test_the_console_page_shows_the_laden_truck_line(self):
        tt, _ = self.park_laden_truck()
        html = self.console(tt)
        self.assertIn(
            f'<p class="action-summary" data-role="action-summary">{LADEN_LINE}</p>', html,
        )
        self.assertNotIn("Waiting for next job", html)

    def test_the_laden_truck_line_is_the_same_with_auto_dispatch_on_or_off(self):
        from .models import SiteProjection
        tt, _ = self.park_laden_truck()
        for enabled in (False, True):
            SiteProjection.objects.filter(pk=self.site.pk).update(auto_dispatch_enabled=enabled)
            self.assertEqual(self.action(tt.name)["summary"], LADEN_LINE, enabled)

    def test_a_laden_truck_with_no_rtg_known_leaves_the_rtg_out(self):
        # Two RTGs of the leg's type and none assigned yet: do not guess one.
        tt, _ = self.park_laden_truck()
        self.che(22, "RTG02", 3, "RTG")
        self.assertEqual(
            self.action(tt.name)["summary"],
            "Waiting at BLOCK01-TL.01 with QZXU1234568 since 09:51",
        )

    def test_a_parked_truck_whose_next_leg_is_not_an_rtg_leg_keeps_the_old_line(self):
        tt, _ = self.park_laden_truck()
        self.order.operations.filter(sequence=3).update(required_equipment_type_id=2)
        self.assertEqual(self.action(tt.name)["summary"], OLD_LINE)

    def test_once_the_yard_leg_is_dispatched_the_hand_off_line_is_unchanged(self):
        tt, _ = self.park_laden_truck()
        dispatch_next_operation(self.order.pk)
        self.assertEqual(
            self.action(tt.name)["summary"], "Handing over QZXU1234568 to RTG01 at BLOCK01-TL.01",
        )

    def test_an_empty_truck_after_the_yard_hand_off_is_idle_and_not_rewritten(self):
        # The truck gave the box to the RTG and has no planned leg left. Today
        # it reads "Idle since …", not a waiting line; D-120 does not touch it.
        tt = self.run_happy_path()
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Idle")
        self.assertNotIn("Waiting for RTG", action["summary"])
        self.assertNotIn("Waiting for next job", action["summary"])
