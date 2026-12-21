"""D-132: OES 2-block / 1-QC / 4-TT / 2-RTG / 100-box compatibility & D-129 lane contract."""

from io import StringIO
import uuid

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from .models import (
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
)
from .services import auto_dispatch as auto_dispatch_service
from .services.dispatch import snapshot_lane_code
from .services.ingestion import ingest_released_order
from .services.simulations import che_block_codes
from .sparkplug import decode_payload
from .test_handoffs import QC_TYPE, RESULT_NS, RTG_TYPE, TT_TYPE, HandoffTestBase

BLOCK01_ASSET, BLOCK02_ASSET = 6, 7


def import_100_snapshot():
    """import_100_v1-shaped Site snapshot: BLOCK01 (RTG01), BLOCK02 (RTG02), 1 QC, 4 TTs."""
    positions = []
    pid = 1000
    slots = {"BLOCK01": [], "BLOCK02": []}
    for block, asset_id in (("BLOCK01", BLOCK01_ASSET), ("BLOCK02", BLOCK02_ASSET)):
        for n in range(50):
            pid += 1
            tier = 1 if n < 40 else 2
            idx_in_tier = n if n < 40 else n - 40
            bay = 1 + 2 * (idx_in_tier // 4)
            row = 1 + (idx_in_tier % 4)
            code = f"{block}.{bay}.{row}.{tier:02d}"
            slots[block].append((pid, code))
            positions.append({
                "id": pid, "code": code, "position_kind": "yard_slot",
                "asset_id": asset_id, "interface_position_id": None,
                "logical_address": {"bay": str(bay), "block": block, "row": str(row), "tier": tier},
            })

    transfer_interfaces = [
        {"id": 1, "code": "QC01-L1", "capacity": 2},
        {"id": 2, "code": "BLOCK01-TL", "capacity": 2},
        {"id": 3, "code": "BLOCK02-TL", "capacity": 2},
    ]
    interface_positions = [
        {"id": 31, "code": "QC01-L1.01", "transfer_interface_id": 1},
        {"id": 32, "code": "QC01-L1.02", "transfer_interface_id": 1},
        {"id": 33, "code": "BLOCK01-TL.01", "transfer_interface_id": 2},
        {"id": 34, "code": "BLOCK01-TL.02", "transfer_interface_id": 2},
        {"id": 35, "code": "BLOCK02-TL.01", "transfer_interface_id": 3},
        {"id": 36, "code": "BLOCK02-TL.02", "transfer_interface_id": 3},
    ]
    qc_lane_pos_id = 123
    b1_lane_pos_id = 124
    b2_lane_pos_id = 125
    positions.extend([
        {
            "id": qc_lane_pos_id, "code": "QC01-L1.01", "position_kind": "transfer_position",
            "asset_id": 5, "interface_position_id": 31,
            "logical_address": {"interface": "QC01-L1", "lane": 1, "position": 1},
        },
        {
            "id": b1_lane_pos_id, "code": "BLOCK01-TL.01", "position_kind": "transfer_position",
            "asset_id": BLOCK01_ASSET, "interface_position_id": 33,
            "logical_address": {"interface": "BLOCK01-TL", "lane": 1, "position": 1},
        },
        {
            "id": b2_lane_pos_id, "code": "BLOCK02-TL.01", "position_kind": "transfer_position",
            "asset_id": BLOCK02_ASSET, "interface_position_id": 35,
            "logical_address": {"interface": "BLOCK02-TL", "lane": 1, "position": 1},
        },
    ])
    snapshot = {
        "layout": {
            "assets": [
                {"id": 4, "code": "ROAD-01", "asset_kind": "road"},
                {"id": 5, "code": "QUAY-01", "asset_kind": "quay"},
                {"id": BLOCK01_ASSET, "code": "BLOCK01", "asset_kind": "yard_block"},
                {"id": BLOCK02_ASSET, "code": "BLOCK02", "asset_kind": "yard_block"},
            ],
            "transfer_interfaces": transfer_interfaces,
            "interface_positions": interface_positions,
            "operational_positions": positions,
        },
        "equipment": {
            "types": [
                {"id": QC_TYPE, "equipment_type": "STS"},
                {"id": TT_TYPE, "equipment_type": "TT"},
                {"id": RTG_TYPE, "equipment_type": "RTG"},
            ],
            "ches": [
                {"id": 1, "name": "QC01", "equipment_type_id": QC_TYPE, "current_asset_id": 5},
                {"id": 11, "name": "TT01", "equipment_type_id": TT_TYPE, "current_asset_id": 4},
                {"id": 12, "name": "TT02", "equipment_type_id": TT_TYPE, "current_asset_id": 4},
                {"id": 13, "name": "TT03", "equipment_type_id": TT_TYPE, "current_asset_id": 4},
                {"id": 14, "name": "TT04", "equipment_type_id": TT_TYPE, "current_asset_id": 4},
                {"id": 21, "name": "RTG01", "equipment_type_id": RTG_TYPE, "current_asset_id": BLOCK01_ASSET},
                {"id": 22, "name": "RTG02", "equipment_type_id": RTG_TYPE, "current_asset_id": BLOCK02_ASSET},
            ],
        },
    }
    return snapshot, slots, {"QC01": qc_lane_pos_id, "BLOCK01": b1_lane_pos_id, "BLOCK02": b2_lane_pos_id}


class D132ScenarioResetTests(TestCase):
    def test_oes_scenario_reset_accepts_import_100_v1(self):
        out = StringIO()
        call_command("scenario_reset", "import_100_v1", "--noinput", stdout=out)
        self.assertIn("import_100_v1", out.getvalue())


class D132TwoBlockAutoDispatchTests(HandoffTestBase):
    tt_ids = (11, 12, 13, 14)

    def setUp(self):
        super().setUp()
        self.snapshot, self.slots, self.lanes = import_100_snapshot()
        self.site.snapshot_payload = self.snapshot
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["snapshot_payload", "auto_dispatch_enabled"])
        ExecutionOrder.objects.all().delete()
        self.rtg01 = self.rtg
        self.rtg02 = self.che(22, "RTG02", RTG_TYPE, "RTG")

    def _ingest_100_orders(self):
        orders = []
        idx_by_block = {"BLOCK01": 0, "BLOCK02": 0}
        for i in range(100):
            block = "BLOCK01" if i % 2 == 0 else "BLOCK02"
            slot_id, slot_code = self.slots[block][idx_by_block[block]]
            idx_by_block[block] += 1
            tl_id = self.lanes[block]
            order_id = 5000 + i
            legs = [
                {
                    "id": order_id * 100 + 1, "sequence": 1, "leg_kind": "handle",
                    "status": "planned", "movement_mode": "road",
                    "equipment_type": QC_TYPE, "start_position": 9000 + i, "end_position": self.lanes["QC01"],
                },
                {
                    "id": order_id * 100 + 2, "sequence": 2, "leg_kind": "move",
                    "status": "planned", "movement_mode": "road",
                    "equipment_type": TT_TYPE, "start_position": self.lanes["QC01"], "end_position": tl_id,
                },
                {
                    "id": order_id * 100 + 3, "sequence": 3, "leg_kind": "handle",
                    "status": "planned", "movement_mode": "road",
                    "equipment_type": RTG_TYPE, "start_position": tl_id, "end_position": slot_id,
                    "destination_inventory_position_id": 6000 + order_id,
                    "destination_position_code": slot_code,
                },
            ]
            order = ingest_released_order(
                f"scms/v2/enterprise-a/site-a/tos/orders/{order_id}/released",
                {
                    "schema": "scms.order.released.v1",
                    "event_id": str(uuid.uuid5(RESULT_NS, f"d132-release:{order_id}")),
                    "occurred_at": timezone.now().isoformat(),
                    "enterprise": {
                        "id": str(self.enterprise.source_id), "code": "enterprise-a", "name": "Enterprise A",
                    },
                    "site": {
                        "id": str(self.site.source_id), "code": "site-a", "name": "Site A",
                        "source_location_id": 1,
                    },
                    "terminal": {"id": 1, "code": "site-a"},
                    "data": {
                        "order": {
                            "id": order_id, "status": "released", "priority": 10 + i,
                            "container_number": 8000 + i,
                            "container_unit_number": f"QZXU{100000 + i}1",
                            "released_at": timezone.now().isoformat(),
                        },
                        "legs": legs,
                    },
                },
            )
            orders.append(order)
        return orders

    def _dcmd_metrics(self, command):
        decoded = decode_payload(command.payload_bytes)
        return {m["name"]: m["value"] for m in decoded["metrics"]}

    def test_bootstrap_assigns_rtg01_to_block01_and_rtg02_to_block02(self):
        blocks = che_block_codes(self.snapshot)
        self.assertEqual(blocks.get(21), "BLOCK01")
        self.assertEqual(blocks.get(22), "BLOCK02")
        self.assertEqual(snapshot_lane_code(self.site, self.lanes["BLOCK01"]), "BLOCK01-TL")
        self.assertEqual(snapshot_lane_code(self.site, self.lanes["BLOCK02"]), "BLOCK02-TL")

    def test_100_queued_orders_auto_dispatch_routes_rtgs_to_own_blocks_with_d129_lane_codes(self):
        orders = self._ingest_100_orders()
        self.assertEqual(len(orders), 100)

        # Sweep across 100 queued orders dispatches H1 for order 0 (BLOCK01) cleanly.
        outcome = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertGreaterEqual(outcome.dispatched_count, 1)
        order_b1, order_b2 = orders[0], orders[1]

        # Complete H1 (QC -> TT) for order 0 (BLOCK01) so H2 queues for RTG01.
        h1_b1 = Handoff.objects.get(order=order_b1, giver_operation__sequence=1)
        h1_b1.status = Handoff.TRANSFERRED
        h1_b1.save(update_fields=["status"])
        ExecutionOperation.objects.filter(order=order_b1, sequence=1).update(status=ExecutionOperation.COMPLETE)
        EquipmentState.objects.filter(pk=self.qc.pk).update(
            is_dispatched=False, working=False, is_available=True,
        )

        # Sweep: dispatches H2 for order 0 (RTG01 on BLOCK01) AND H1 for order 1 (QC01 + TT02 on BLOCK02).
        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        rtg_op_b1 = ExecutionOperation.objects.get(order=order_b1, sequence=3)
        self.assertEqual(rtg_op_b1.status, ExecutionOperation.DISPATCHED)
        cmd_rtg1 = EquipmentCommand.objects.filter(assignment__operation=rtg_op_b1).latest("pk")
        self.assertEqual(cmd_rtg1.equipment.name, "RTG01")
        metrics_rtg1 = self._dcmd_metrics(cmd_rtg1)
        self.assertEqual(metrics_rtg1.get("Command/TransferPositionCode"), "BLOCK01-TL")

        # Complete H1 for order 1 (BLOCK02) -> H2 must pick RTG02 with BLOCK02-TL.
        h1_b2 = Handoff.objects.get(order=order_b2, giver_operation__sequence=1)
        h1_b2.status = Handoff.TRANSFERRED
        h1_b2.save(update_fields=["status"])
        ExecutionOperation.objects.filter(order=order_b2, sequence=1).update(status=ExecutionOperation.COMPLETE)
        EquipmentState.objects.filter(pk=self.qc.pk).update(
            is_dispatched=False, working=False, is_available=True,
        )

        auto_dispatch_service.auto_dispatch_sweep(self.site.pk)

        rtg_op_b2 = ExecutionOperation.objects.get(order=order_b2, sequence=3)
        self.assertEqual(rtg_op_b2.status, ExecutionOperation.DISPATCHED)
        cmd_rtg2 = EquipmentCommand.objects.filter(assignment__operation=rtg_op_b2).latest("pk")
        self.assertEqual(cmd_rtg2.equipment.name, "RTG02")
        metrics_rtg2 = self._dcmd_metrics(cmd_rtg2)
        self.assertEqual(metrics_rtg2.get("Command/TransferPositionCode"), "BLOCK02-TL")
