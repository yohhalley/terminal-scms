"""BL-34a (D-079): OES works discharge orders in MiniTOS priority order.

MiniTOS gives discharge orders rising priorities in vessel-slot sequence
(deck before hold, top tier first, row nearest the quay first). OES must pick
the next order by that priority, not by TOS order id or release time.
"""

import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .models import EnterpriseProjection, ExecutionOrder, SiteProjection
from .scenarios import next_dispatchable_order
from .services.ingestion import ingest_released_order


class DischargePriorityOrderTests(TestCase):
    def setUp(self):
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="enterprise-a", name="Enterprise A",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise,
            source_location_id=1, code="site-a", name="Site A",
            lifecycle_status="published", projection_status=SiteProjection.READY,
            source_revision=1, snapshot_checksum="a" * 64,
        )
        now = timezone.now()
        # Order ids and release times run against the priorities: the box on
        # the bottom tier has the lowest id and was released first.
        for tos_order_id, priority, released_at in (
            (1, 12, now), (2, 11, now + timedelta(seconds=1)), (3, 10, now + timedelta(seconds=2)),
        ):
            ExecutionOrder.objects.create(
                site=self.site, tos_order_id=tos_order_id, priority=priority,
                status=ExecutionOrder.RELEASED, released_at=released_at,
            )

    def test_next_dispatchable_order_is_lowest_priority(self):
        self.assertEqual(next_dispatchable_order().tos_order_id, 3)

    def test_default_ordering_is_priority_first(self):
        self.assertEqual(list(ExecutionOrder.objects.values_list("tos_order_id", flat=True)), [3, 2, 1])

    def test_finished_orders_are_skipped(self):
        ExecutionOrder.objects.filter(tos_order_id=3).update(status=ExecutionOrder.COMPLETE)
        self.assertEqual(next_dispatchable_order().tos_order_id, 2)


class IngestedPriorityTests(TestCase):
    """BL-66b S3: ExecutionOrder.priority comes from the release payload,
    not the default 100 and not the TOS order id or release time."""

    def setUp(self):
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="enterprise-a", name="Enterprise A",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise,
            source_location_id=1, code="site-a", name="Site A",
            lifecycle_status="published", projection_status=SiteProjection.READY,
            source_revision=1, snapshot_checksum="a" * 64,
        )
        self.now = timezone.now()

    def release(self, tos_order_id, priority, released_at, event_id=None):
        return ingest_released_order(
            f"scms/v2/enterprise-a/site-a/tos/orders/{tos_order_id}/released",
            {
                "schema": "scms.order.released.v1",
                "event_id": str(event_id or uuid.uuid4()),
                "occurred_at": released_at.isoformat(),
                "enterprise": {
                    "id": str(self.enterprise.source_id),
                    "code": self.enterprise.code,
                    "name": self.enterprise.name,
                },
                "site": {
                    "id": str(self.site.source_id),
                    "code": self.site.code,
                    "name": self.site.name,
                    "source_location_id": self.site.source_location_id,
                },
                "terminal": {"id": 1, "code": "site-a"},
                "data": {
                    "order": {
                        "id": tos_order_id,
                        "status": "released",
                        "priority": priority,
                        "container_number": 100 + tos_order_id,
                        "from_position": 11,
                        "to_position": 12,
                        "released_at": released_at.isoformat(),
                    },
                    "legs": [{
                        "id": tos_order_id * 100 + 1,
                        "sequence": 1,
                        "leg_kind": "move",
                        "status": "planned",
                        "equipment_type": 4,
                        "movement_mode": "road",
                        "start_position": 11,
                        "end_position": 12,
                    }],
                },
            },
        )

    def test_priority_is_taken_from_the_release_payload(self):
        # Lower id and earlier release time on the higher (later) priority, so
        # a regression to the default 100, or a sort by id / time, would pick
        # the wrong order.
        first = self.release(1, priority=12, released_at=self.now)
        second = self.release(2, priority=10, released_at=self.now + timedelta(seconds=1))
        self.assertEqual(first.priority, 12)
        self.assertEqual(second.priority, 10)
        self.assertEqual(
            list(ExecutionOrder.objects.values_list("tos_order_id", "priority")),
            [(2, 10), (1, 12)],
        )
        self.assertEqual(next_dispatchable_order().tos_order_id, 2)

    def test_arrival_order_does_not_matter(self):
        """BL-66c item 3: the MiniTOS sequence (priorities 10, 11, 12) arrives
        bottom box first; OES still dispatches by priority, and a string
        priority is read as an int."""
        base = self.now
        self.release(30, priority=12, released_at=base)
        self.release(31, priority="11", released_at=base + timedelta(seconds=1))
        self.release(32, priority=10, released_at=base + timedelta(seconds=2))
        self.assertEqual(ExecutionOrder.objects.get(tos_order_id=31).priority, 11)
        self.assertEqual(next_dispatchable_order().tos_order_id, 32)
        self.assertEqual(
            list(ExecutionOrder.objects.order_by("priority").values_list("tos_order_id", flat=True)),
            [32, 31, 30],
        )

    def test_missing_priority_uses_the_default(self):
        payload_time = self.now
        ingest_released_order(
            "scms/v2/enterprise-a/site-a/tos/orders/7/released",
            {
                "schema": "scms.order.released.v1",
                "event_id": str(uuid.uuid4()),
                "occurred_at": payload_time.isoformat(),
                "enterprise": {
                    "id": str(self.enterprise.source_id),
                    "code": self.enterprise.code,
                    "name": self.enterprise.name,
                },
                "site": {
                    "id": str(self.site.source_id),
                    "code": self.site.code,
                    "name": self.site.name,
                    "source_location_id": self.site.source_location_id,
                },
                "terminal": {"id": 1, "code": "site-a"},
                "data": {
                    "order": {
                        "id": 7,
                        "status": "released",
                        "container_number": 107,
                        "released_at": payload_time.isoformat(),
                    },
                    "legs": [{
                        "id": 701,
                        "sequence": 1,
                        "leg_kind": "move",
                        "status": "planned",
                        "equipment_type": 4,
                        "movement_mode": "road",
                        "start_position": 11,
                        "end_position": 12,
                    }],
                },
            },
        )
        self.assertEqual(ExecutionOrder.objects.get(tos_order_id=7).priority, 100)
