"""D-138 Track 2: OES configurable dispatch window (look-ahead horizon).

Spec: Dev Team Notes/Design/SME-D-138-look-ahead-spec.md (Rabbid, ad808f9).
``OES_DISPATCH_WINDOW_SECONDS`` = 0 (default) keeps today's sweep. With a
window W > 0, auto-dispatch starts a released order whose first leg is not yet
dispatched only when its estimated dispatch time is within W simulated seconds.
"""

import time
import uuid

from django.test import TestCase, override_settings
from django.utils import timezone

from .models import (
    EquipmentCommand,
    CarrierVisitProjection,
    EnterpriseProjection,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    SimulationSession,
    SiteProjection,
)
from .services import auto_dispatch as auto_dispatch_service
from .services import dispatch as dispatch_service
from .services import dispatch_window
from .services.ingestion import ingest_released_order
from .test_d132_100box_two_block import import_100_snapshot
from .test_d138_burst_coalescing import _complete_h1_transfer, _released_order_payload
from .test_handoffs import QC_TYPE, RTG_TYPE, TT_TYPE

OUTSIDE = auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW
WINDOW = dict(OES_DISPATCH_WINDOW_SECONDS=900, OES_QC_CYCLE_ESTIMATE_SECONDS=60)


class DispatchWindowTestBase(TestCase):
    visit_id = 501

    def setUp(self):
        dispatch_window.reset_anchors()
        snapshot, self.slots, self.lanes = import_100_snapshot()
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="demo", name="Demo",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise, source_location_id=1,
            code="site", name="Site", projection_status=SiteProjection.READY,
            snapshot_payload=snapshot, auto_dispatch_enabled=True,
        )
        self.session = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="d138t2",
            bootstrap_payload={"projection": snapshot},
            desired_state=SimulationSession.RUNNING_DESIRED,
            actual_state=SimulationSession.RUNNING,
            sparkplug_group_id="g", sparkplug_node_id="n", node_connected=True,
            seed=138, start_epoch_ms=1_700_000_000_000,
        )
        self.visit = CarrierVisitProjection.objects.create(
            site=self.site, source_visit_id=self.visit_id,
            status=CarrierVisitProjection.IN_OPERATION,
        )
        now = timezone.now()
        self.ches = {}
        for che_id, name, type_id, code in (
            (1, "QC01", QC_TYPE, "STS"),
            (11, "TT01", TT_TYPE, "TT"),
            (12, "TT02", TT_TYPE, "TT"),
            (13, "TT03", TT_TYPE, "TT"),
            (14, "TT04", TT_TYPE, "TT"),
            (21, "RTG01", RTG_TYPE, "RTG"),
            (22, "RTG02", RTG_TYPE, "RTG"),
        ):
            self.ches[name] = EquipmentState.objects.create(
                site=self.site, simulation_session=self.session, tos_che_id=che_id,
                name=name, sparkplug_device_id=name, equipment_type_id=type_id,
                equipment_type_code=code, powered_on=True, is_available=True,
                working=False, is_dispatched=False, is_in_maintenance=False,
                device_connected=True, data_valid=True, last_seen_at=now,
            )

    def release(self, count, *, visit_id="default", start=9000, priority_start=10):
        vid = self.visit_id if visit_id == "default" else visit_id
        idx = {"BLOCK01": 0, "BLOCK02": 0}
        for i in range(count):
            block = "BLOCK01" if i % 2 == 0 else "BLOCK02"
            slot_id, slot_code = self.slots[block][idx[block]]
            idx[block] += 1
            oid = start + i
            payload = _released_order_payload(
                oid, block=block, slot_id=slot_id, slot_code=slot_code,
                lanes=self.lanes, enterprise=self.enterprise, site=self.site,
                priority=priority_start + i, visit_id=vid,
            )
            ingest_released_order(
                f"scms/v2/demo/site/tos/orders/{oid}/released", payload,
            )

    def order(self, oid):
        return ExecutionOrder.objects.get(site=self.site, tos_order_id=oid)

    def started_ids(self):
        return sorted(
            ExecutionOrder.objects.filter(site=self.site)
            .exclude(status=ExecutionOrder.RELEASED)
            .values_list("tos_order_id", flat=True)
        )

    def set_sim_ms(self, ms):
        SimulationSession.objects.filter(pk=self.session.pk).update(last_sim_time_ms=ms)

    def finish_qc_cycle(self, oid, *, at_ms=50_000):
        """Complete the QC -> TT hand-off of a started order: the QC is free for
        the next order while this one stays in progress on its TT."""
        order = self.order(oid)
        qc_cmd = EquipmentCommand.objects.get(
            assignment__operation__order=order, assignment__equipment=self.ches["QC01"],
        )
        tt_cmd = EquipmentCommand.objects.filter(
            assignment__operation__order=order,
        ).exclude(pk=qc_cmd.pk).get()
        _complete_h1_transfer(qc_cmd, tt_cmd, at_ms=at_ms)

    def sweep(self):
        return auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

    def outside(self, result):
        return {pk for pk, code in result.skipped.items() if code == OUTSIDE}


class WindowDefaultOffTests(DispatchWindowTestBase):
    def test_default_window_is_off_and_idle_fleet_starts_far_orders(self):
        self.assertEqual(dispatch_window.window_seconds(), 0)
        self.release(100)
        self.sweep()
        self.assertEqual(self.started_ids(), [9000])
        self.finish_qc_cycle(9000)
        result = self.sweep()
        self.assertEqual(self.outside(result), set())
        self.assertGreater(len(self.started_ids()), 1)
        self.assertIsNone(auto_dispatch_service.dispatch_window_plan(self.site.pk))


@override_settings(**WINDOW)
class DispatchWindowTests(DispatchWindowTestBase):
    def start_head_and_free_qc(self):
        """Release 100, start 9000 and finish its QC cycle: the QC is free while
        9000 stays in progress, so only the window can hold later orders."""
        self.release(100)
        self.sweep()
        self.assertEqual(self.started_ids(), [9000])
        self.finish_qc_cycle(9000)

    def test_hundred_order_burst_holds_orders_beyond_the_window(self):
        self.start_head_and_free_qc()
        result = self.sweep()
        started = self.started_ids()
        # Busy anchor = 0 + 60 s; EDT = 60 + position * 60 <= 900 -> position <= 14.
        self.assertTrue(all(oid <= 9014 for oid in started), started)
        held = {self.order(9000 + i).pk for i in range(15, 100)}
        self.assertEqual(self.outside(result), held)

    def test_time_passing_moves_orders_into_the_window(self):
        self.start_head_and_free_qc()
        self.sweep()
        before = set(self.started_ids())
        self.assertTrue(all(oid <= 9014 for oid in before), before)
        held_before = len(auto_dispatch_service.dispatch_window_plan(self.site.pk).outside_order_ids)
        self.assertGreater(held_before, 0)
        # 5 simulated minutes later the current cycle is still running.
        self.set_sim_ms(5 * 60 * 1000)
        plan_later = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertLess(len(plan_later.outside_order_ids), held_before)
        # The QC finishes 9001's cycle; the retry sweep then starts the order
        # that moved into the window.
        self.sweep()
        self.finish_qc_cycle(9001, at_ms=310_000)
        self.sweep()
        after = set(self.started_ids())
        self.assertGreater(len(after), len(before))
        self.assertTrue(all(oid <= 9019 for oid in after), after)

    def test_retry_delay_is_reported_while_orders_are_held(self):
        self.start_head_and_free_qc()
        self.sweep()
        delay = auto_dispatch_service.next_window_retry_delay(self.site.pk)
        self.assertIsNotNone(delay)
        self.assertGreater(delay, 0)
        self.assertIn(self.site.pk, auto_dispatch_service.window_retry_delays())

    def test_in_progress_orders_continue_regardless_of_window(self):
        self.release(100)
        self.sweep()
        far = self.order(9090)
        ExecutionOrder.objects.filter(pk=far.pk).update(status=ExecutionOrder.IN_PROGRESS)
        result = self.sweep()
        self.assertNotEqual(result.skipped.get(far.pk), OUTSIDE)

    def test_visit_gate_is_checked_before_window(self):
        CarrierVisitProjection.objects.filter(pk=self.visit.pk).update(status="Arrived")
        self.release(100)
        result = self.sweep()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(
            set(result.skipped.values()), {dispatch_service.DISPATCH_VISIT_NOT_IN_OPERATION},
        )

    def test_closed_visit_is_refused_by_the_visit_gate_not_the_window(self):
        CarrierVisitProjection.objects.filter(pk=self.visit.pk).update(
            status=CarrierVisitProjection.COMPLETE,
        )
        self.release(100)
        result = self.sweep()
        self.assertEqual(self.started_ids(), [])
        self.assertEqual(
            set(result.skipped.values()), {dispatch_service.DISPATCH_VISIT_NOT_IN_OPERATION},
        )

    def test_explicit_dispatch_is_not_limited_by_window(self):
        self.release(100)
        far = self.order(9090)
        dispatch_service.dispatch_next_operation(far.pk)
        far.refresh_from_db()
        self.assertEqual(far.status, ExecutionOrder.IN_PROGRESS)

    def test_starvation_guard_never_holds_the_head_of_an_idle_queue(self):
        self.release(100)
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=1):
            result = self.sweep()
        self.assertNotEqual(result.skipped.get(self.order(9000).pk), OUTSIDE)
        self.assertEqual(self.order(9000).status, ExecutionOrder.IN_PROGRESS)

    def test_starvation_guard_applies_when_head_is_not_at_position_zero(self):
        # 9000 is still "released" in OES but its first leg already left planned
        # (result not yet ingested): no order is in progress, so the QC counts
        # as idle and 9001 (position 1, EDT 60 s > 1 s window) must not be held.
        from .models import ExecutionOperation
        self.release(5)
        ExecutionOperation.objects.filter(
            order=self.order(9000), sequence=1,
        ).update(status=ExecutionOperation.DISPATCHED)
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=1):
            plan = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertNotIn(self.order(9001).pk, plan.outside_order_ids)
        self.assertIn(self.order(9002).pk, plan.outside_order_ids)

    def test_idle_qc_holds_later_orders_outside_a_tiny_window(self):
        self.release(100)
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=1):
            result = self.sweep()
        self.assertIn(self.order(9001).pk, self.outside(result))

    def test_window_is_per_vessel_visit(self):
        # A second visit's orders are positioned within their own visit.
        self.release(100)
        self.sweep()
        self.finish_qc_cycle(9000)
        CarrierVisitProjection.objects.create(
            site=self.site, source_visit_id=777, status=CarrierVisitProjection.IN_OPERATION,
        )
        self.release(2, visit_id=777, start=9500, priority_start=500)
        result = self.sweep()
        # Positioned within visit 777 (position 0), not behind 100 orders of visit 501.
        self.assertNotIn(self.order(9500).pk, self.outside(result))
        self.assertNotIn(self.order(9501).pk, self.outside(result))


class WindowRetryWorkerTests(TestCase):
    @override_settings(**WINDOW)
    def test_worker_runs_due_window_retries(self):
        calls = []
        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=lambda sid: calls.append(sid),
            debounce_seconds=0.01,
            max_delay_seconds=0.05,
        )
        worker.set_window_retry_source(lambda: {7: 0.05})
        worker.start()
        try:
            deadline = time.monotonic() + 3
            while not calls and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            worker.stop()
        self.assertIn(7, calls)

    def test_scheduled_retry_runs_after_its_delay(self):
        calls = []
        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=lambda sid: calls.append((sid, time.monotonic())),
            debounce_seconds=0.01,
            max_delay_seconds=0.05,
        )
        worker.start()
        started = time.monotonic()
        try:
            worker.schedule_window_retry(9, 0.2)
            deadline = time.monotonic() + 3
            while not calls and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            worker.stop()
        self.assertTrue(calls)
        self.assertEqual(calls[0][0], 9)
        self.assertGreaterEqual(calls[0][1] - started, 0.15)
