"""S1 consumer check: OES accepts scms.order.released.v1 with vessel_slot on the QC leg.

The field is additive and optional. OES stores each released leg whole in
ExecutionOperation.source_payload, so the slot reaches dispatch unchanged, and
an older event without the field ingests exactly as before.
"""

import copy
import uuid

from django.test import TestCase

from .models import EnterpriseProjection, ExecutionOperation, SiteProjection
from .services.ingestion import ingest_released_order
from .test_d138_burst_coalescing import _released_order_payload

VESSEL_SLOT = {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"}


class ReleasedOrderVesselSlotConsumerTests(TestCase):
    def setUp(self):
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="demo", name="Demo",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(),
            enterprise=self.enterprise,
            source_location_id=1,
            code="site",
            name="Site",
            projection_status=SiteProjection.READY,
            snapshot_payload={},
        )

    def payload(self, order_id, *, with_slot):
        payload = _released_order_payload(
            order_id, block="BLOCK01", slot_id=25, slot_code="BLOCK01.5.1.01",
            lanes={"BLOCK01": 121, "QC01": 123},
            enterprise=self.enterprise, site=self.site,
        )
        if with_slot:
            payload["data"]["legs"][0]["vessel_slot"] = copy.deepcopy(VESSEL_SLOT)
        return payload

    def ingest(self, payload):
        order_id = payload["data"]["order"]["id"]
        topic = f"scms/v2/{self.enterprise.code}/{self.site.code}/tos/orders/{order_id}/released"
        return ingest_released_order(topic, payload)

    def operations(self, order):
        return list(ExecutionOperation.objects.filter(order=order).order_by("sequence"))

    def test_qc_leg_vessel_slot_is_stored_whole(self):
        order = self.ingest(self.payload(1, with_slot=True))
        ops = self.operations(order)
        self.assertEqual(len(ops), 3)
        self.assertEqual(ops[0].source_payload.get("vessel_slot"), VESSEL_SLOT)
        for op in ops[1:]:
            self.assertNotIn("vessel_slot", op.source_payload)

    def test_event_without_vessel_slot_ingests_as_before(self):
        order = self.ingest(self.payload(2, with_slot=False))
        ops = self.operations(order)
        self.assertEqual(len(ops), 3)
        for op in ops:
            self.assertNotIn("vessel_slot", op.source_payload)
        self.assertEqual(ops[0].sequence, 1)
