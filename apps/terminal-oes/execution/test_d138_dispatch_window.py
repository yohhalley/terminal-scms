"""D-138 Track 2: OES configurable dispatch window (look-ahead horizon).

Spec: Dev Team Notes/Design/SME-D-138-look-ahead-spec.md (Rabbid, ad808f9).
``OES_DISPATCH_WINDOW_SECONDS`` = 0 (default) keeps today's sweep. With a
window W > 0, auto-dispatch starts a released order whose first leg is not yet
dispatched only when its estimated dispatch time is within W simulated seconds.
"""

import uuid

from django.test import TestCase, override_settings
from django.utils import timezone

from .models import (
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
from .services.ingestion import ingest_released_order
from .test_d132_100box_two_block import import_100_snapshot
from .test_d138_burst_coalescing import _released_order_payload
from .test_handoffs import QC_TYPE, RTG_TYPE, TT_TYPE

WINDOW = dict(OES_DISPATCH_WINDOW_SECONDS=900, OES_QC_CYCLE_ESTIMATE_SECONDS=60)


class DispatchWindowTestBase(TestCase):
    visit_id = 501

    def setUp(self):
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

    def release(self, count, *, visit_id="default", start=9000):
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
                priority=10 + i, visit_id=vid,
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


class WindowDefaultOffTests(DispatchWindowTestBase):
    def test_default_window_is_off_and_burst_starts_every_possible_order(self):
        self.release(100)
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        # Today: the first order starts (QC + TT); the rest wait for equipment.
        self.assertEqual(self.started_ids(), [9000])
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertNotIn(
            auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW, set(result.skipped.values()),
        )


@override_settings(**WINDOW)
class DispatchWindowTests(DispatchWindowTestBase):
    def test_hundred_order_burst_starts_only_orders_inside_window(self):
        self.release(100)
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertEqual(self.started_ids(), [9000])
        # 900 s / 60 s = 15 positions: orders with >= 16 orders ahead are held.
        held = {
            self.order(9000 + i).pk for i in range(16, 100)
        }
        outside = {
            pk for pk, code in result.skipped.items()
            if code == auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW
        }
        self.assertEqual(outside, held)

    def test_window_holds_orders_even_when_equipment_is_free(self):
        self.release(100)
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        # Make every CHE idle again without finishing any order.
        EquipmentState.objects.filter(site=self.site).update(
            is_available=True, working=False, is_dispatched=False,
        )
        ExecutionOperation.objects.filter(order__site=self.site).exclude(
            status=ExecutionOperation.PLANNED,
        ).update(status=ExecutionOperation.PLANNED)
        self.order(9000).__class__.objects.filter(site=self.site, tos_order_id=9000).update(
            status=ExecutionOrder.RELEASED,
        )
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        started = self.started_ids()
        self.assertTrue(all(oid < 9016 for oid in started), started)
        self.assertIn(
            auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW, set(result.skipped.values()),
        )

    def test_in_progress_orders_continue_regardless_of_window(self):
        self.release(100)
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        far = self.order(9090)
        ExecutionOrder.objects.filter(pk=far.pk).update(status=ExecutionOrder.IN_PROGRESS)
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertNotEqual(
            result.skipped.get(far.pk), auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW,
        )

    def test_visit_gate_is_checked_before_window(self):
        CarrierVisitProjection.objects.filter(pk=self.visit.pk).update(status="Arrived")
        self.release(100)
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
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

    def test_time_passing_moves_orders_into_the_window(self):
        self.release(100)
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        window = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertIsNotNone(window)
        before = window.outside_order_ids
        self.assertTrue(before)
        self.set_sim_ms(20 * 60 * 1000)
        later = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertLess(len(later.outside_order_ids), len(before))

    def test_next_retry_delay_is_none_when_nothing_is_held(self):
        self.release(3)
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertIsNone(auto_dispatch_service.next_window_retry_delay(self.site.pk))

    def test_starvation_guard_never_holds_the_head_of_an_idle_queue(self):
        self.release(100)
        result = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertNotEqual(
            result.skipped.get(self.order(9000).pk),
            auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW,
        )
        self.assertEqual(self.order(9000).status, ExecutionOrder.IN_PROGRESS)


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
            deadline = __import__("time").monotonic() + 3
            while not calls and __import__("time").monotonic() < deadline:
                __import__("time").sleep(0.02)
        finally:
            worker.stop()
        self.assertIn(7, calls)
