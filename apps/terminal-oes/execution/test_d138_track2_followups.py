"""D-138 Track 2 follow-ups (OES): per-QC-work-queue EDT, worker lock, QA gaps.

Backlog: Dev Team Notes/04 Backlog.md, "D-138 Track 2 post-PR #184 follow-ups".
QA: Dev Team Notes/reviews/QA-PR184-46ce669-2026-12-23.md (m2, m3 survivors
W01, W07, W10, W11).

* (b) the coalescing worker's window-retry refresh must not run DB queries
  while holding the worker condition, and must close old connections around
  its background-thread DB access.
* (c) EDT is grouped per QC work queue (released event work_queue_id,
  falling back to crane_id, then to the vessel visit for old events).
* W01 the dispatch window is off by default.
* W07 in-progress orders are never held by the window.
* W10 a sweep that holds orders schedules a window retry on the worker.
* W11 the retry delay is wall time: simulated seconds / time_scale.
"""

import threading
import time
from unittest import mock

from django.test import TestCase, override_settings

from .models import ExecutionOperation, ExecutionOrder, SimulationSession
from .services import auto_dispatch as auto_dispatch_service
from .services import dispatch_window
from .services.ingestion import ingest_released_order
from .test_d138_burst_coalescing import _released_order_payload
from .test_d138_dispatch_window import WINDOW, DispatchWindowTestBase

OUTSIDE = auto_dispatch_service.DISPATCH_OUTSIDE_WINDOW


@override_settings(**WINDOW)
class PerWorkQueueEdtTests(DispatchWindowTestBase):
    def release_with_queue(self, oid, *, priority, work_queue_id=None, crane_id=None,
                           visit_id="default", block="BLOCK01"):
        vid = self.visit_id if visit_id == "default" else visit_id
        slot_id, slot_code = self.slots[block][oid % 40]
        payload = _released_order_payload(
            oid, block=block, slot_id=slot_id, slot_code=slot_code,
            lanes=self.lanes, enterprise=self.enterprise, site=self.site,
            priority=priority, visit_id=vid,
        )
        if work_queue_id is not None:
            payload["data"]["order"]["work_queue_id"] = work_queue_id
        if crane_id is not None:
            payload["data"]["order"]["crane_id"] = crane_id
        ingest_released_order(f"scms/v2/demo/site/tos/orders/{oid}/released", payload)
        return self.order(oid)

    def plan(self):
        return auto_dispatch_service.dispatch_window_plan(self.site.pk)

    def test_two_qc_work_queues_of_one_visit_have_independent_edt_sequences(self):
        # One visit, two QC work queues, interleaved in sweep order:
        # A0 B0 A1 B1 ... each queue's k-th order has position k in its queue.
        a = [self.release_with_queue(9100 + i, priority=10 + 2 * i, work_queue_id=1, crane_id=1) for i in range(20)]
        b = [self.release_with_queue(9200 + i, priority=11 + 2 * i, work_queue_id=2, crane_id=2) for i in range(20)]
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=600):
            plan = self.plan()
        # Idle QC: anchor = now, EDT = position * 60. W=600 -> positions 0..10 in.
        for queue in (a, b):
            for k, order in enumerate(queue):
                if k <= 10:
                    self.assertNotIn(order.pk, plan.outside_order_ids, (k, order.tos_order_id))
                else:
                    self.assertIn(order.pk, plan.outside_order_ids, (k, order.tos_order_id))

    def test_busy_queue_does_not_delay_the_other_qc_queue(self):
        a = [self.release_with_queue(9100 + i, priority=10 + 2 * i, work_queue_id=1) for i in range(3)]
        b = [self.release_with_queue(9200 + i, priority=11 + 2 * i, work_queue_id=2) for i in range(3)]
        # QC of queue A is busy with its head order.
        ExecutionOrder.objects.filter(pk=a[0].pk).update(status=ExecutionOrder.IN_PROGRESS)
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=1):
            plan = self.plan()
        # Queue B is idle: its head is protected by the starvation guard and is
        # not pushed behind queue A's work.
        self.assertNotIn(b[0].pk, plan.outside_order_ids)
        self.assertIn(b[1].pk, plan.outside_order_ids)
        # Queue A is busy: anchor = now + 60, so even its next order is held.
        self.assertIn(a[1].pk, plan.outside_order_ids)

    def test_crane_id_groups_when_work_queue_is_absent(self):
        a = [self.release_with_queue(9100 + i, priority=10 + 2 * i, crane_id=1) for i in range(12)]
        b = [self.release_with_queue(9200 + i, priority=11 + 2 * i, crane_id=2) for i in range(12)]
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=600):
            plan = self.plan()
        self.assertNotIn(a[10].pk, plan.outside_order_ids)
        self.assertIn(a[11].pk, plan.outside_order_ids)
        self.assertNotIn(b[10].pk, plan.outside_order_ids)
        self.assertIn(b[11].pk, plan.outside_order_ids)

    def test_orders_without_queue_identity_keep_per_visit_grouping(self):
        # Events released before the work queue was added: per-visit grouping.
        orders = [self.release_with_queue(9100 + i, priority=10 + i) for i in range(12)]
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=600):
            plan = self.plan()
        self.assertNotIn(orders[10].pk, plan.outside_order_ids)
        self.assertIn(orders[11].pk, plan.outside_order_ids)

    def test_same_work_queue_id_on_two_visits_stays_separate_per_visit(self):
        from .models import CarrierVisitProjection

        CarrierVisitProjection.objects.create(
            site=self.site, source_visit_id=777, status=CarrierVisitProjection.IN_OPERATION,
        )
        a = [self.release_with_queue(9100 + i, priority=10 + i, work_queue_id=5) for i in range(12)]
        c = [self.release_with_queue(9300 + i, priority=30 + i, work_queue_id=5, visit_id=777) for i in range(2)]
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=600):
            plan = self.plan()
        self.assertIn(a[11].pk, plan.outside_order_ids)
        for order in c:
            self.assertNotIn(order.pk, plan.outside_order_ids)

    def test_ties_keep_sweep_order_within_a_queue(self):
        # Equal priority: tos_order_id then pk decide the position.
        x = self.release_with_queue(9105, priority=10, work_queue_id=1)
        y = self.release_with_queue(9101, priority=10, work_queue_id=1)
        z = self.release_with_queue(9103, priority=10, work_queue_id=1)
        with override_settings(OES_DISPATCH_WINDOW_SECONDS=60):
            plan = self.plan()
        # Idle: position 0 guarded, position 1 EDT 60 <= 60, position 2 EDT 120 > 60.
        self.assertNotIn(y.pk, plan.outside_order_ids)
        self.assertNotIn(z.pk, plan.outside_order_ids)
        self.assertIn(x.pk, plan.outside_order_ids)


class WindowMutationGapTests(DispatchWindowTestBase):
    def test_w01_dispatch_window_is_off_by_default(self):
        import os
        from terminal_oes import settings as settings_module

        self.assertEqual(dispatch_window.window_seconds(), 0.0)
        self.assertFalse(dispatch_window.enabled())
        if os.environ.get("OES_DISPATCH_WINDOW_SECONDS") is None:
            self.assertEqual(float(settings_module.OES_DISPATCH_WINDOW_SECONDS), 0.0)
        from django.conf import settings
        sentinel = object()
        saved = getattr(settings, "OES_DISPATCH_WINDOW_SECONDS", sentinel)
        del settings.OES_DISPATCH_WINDOW_SECONDS
        try:
            self.assertEqual(dispatch_window.window_seconds(), 0.0)
        finally:
            if saved is not sentinel:
                settings.OES_DISPATCH_WINDOW_SECONDS = saved

    @override_settings(**WINDOW)
    def test_w07_in_progress_order_is_never_in_the_outside_set(self):
        self.release(100)
        self.sweep()
        self.finish_qc_cycle(9000)
        far = self.order(9090)
        ExecutionOrder.objects.filter(pk=far.pk).update(status=ExecutionOrder.IN_PROGRESS)
        self.assertEqual(
            ExecutionOperation.objects.get(order=far, sequence=1).status,
            ExecutionOperation.PLANNED,
        )
        plan = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertIn(self.order(9091).pk, plan.outside_order_ids)
        self.assertNotIn(far.pk, plan.outside_order_ids)
        self.assertNotIn(far.pk, plan.enters_in_sim_seconds)

    @override_settings(**WINDOW)
    def test_w07_sweep_never_holds_an_in_progress_order_listed_as_outside(self):
        # Even if a window plan listed an in-progress order as outside, the
        # sweep only applies the window to released (not yet started) orders.
        self.release(100)
        self.sweep()
        far = self.order(9090)
        ExecutionOrder.objects.filter(pk=far.pk).update(status=ExecutionOrder.IN_PROGRESS)
        plan = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        plan.outside_order_ids.add(far.pk)
        with mock.patch.object(dispatch_window, "build_plan", return_value=plan):
            result = self.sweep()
        self.assertNotEqual(result.skipped.get(far.pk), OUTSIDE)
        self.assertEqual(result.skipped.get(self.order(9091).pk), OUTSIDE)

    @override_settings(**WINDOW)
    def test_w10_sweep_that_holds_orders_schedules_a_worker_retry(self):
        self.release(100)
        self.sweep()
        self.finish_qc_cycle(9000)
        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=lambda sid: None, debounce_seconds=0.01, max_delay_seconds=0.05,
        )
        with auto_dispatch_service.use_coalescing_dispatcher(worker):
            self.sweep()
        self.assertIn(self.site.pk, worker._window_retries)
        self.assertGreater(worker._window_retries[self.site.pk], time.monotonic() - 1)

    @override_settings(**WINDOW)
    def test_w11_retry_delay_is_divided_by_time_scale(self):
        self.release(100)
        self.sweep()
        self.finish_qc_cycle(9000)
        self.sweep()
        SimulationSession.objects.filter(pk=self.session.pk).update(time_scale=1.0)
        base = auto_dispatch_service.next_window_retry_delay(self.site.pk)
        self.assertIsNotNone(base)
        SimulationSession.objects.filter(pk=self.session.pk).update(time_scale=4.0)
        scaled = auto_dispatch_service.next_window_retry_delay(self.site.pk)
        self.assertIsNotNone(scaled)
        # The unscaled delay is capped at MAX_RETRY_WALL_SECONDS (30 s): the
        # earliest held order enters in 60 simulated seconds.
        self.assertEqual(base, dispatch_window.MAX_RETRY_WALL_SECONDS)
        plan = auto_dispatch_service.dispatch_window_plan(self.site.pk)
        self.assertEqual(plan.time_scale, 4.0)
        sim_wait = min(
            w for w in plan.enters_in_sim_seconds.values() if w is not None and w > 0
        )
        self.assertAlmostEqual(scaled, sim_wait / 4.0, places=6)
        self.assertLess(scaled, base)
        # A larger scale brings the wall delay under the cap proportionally.
        SimulationSession.objects.filter(pk=self.session.pk).update(time_scale=8.0)
        self.assertAlmostEqual(
            auto_dispatch_service.next_window_retry_delay(self.site.pk), sim_wait / 8.0, places=6,
        )


class _RecordingCondition:
    """Wraps a worker condition and records whether it is held by this thread."""

    def __init__(self, cond):
        self._cond = cond
        self.depth = threading.local()

    def held(self):
        return getattr(self.depth, "value", 0) > 0

    def __enter__(self):
        self._cond.acquire()
        self.depth.value = getattr(self.depth, "value", 0) + 1
        return self

    def __exit__(self, *exc):
        self.depth.value -= 1
        self._cond.release()
        return False

    def __getattr__(self, name):
        return getattr(self._cond, name)


class WindowRetryLockTests(TestCase):
    def make_worker(self, source):
        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=lambda sid: None, debounce_seconds=0.01, max_delay_seconds=0.05,
        )
        worker.set_window_retry_source(source)
        rec = _RecordingCondition(worker._cond)
        worker._cond = rec
        return worker, rec

    def test_b_retry_source_db_query_runs_outside_the_worker_condition(self):
        held_during_query = []
        holder = {}

        def source():
            held_during_query.append(holder["rec"].held())
            return {}

        worker, rec = self.make_worker(source)
        holder["rec"] = rec
        worker.start()
        try:
            deadline = time.monotonic() + 3
            while len(held_during_query) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            worker.stop()
        self.assertGreaterEqual(len(held_during_query), 1)
        self.assertEqual(set(held_during_query), {False})

    def test_b_enqueue_is_not_blocked_by_a_slow_retry_source(self):
        in_query = threading.Event()
        release = threading.Event()

        def source():
            in_query.set()
            release.wait(5)
            return {}

        worker, rec = self.make_worker(source)
        worker.start()
        try:
            self.assertTrue(in_query.wait(3))
            started = time.monotonic()
            worker.enqueue(3)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            worker.stop()
        self.assertLess(elapsed, 1.0)

    def test_b_retry_refresh_closes_old_connections_around_db_access(self):
        events = []

        def source():
            events.append("query")
            return {5: 10.0}

        worker, rec = self.make_worker(source)
        with mock.patch.object(
            auto_dispatch_service, "close_old_connections", side_effect=lambda: events.append("close"),
        ):
            worker._refresh_window_retries()
        self.assertIn("query", events)
        q = events.index("query")
        self.assertIn("close", events[:q])
        self.assertIn("close", events[q + 1:])
        self.assertIn(5, worker._window_retries)

    def test_b_refresh_keeps_an_earlier_retry_scheduled_meanwhile(self):
        worker_box = {}

        def source():
            # A sweep schedules an earlier retry while the query runs unlocked.
            worker_box["w"].schedule_window_retry(5, 0.1)
            return {5: 20.0, 6: 20.0}

        worker, rec = self.make_worker(source)
        worker_box["w"] = worker
        worker._refresh_window_retries()
        self.assertLess(worker._window_retries[5], time.monotonic() + 1.0)
        self.assertIn(6, worker._window_retries)

    def test_b_refresh_result_is_dropped_when_the_worker_stops_meanwhile(self):
        worker_box = {}

        def source():
            worker_box["w"]._stopping = True
            return {5: 1.0}

        worker, rec = self.make_worker(source)
        worker_box["w"] = worker
        worker._refresh_window_retries()
        self.assertNotIn(5, worker._window_retries)

    def test_b_refresh_result_is_dropped_when_the_source_changes_meanwhile(self):
        worker_box = {}

        def source():
            worker_box["w"].set_window_retry_source(lambda: {})
            return {5: 1.0}

        worker, rec = self.make_worker(source)
        worker_box["w"] = worker
        worker._refresh_window_retries()
        self.assertNotIn(5, worker._window_retries)

    def test_b_failing_source_is_logged_and_closes_connections(self):
        def source():
            raise RuntimeError("db down")

        worker, rec = self.make_worker(source)
        with mock.patch.object(auto_dispatch_service, "close_old_connections") as close:
            worker._refresh_window_retries()
        self.assertGreaterEqual(close.call_count, 2)
        self.assertEqual(worker._window_retries, {})
