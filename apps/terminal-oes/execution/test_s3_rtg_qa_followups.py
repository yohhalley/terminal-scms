"""Follow-up tests for the RTG spreader context and wait-state latch (#227 QA m-4, n-5)."""

import copy
import re
import threading
import time
import uuid

from django.db import connection, connections, transaction
from django.db.models import Q
from django.test import TransactionTestCase

from . import test_s3_rtg_spreader_context as s3
from .models import DispatchAssignment, EquipmentState, Handoff, SimulationSession, SiteProjection
from .services import spreader_profile as sp
from .test_handoffs import HandoffTestBase

DIRECTIONS = ((False, "hoist_down_source"), (True, "lower"))
LATCH_PREFIX = 'UPDATE "execution_handoff" SET "rtg_transfer_started"'


def outer_conditions(sql, params):
    """Return the UPDATE's outer WHERE with bound values; omit subquery contents."""
    head, where = sql.split(" WHERE ", 1)
    index = head.count("%s")
    output = []
    tokens = re.findall(r"%s|[()]|[^%()]+|%", where)
    depth = 0
    skip_depth = None
    for i, token in enumerate(tokens):
        if token == "(":
            depth += 1
            if skip_depth is None and "".join(tokens[i + 1:]).lstrip().upper().startswith("SELECT"):
                skip_depth = depth
                output.append("(<subquery>)")
        if token == "%s":
            if skip_depth is None:
                output.append(repr(params[index]))
            index += 1
        elif skip_depth is None:
            output.append(token)
        if token == ")":
            if skip_depth == depth:
                skip_depth = None
            depth -= 1
    return "".join(output)


class NullAndPaddedTierFollowupTests(s3.RtgContextBase):
    def setUp(self):
        super().setUp()
        self.assign_leg()

    def warning(self):
        return [("WARNING", f"Omitting Command/BlockMaxTier: malformed site snapshot for RTG {self.rtg.name}")]

    def logs_of(self, logs):
        return [(r.levelname, r.getMessage()) for r in logs.records]

    def test_explicit_null_layout_warns_while_missing_layout_is_quiet(self):
        null_layout = copy.deepcopy(self.snapshot)
        null_layout["layout"] = None
        missing_layout = copy.deepcopy(self.snapshot)
        del missing_layout["layout"]

        for source in ("frozen", "live"):
            for name, value in (("null", null_layout), ("missing", missing_layout)):
                with self.subTest(source=source, layout=name):
                    if source == "frozen":
                        self.session.bootstrap_payload = {"projection": copy.deepcopy(value)}
                    else:
                        self.session.bootstrap_payload = {}
                        SiteProjection.objects.filter(pk=self.site.pk).update(snapshot_payload=value)
                    self.session.save(update_fields=["bootstrap_payload"])
                    order = type(self.order).objects.get(pk=self.order.pk)
                    if name == "null":
                        with self.assertLogs(sp.logger, level="WARNING") as logs:
                            result = sp.command_block_max_tier(self.session, order, self.leg, self.rtg)
                        self.assertIsNone(result)
                        self.assertEqual(self.logs_of(logs), self.warning())
                    else:
                        with self.assertNoLogs(sp.logger, level="WARNING"):
                            result = sp.command_block_max_tier(self.session, order, self.leg, self.rtg)
                        self.assertIsNone(result)

    def test_null_live_snapshot_warns(self):
        self.session.bootstrap_payload = {}
        self.session.save(update_fields=["bootstrap_payload"])
        order = type(self.order).objects.get(pk=self.order.pk)
        order.site.snapshot_payload = None
        with self.assertLogs(sp.logger, level="WARNING") as logs:
            result = sp.command_block_max_tier(self.session, order, self.leg, self.rtg)
        self.assertIsNone(result)
        self.assertEqual(self.logs_of(logs), self.warning())

    def test_leading_zeroes_do_not_count_toward_the_tier_limit(self):
        snapshot = {"layout": {
            "storage_grids": [{"id": 1, "name": "BLOCK01"}],
            "piles": [{"storage_grid_id": 1, "bay_name": "5", "row_name": "1"}],
        }}
        rows = [{"label": "1", "offset_m": 2.0}]
        for zeroes in (9, 10, 4301, 5000):
            for role in ("pick", "set_down"):
                with self.subTest(zeroes=zeroes, role=role):
                    code = "BLOCK01.5.1." + "0" * zeroes + "2"
                    result = sp._target_slot({"code": code}, role, snapshot, "BLOCK01", 3, rows)
                    self.assertIsNotNone(result)
                    self.assertEqual((result["code"], result["tier"]), (code, 2))
        for tier in ("0" * 20 + "1234567890", "0" * 20):
            with self.subTest(tier=tier):
                result = sp._target_slot(
                    {"code": "BLOCK01.5.1." + tier}, "set_down", snapshot, "BLOCK01", 3, rows,
                )
                self.assertIsNone(result)


class LatchFilterFollowupTests(s3.RtgContextBase):
    def setUp(self):
        super().setUp()
        self.assign_leg()

    def latch(self, phase):
        sp.latch_rtg_transfer(self.rtg, {"Spreader/Phase": phase})

    def assert_latched(self, handoff, expected):
        handoff.refresh_from_db()
        self.assertEqual(handoff.rtg_transfer_started, expected)

    def test_latch_ignores_handoffs_from_another_session(self):
        other = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="b" * 64,
            sparkplug_group_id="OTHER", sparkplug_node_id="OTHER",
            actual_state=SimulationSession.STOPPED,
        )
        for receiver, phase in DIRECTIONS:
            with self.subTest(receiver=receiver):
                h = self.handoff(receiver=receiver)
                Handoff.objects.filter(pk=h.pk).update(simulation_session=other)
                self.latch(phase)
                self.assert_latched(h, False)
                Handoff.objects.filter(pk=h.pk).update(simulation_session=self.session)
                self.latch(phase)
                self.assert_latched(h, True)

    def test_latch_ignores_handoffs_that_are_not_pending(self):
        for receiver, phase in DIRECTIONS:
            for status in (Handoff.TRANSFERRED, Handoff.CANCELLED, Handoff.EXCEPTION):
                with self.subTest(receiver=receiver, status=status):
                    h = self.handoff(receiver=receiver, status=status)
                    self.latch(phase)
                    self.assert_latched(h, False)
                    self.assertEqual(h.status, status)
                    Handoff.objects.filter(pk=h.pk).update(status=Handoff.PENDING)
                    self.latch(phase)
                    self.assert_latched(h, True)

    def test_latch_ignores_closed_legs(self):
        for receiver, phase in DIRECTIONS:
            for status in ("complete", "failed", "cancelled"):
                with self.subTest(receiver=receiver, status=status):
                    type(self.leg).objects.filter(pk=self.leg.pk).update(status=status)
                    h = self.handoff(receiver=receiver)
                    self.latch(phase)
                    self.assert_latched(h, False)
                    type(self.leg).objects.filter(pk=self.leg.pk).update(status="working")
                    self.latch(phase)
                    self.assert_latched(h, True)

    def test_latch_requires_rtg_equipment(self):
        for receiver, phase in DIRECTIONS:
            for kind in (self.qc.equipment_type_code, "TT", ""):
                with self.subTest(receiver=receiver, kind=kind):
                    h = self.handoff(receiver=receiver)
                    self.rtg.equipment_type_code = kind
                    try:
                        self.latch(phase)
                    finally:
                        self.rtg.equipment_type_code = "RTG"
                    self.assert_latched(h, False)
                    self.latch(phase)
                    self.assert_latched(h, True)

    def check_partner_type(self, receiver):
        phase = dict(DIRECTIONS)[receiver]
        for kind in ("QC", "RTG", ""):
            with self.subTest(partner=kind):
                h = self.handoff(receiver=receiver)
                EquipmentState.objects.filter(pk=self.tt.pk).update(equipment_type_code=kind)
                self.latch(phase)
                self.assert_latched(h, False)
                EquipmentState.objects.filter(pk=self.tt.pk).update(equipment_type_code="tt")
                self.latch(phase)
                self.assert_latched(h, True)

    def check_other_rtg(self, receiver):
        phase = dict(DIRECTIONS)[receiver]
        other = EquipmentState.objects.create(
            site=self.site, tos_che_id=22, name="RTG02", equipment_type_code="RTG",
            last_seen_at=self.rtg.last_seen_at, simulation_session=self.session,
        )
        field = "giver_equipment" if receiver else "receiver_equipment"
        h = self.handoff(receiver=receiver)
        Handoff.objects.filter(pk=h.pk).update(**{field: other})
        self.latch(phase)
        self.assert_latched(h, False)
        Handoff.objects.filter(pk=h.pk).update(**{field: self.rtg})
        self.latch(phase)
        self.assert_latched(h, True)

    def test_pickup_latch_requires_a_truck_partner(self):
        self.check_partner_type(False)

    def test_pickup_latch_requires_the_reporting_rtg(self):
        self.check_other_rtg(False)

    def test_set_down_latch_requires_a_truck_partner(self):
        self.check_partner_type(True)

    def test_set_down_latch_requires_the_reporting_rtg(self):
        self.check_other_rtg(True)

    def test_latch_update_rechecks_pending_status_on_the_updated_row(self):
        # PostgreSQL rechecks only the outer WHERE when an UPDATE waited for a row
        # lock. This portable check runs on SQLite too, without adding a skipped test.
        for receiver, phase in DIRECTIONS:
            with self.subTest(receiver=receiver):
                h = self.handoff(receiver=receiver)
                captured = []

                def capture(execute, sql, params, many, context):
                    if sql.startswith(LATCH_PREFIX):
                        captured.append((sql, tuple(params)))
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(capture):
                    self.latch(phase)
                self.assert_latched(h, True)
                self.assertEqual(len(captured), 1)
                sql, params = captured[0]
                self.assertIn(" WHERE ", sql)
                outer = outer_conditions(sql, params)
                self.assertIn(
                    '"execution_handoff"."status" = \'pending\'', outer,
                    msg=f"The outer UPDATE does not recheck the pending status: {sql}",
                )


class LatchConcurrentCloseFollowupTests(TransactionTestCase):
    """A hand-off closed by another transaction must not receive the latch."""

    tt_ids = HandoffTestBase.tt_ids
    che = HandoffTestBase.che
    release = HandoffTestBase.release

    def setUp(self):
        HandoffTestBase.setUp(self)
        self.leg = self.order.operations.get(sequence=3)
        self.tt_leg = self.order.operations.get(sequence=2)
        self.tt = self.tts[0]
        DispatchAssignment.objects.create(
            equipment=self.rtg, operation=self.leg, status=DispatchAssignment.EXECUTING,
        )

    def make_handoff(self, receiver):
        Handoff.objects.filter(order=self.order).filter(
            Q(giver_operation=self.leg) | Q(receiver_operation=self.leg)
        ).delete()
        if receiver:
            giver, receiver_eq = self.rtg, self.tt
            giver_op, receiver_op = self.leg, self.tt_leg
        else:
            giver, receiver_eq = self.tt, self.rtg
            giver_op, receiver_op = self.tt_leg, self.leg
        return Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=giver_op, receiver_operation=receiver_op,
            giver_equipment=giver, receiver_equipment=receiver_eq,
        )

    def test_concurrent_close_prevents_latching_the_handoff(self):
        for receiver, phase in DIRECTIONS:
            for status in (Handoff.TRANSFERRED, Handoff.CANCELLED):
                with self.subTest(receiver=receiver, status=status):
                    h = self.make_handoff(receiver)
                    if connection.vendor == "postgresql":
                        self.concurrent_close(h, phase, status)
                    else:
                        # SQLite serialises writers. Close the hand-off before latching
                        # there; the captured-SQL test checks the outer condition on both
                        # databases.
                        Handoff.objects.filter(pk=h.pk).update(status=status)
                        sp.latch_rtg_transfer(self.rtg, {"Spreader/Phase": phase})
                    h.refresh_from_db()
                    self.assertEqual(h.status, status)
                    self.assertFalse(h.rtg_transfer_started)

            # A hand-off that is still pending is latched.
            h = self.make_handoff(receiver)
            sp.latch_rtg_transfer(self.rtg, {"Spreader/Phase": phase})
            h.refresh_from_db()
            self.assertTrue(h.rtg_transfer_started)

    def concurrent_close(self, h, phase, status):
        errors = []

        def latch():
            try:
                sp.latch_rtg_transfer(self.rtg, {"Spreader/Phase": phase})
            except Exception as exc:  # noqa: BLE001 - reported in the main thread
                errors.append(exc)
            finally:
                connections.close_all()

        thread = threading.Thread(target=latch)
        try:
            with transaction.atomic():
                Handoff.objects.filter(pk=h.pk).update(status=status)
                thread.start()
                deadline = time.monotonic() + 10
                waiting = False
                while time.monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_stat_clear_snapshot()")
                        cursor.execute(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname = current_database() "
                            "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
                        )
                        if cursor.fetchone()[0]:
                            waiting = True
                            break
                    if not thread.is_alive():
                        break
                    time.sleep(0.02)
                self.assertTrue(waiting, f"latch did not wait for the closing transaction: {errors}")
        finally:
            if thread.ident is not None:
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
