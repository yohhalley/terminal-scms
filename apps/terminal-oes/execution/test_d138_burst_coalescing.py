"""D-138 Track 1: OES 100-order burst coalescing, deferred bootstrap snapshot,
and undispatchable-order skip scaling regression tests.
"""

from io import StringIO
import json
import threading
import time
from unittest.mock import Mock, patch
import uuid

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import (
    CarrierVisitProjection,
    EnterpriseProjection,
    EquipmentCommand,
    EquipmentState,
    ExecutionOrder,
    Handoff,
    SimulationSession,
    SiteProjection,
)
from .services import auto_dispatch as auto_dispatch_service
from .services import dispatch as dispatch_service
from .services import handoffs as handoffs_service
from .services.ingestion import ingest_released_order
from .services.sparkplug_runtime import process_sparkplug_message
from .sparkplug import encode_payload
from .test_d132_100box_two_block import import_100_snapshot
from .test_handoffs import QC_TYPE, RTG_TYPE, TT_TYPE, HandoffTestBase


def _released_order_payload(
    order_id, *, block, slot_id, slot_code, lanes, enterprise, site, priority=100, visit_id=None,
):
    tl_id = lanes[block]
    legs = [
        {
            "id": order_id * 100 + 1, "sequence": 1, "leg_kind": "handle",
            "status": "planned", "movement_mode": "road",
            "equipment_type": QC_TYPE, "start_position": 9000 + order_id, "end_position": lanes["QC01"],
        },
        {
            "id": order_id * 100 + 2, "sequence": 2, "leg_kind": "move",
            "status": "planned", "movement_mode": "road",
            "equipment_type": TT_TYPE, "start_position": lanes["QC01"], "end_position": tl_id,
        },
        {
            "id": order_id * 100 + 3, "sequence": 3, "leg_kind": "handle",
            "status": "planned", "movement_mode": "road",
            "equipment_type": RTG_TYPE, "start_position": tl_id, "end_position": slot_id,
            "destination_inventory_position_id": 6000 + order_id,
            "destination_position_code": slot_code,
        },
    ]
    order_doc = {
        "id": order_id, "status": "released", "priority": priority,
        "container_number": 8000 + order_id,
        "container_unit_number": f"QZXU{100000 + order_id}1",
        "released_at": timezone.now().isoformat(),
    }
    if visit_id is not None:
        order_doc["carrier_visit_ids"] = [visit_id]
    return {
        "schema": "scms.order.released.v1",
        "event_id": str(uuid.uuid4()),
        "occurred_at": timezone.now().isoformat(),
        "enterprise": {
            "id": str(enterprise.source_id), "code": enterprise.code, "name": enterprise.name,
        },
        "site": {
            "id": str(site.source_id), "code": site.code, "name": site.name,
            "source_location_id": site.source_location_id,
        },
        "terminal": {"id": site.source_location_id, "code": site.code},
        "data": {"order": order_doc, "legs": legs},
    }



def _complete_h1_transfer(qc_cmd, tt_cmd, *, at_ms):
    with transaction.atomic():
        handoffs_service.apply_handoff_completed(
            qc_cmd, {}, result_id=str(uuid.uuid4()), event_ms=at_ms,
        )
    with transaction.atomic():
        handoffs_service.apply_handoff_completed(
            tt_cmd, {}, result_id=str(uuid.uuid4()), event_ms=at_ms,
        )
    dispatch_service.apply_command_event(qc_cmd.pk, "completed", event_ms=at_ms + 2_000)


def _d132_large_bootstrap_payload(snapshot):
    """Wrap the 2-block snapshot in a session bootstrap payload."""
    return {"projection": snapshot, "padding": "x" * 8192}


class D138BurstCoalescingUnitTests(TestCase):
    """Requirement 1: CoalescingAutoDispatchWorker collapses burst enqueues off the caller thread."""

    def test_coalescing_worker_collapses_100_enqueues_into_minimal_sweeps(self):
        sweep_threads = []
        swept_sites = []

        def fake_sweep(site_id):
            sweep_threads.append(threading.get_ident())
            swept_sites.append(site_id)

        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=fake_sweep,
            debounce_seconds=0.05,
            max_delay_seconds=0.25,
        )
        worker.start()
        try:
            for _ in range(100):
                worker.enqueue(42)
            self.assertTrue(worker.drain(timeout=5.0))
        finally:
            worker.stop(timeout=5.0)

        self.assertGreaterEqual(worker.sweep_count, 1)
        self.assertLessEqual(worker.sweep_count, 3)
        self.assertEqual(swept_sites, [42] * worker.sweep_count)
        self.assertTrue(all(tid != threading.get_ident() for tid in sweep_threads))

    def test_coalescing_worker_resweeps_when_enqueue_arrives_during_active_sweep(self):
        first_started = threading.Event()
        allow_first_finish = threading.Event()
        calls = []

        def fake_sweep(site_id):
            calls.append(site_id)
            if len(calls) == 1:
                first_started.set()
                allow_first_finish.wait(timeout=5.0)

        worker = auto_dispatch_service.CoalescingAutoDispatchWorker(
            sweep_fn=fake_sweep,
            debounce_seconds=0.01,
            max_delay_seconds=0.05,
        )
        worker.start()
        try:
            worker.enqueue(7)
            self.assertTrue(first_started.wait(timeout=5.0))
            # Arrive while sweep #1 is still executing: must schedule a follow-up sweep.
            worker.enqueue(7)
            allow_first_finish.set()
            self.assertTrue(worker.drain(timeout=5.0))
        finally:
            worker.stop(timeout=5.0)

        self.assertEqual(calls, [7, 7])
        self.assertEqual(worker.sweep_count, 2)


class D138DeferredBootstrapPayloadTests(HandoffTestBase):
    """Requirement 2: session locks never select bootstrap_payload; RTG sweeps load snapshot at most once."""

    tt_ids = (11, 12, 13, 14)

    def setUp(self):
        super().setUp()
        self.snapshot, self.slots, self.lanes = import_100_snapshot()
        self.site.snapshot_payload = self.snapshot
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["snapshot_payload", "auto_dispatch_enabled"])
        self.session.bootstrap_payload = _d132_large_bootstrap_payload(self.snapshot)
        self.session.save(update_fields=["bootstrap_payload"])
        ExecutionOrder.objects.all().delete()
        self.rtg01 = self.rtg
        self.rtg02 = self.che(22, "RTG02", RTG_TYPE, "RTG")

    def _release_order(self, order_id, block="BLOCK01", slot_index=0, visit_id=None):
        slot_id, slot_code = self.slots[block][slot_index]
        payload = _released_order_payload(
            order_id, block=block, slot_id=slot_id, slot_code=slot_code,
            lanes=self.lanes, enterprise=self.enterprise, site=self.site, visit_id=visit_id,
        )
        topic = f"scms/v2/{self.enterprise.code}/{self.site.code}/tos/orders/{order_id}/released"
        return ingest_released_order(topic, payload)

    def test_dispatch_next_operation_session_lock_defers_bootstrap_payload(self):
        self.site.auto_dispatch_enabled = False
        self.site.save(update_fields=["auto_dispatch_enabled"])
        order = self._release_order(7001, block="BLOCK01", slot_index=0)

        with CaptureQueriesContext(connection) as queries:
            dispatch_service.dispatch_next_operation(order.pk)

        session_sqls = [q["sql"] for q in queries if "execution_simulationsession" in q["sql"]]
        self.assertTrue(session_sqls, "Expected SimulationSession to be queried/locked.")
        # S6 (D-152 T-QC): a qc_discharge reads the session-frozen snapshot once,
        # in its own unlocked read. The session lock itself still defers it.
        lock_sqls = [sql for sql in session_sqls if "bootstrap_payload" not in sql]
        self.assertTrue(lock_sqls, "Expected the session row to be locked without bootstrap_payload.")
        bootstrap_reads = [sql for sql in session_sqls if "bootstrap_payload" in sql]
        self.assertLessEqual(len(bootstrap_reads), 1, bootstrap_reads)

    def test_record_command_event_session_lock_defers_bootstrap_payload(self):
        self.site.auto_dispatch_enabled = False
        self.site.save(update_fields=["auto_dispatch_enabled"])
        order = self._release_order(7002, block="BLOCK01", slot_index=1)
        dispatch_service.dispatch_next_operation(order.pk)
        qc_cmd = EquipmentCommand.objects.get(assignment__operation__order=order, assignment__equipment=self.qc)

        with CaptureQueriesContext(connection) as queries:
            dispatch_service.apply_command_event(qc_cmd.pk, "completed", event_ms=10_000)

        session_sqls = [q["sql"] for q in queries if "execution_simulationsession" in q["sql"]]
        self.assertTrue(session_sqls)
        for sql in session_sqls:
            self.assertNotIn("bootstrap_payload", sql)

    def test_sparkplug_ddata_active_session_defers_bootstrap_and_site_snapshots(self):
        payload = encode_payload(
            [
                {"name": "Identity/Id", "type": "Int32", "value": self.qc.tos_che_id},
                {"name": "State/PoweredOn", "type": "Boolean", "value": True},
                {"name": "State/IsAvailable", "type": "Boolean", "value": True},
                {"name": "State/Working", "type": "Boolean", "value": False},
                {"name": "Sim/TimeMs", "type": "Int64", "value": 15_000},
            ],
            sequence=1,
            timestamp_ms=15_000,
        )
        topic = (
            f"spBv1.0/{self.session.sparkplug_group_id}/DDATA/"
            f"{self.session.sparkplug_node_id}/QC01"
        )
        with CaptureQueriesContext(connection) as queries:
            process_sparkplug_message(topic, payload)

        for q in queries:
            self.assertNotIn("bootstrap_payload", q["sql"])
            self.assertNotIn("snapshot_payload", q["sql"])

    def test_two_block_rtg_sweep_loads_bootstrap_payload_at_most_once(self):
        self.site.auto_dispatch_enabled = False
        self.site.save(update_fields=["auto_dispatch_enabled"])
        o1 = self._release_order(7010, block="BLOCK01", slot_index=0)
        o2 = self._release_order(7011, block="BLOCK02", slot_index=0)
        for idx, order in enumerate((o1, o2)):
            dispatch_service.dispatch_next_operation(order.pk)
            qc_cmd = EquipmentCommand.objects.get(assignment__operation__order=order, assignment__equipment=self.qc)
            tt_cmd = EquipmentCommand.objects.filter(assignment__operation__order=order).exclude(pk=qc_cmd.pk).get()
            t_ms = 20_000 + idx * 10_000
            _complete_h1_transfer(qc_cmd, tt_cmd, at_ms=t_ms)

        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])

        with CaptureQueriesContext(connection) as queries:
            sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        self.assertEqual(set(sweep.dispatched_order_ids), {o1.pk, o2.pk})
        bootstrap_queries = [q["sql"] for q in queries if "bootstrap_payload" in q["sql"]]
        self.assertLessEqual(
            len(bootstrap_queries), 1,
            f"Expected bootstrap_payload to be loaded at most once per sweep, saw {len(bootstrap_queries)}",
        )
        for q in bootstrap_queries:
            self.assertNotIn("FOR UPDATE", q.upper())


class D138UndispatchableOrderSkipTests(HandoffTestBase):
    """Requirement 3: skip undispatchable orders cleanly without O(N) locks or starvation."""

    tt_ids = (11, 12, 13, 14)

    def setUp(self):
        super().setUp()
        self.snapshot, self.slots, self.lanes = import_100_snapshot()
        self.site.snapshot_payload = self.snapshot
        self.site.auto_dispatch_enabled = False
        self.site.save(update_fields=["snapshot_payload", "auto_dispatch_enabled"])
        self.session.bootstrap_payload = _d132_large_bootstrap_payload(self.snapshot)
        self.session.save(update_fields=["bootstrap_payload"])
        ExecutionOrder.objects.all().delete()
        self.rtg01 = self.rtg
        self.rtg02 = self.che(22, "RTG02", RTG_TYPE, "RTG")

    def _ingest_n_orders(self, count, *, start_id=8000, visit_id=None):
        orders = []
        idx_by_block = {"BLOCK01": 0, "BLOCK02": 0}
        for i in range(count):
            block = "BLOCK01" if i % 2 == 0 else "BLOCK02"
            slot_id, slot_code = self.slots[block][idx_by_block[block]]
            idx_by_block[block] += 1
            oid = start_id + i
            payload = _released_order_payload(
                oid, block=block, slot_id=slot_id, slot_code=slot_code,
                lanes=self.lanes, enterprise=self.enterprise, site=self.site,
                priority=10 + i, visit_id=visit_id,
            )
            topic = f"scms/v2/{self.enterprise.code}/{self.site.code}/tos/orders/{oid}/released"
            orders.append(ingest_released_order(topic, payload))
        return orders

    def test_100_released_orders_sweep_skips_99_without_dispatch_thrashing(self):
        orders = self._ingest_n_orders(100)
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])

        with patch.object(
            dispatch_service, "dispatch_next_operation",
            wraps=dispatch_service.dispatch_next_operation,
        ) as spy, CaptureQueriesContext(connection) as queries:
            sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        self.assertEqual(sweep.dispatched_order_ids, [orders[0].pk])
        self.assertEqual(len(sweep.skipped), 99)
        self.assertTrue(all(code == dispatch_service.DISPATCH_NO_EQUIPMENT for code in sweep.skipped.values()))
        self.assertEqual(spy.call_count, 1)
        self.assertLessEqual(
            len(queries), 55,
            f"100-order sweep ran {len(queries)} SQL queries; expected <= 55.",
        )
        # S6 (D-152 T-QC): the one dispatched qc_discharge reads the frozen
        # snapshot once; the 99 skipped orders do not read it.
        bootstrap_reads = [q["sql"] for q in queries if "bootstrap_payload" in q["sql"]]
        self.assertLessEqual(len(bootstrap_reads), 1, bootstrap_reads)
        for sql in bootstrap_reads:
            self.assertNotIn("FOR UPDATE", sql)

    def test_100_preplanned_visit_orders_skipped_without_locking(self):
        visit_id = 404
        CarrierVisitProjection.objects.create(
            site=self.site, source_visit_id=visit_id,
            status="Inbound", revision=1,
        )
        self._ingest_n_orders(100, start_id=8200, visit_id=visit_id)
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])

        with patch.object(
            dispatch_service, "dispatch_next_operation",
            wraps=dispatch_service.dispatch_next_operation,
        ) as spy, CaptureQueriesContext(connection) as queries:
            sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        self.assertEqual(sweep.dispatched_order_ids, [])
        self.assertEqual(len(sweep.skipped), 100)
        self.assertTrue(
            all(code == dispatch_service.DISPATCH_VISIT_NOT_IN_OPERATION for code in sweep.skipped.values())
        )
        self.assertEqual(spy.call_count, 0)
        self.assertLessEqual(len(queries), 15)

    def test_busy_qc_and_busy_block02_do_not_starve_idle_block01_h2(self):
        def release_one(oid, block, slot_idx):
            slot_id, slot_code = self.slots[block][slot_idx]
            payload = _released_order_payload(
                oid, block=block, slot_id=slot_id, slot_code=slot_code,
                lanes=self.lanes, enterprise=self.enterprise, site=self.site,
            )
            topic = f"scms/v2/{self.enterprise.code}/{self.site.code}/tos/orders/{oid}/released"
            return ingest_released_order(topic, payload)

        first = release_one(8501, "BLOCK02", 0)
        second = release_one(8502, "BLOCK01", 0)
        for idx, order in enumerate((first, second)):
            dispatch_service.dispatch_next_operation(order.pk)
            qc_cmd = EquipmentCommand.objects.get(assignment__operation__order=order, assignment__equipment=self.qc)
            tt_cmd = EquipmentCommand.objects.filter(assignment__operation__order=order).exclude(pk=qc_cmd.pk).get()
            t_ms = 30_000 + idx * 10_000
            _complete_h1_transfer(qc_cmd, tt_cmd, at_ms=t_ms)

        EquipmentState.objects.filter(pk__in=[self.qc.pk, self.rtg02.pk]).update(
            is_available=False, working=True,
        )
        extra = [release_one(8510 + i, "BLOCK01", i + 1) for i in range(20)]

        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])

        with patch.object(
            dispatch_service, "dispatch_next_operation",
            wraps=dispatch_service.dispatch_next_operation,
        ) as spy:
            sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        self.assertEqual(sweep.dispatched_order_ids, [second.pk])
        self.assertEqual(sweep.skipped.get(first.pk), dispatch_service.DISPATCH_NO_EQUIPMENT)
        for o in extra:
            self.assertEqual(sweep.skipped.get(o.pk), dispatch_service.DISPATCH_NO_EQUIPMENT)
        self.assertLessEqual(spy.call_count, 2)


class D138HundredOrderBurstRegressionTests(TransactionTestCase):
    """Requirements 1, 4, 5: End-to-end 100-order MQTT burst with auto-dispatch enabled."""

    def _setup_d132_site(self):
        snapshot, slots, lanes = import_100_snapshot()
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="demo", name="Demo",
        )
        site = SiteProjection.objects.create(
            source_id=uuid.uuid4(),
            enterprise=enterprise,
            source_location_id=1,
            code="site",
            name="Site",
            projection_status=SiteProjection.READY,
            snapshot_payload=snapshot,
            auto_dispatch_enabled=True,
        )
        session = SimulationSession.objects.create(
            site=site,
            configuration_revision=1,
            configuration_checksum="d138-checksum",
            bootstrap_payload=_d132_large_bootstrap_payload(snapshot),
            desired_state=SimulationSession.RUNNING_DESIRED,
            actual_state=SimulationSession.RUNNING,
            sparkplug_group_id="scms-v2-demo-site",
            sparkplug_node_id="sim-d138",
            node_connected=True,
            seed=138,
            start_epoch_ms=1_700_000_000_000,
        )
        now = timezone.now()
        ches = {}
        for che_id, name, type_id, code in (
            (1, "QC01", QC_TYPE, "STS"),
            (11, "TT01", TT_TYPE, "TT"),
            (12, "TT02", TT_TYPE, "TT"),
            (13, "TT03", TT_TYPE, "TT"),
            (14, "TT04", TT_TYPE, "TT"),
            (21, "RTG01", RTG_TYPE, "RTG"),
            (22, "RTG02", RTG_TYPE, "RTG"),
        ):
            ches[name] = EquipmentState.objects.create(
                site=site,
                simulation_session=session,
                tos_che_id=che_id,
                name=name,
                sparkplug_device_id=name,
                equipment_type_id=type_id,
                equipment_type_code=code,
                powered_on=True,
                is_available=True,
                working=False,
                is_dispatched=False,
                is_in_maintenance=False,
                device_connected=True,
                data_valid=True,
                last_seen_at=now,
            )
        return enterprise, site, session, ches, slots, lanes

    @override_settings(
        SPARKPLUG_HOST_ID="PRIMARY-OES",
        AUTO_DISPATCH_COALESCE_DELAY_SECONDS=0.15,
        AUTO_DISPATCH_COALESCE_MAX_DELAY_SECONDS=2.0,
    )
    @patch("execution.management.commands.run_mqtt_consumer.connect")
    @patch("execution.management.commands.run_mqtt_consumer.create_client")
    def test_100_order_mqtt_burst_coalesces_and_dispatches_cleanly(self, create, connect):
        enterprise, site, session, ches, slots, lanes = self._setup_d132_site()
        client = create.return_value
        client.publish.return_value = Mock()
        reason_code = Mock(is_failure=False)

        messages = []
        idx_by_block = {"BLOCK01": 0, "BLOCK02": 0}
        for i in range(100):
            block = "BLOCK01" if i % 2 == 0 else "BLOCK02"
            slot_id, slot_code = slots[block][idx_by_block[block]]
            idx_by_block[block] += 1
            oid = 9000 + i
            payload = _released_order_payload(
                oid, block=block, slot_id=slot_id, slot_code=slot_code,
                lanes=lanes, enterprise=enterprise, site=site, priority=10 + i,
            )
            topic = f"scms/v2/{enterprise.code}/{site.code}/tos/orders/{oid}/released"
            messages.append(Mock(topic=topic, payload=json.dumps(payload).encode("utf-8")))

        sweep_threads = []
        sweep_done = threading.Event()
        original_sweep = auto_dispatch_service.auto_dispatch_sweep

        def counting_sweep(site_or_session):
            sweep_threads.append(threading.get_ident())
            try:
                return original_sweep(site_or_session)
            finally:
                sweep_done.set()

        consumer_thread_id = threading.get_ident()

        def run_loop(**_kwargs):
            client.on_connect(client, None, None, reason_code, None)
            for msg in messages:
                client.on_message(client, None, msg)
            self.assertTrue(sweep_done.wait(timeout=10.0))
            raise KeyboardInterrupt

        client.loop_forever.side_effect = run_loop

        with patch.object(auto_dispatch_service, "auto_dispatch_sweep", side_effect=counting_sweep):
            call_command("run_mqtt_consumer", stdout=StringIO())

        client.reconnect_delay_set.assert_called_once()
        self.assertIsNotNone(client.on_disconnect)

        self.assertEqual(ExecutionOrder.objects.filter(site=site).count(), 100)
        self.assertGreaterEqual(len(sweep_threads), 1)
        self.assertLessEqual(
            len(sweep_threads), 10,
            f"Expected burst sweeps to coalesce (<=10), got {len(sweep_threads)}.",
        )
        self.assertTrue(
            all(tid != consumer_thread_id for tid in sweep_threads),
            "Sweeps must run off the paho on_message thread to prevent keepalive timeouts.",
        )

        first_order = ExecutionOrder.objects.get(site=site, tos_order_id=9000)
        self.assertEqual(first_order.status, ExecutionOrder.IN_PROGRESS)
        self.assertEqual(EquipmentCommand.objects.filter(assignment__operation__order=first_order).count(), 2)
        self.assertEqual(ExecutionOrder.objects.filter(site=site, status=ExecutionOrder.RELEASED).count(), 99)

        # Subsequent CHE-idle events keep draining the remaining orders across all 4 TTs and both RTGs.
        for step in range(3):
            order = ExecutionOrder.objects.get(site=site, tos_order_id=9000 + step)
            self.assertEqual(order.status, ExecutionOrder.IN_PROGRESS)
            qc_cmd = EquipmentCommand.objects.get(
                assignment__operation__order=order, assignment__equipment=ches["QC01"],
            )
            tt_cmd = EquipmentCommand.objects.filter(
                assignment__operation__order=order,
            ).exclude(pk=qc_cmd.pk).get()
            t_ms = 50_000 + step * 20_000
            _complete_h1_transfer(qc_cmd, tt_cmd, at_ms=t_ms)

        # Orders 9000..9003 are now IN_PROGRESS (using all 4 TTs), and RTG01 + RTG02 both got H2.
        self.assertEqual(
            ExecutionOrder.objects.get(site=site, tos_order_id=9003).status,
            ExecutionOrder.IN_PROGRESS,
        )
        rtg_cmds = set(
            EquipmentCommand.objects.filter(
                assignment__equipment__in=[ches["RTG01"], ches["RTG02"]],
            ).values_list("assignment__equipment__name", flat=True)
        )
        self.assertEqual(rtg_cmds, {"RTG01", "RTG02"})
