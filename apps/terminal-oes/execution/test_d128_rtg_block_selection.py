"""D-128 part D: OES picks the RTG that serves the destination block.

D-128 (Yael, 14 Dec 2026): "D: the OES picks the RTG that serves the destination
block instead of any idle RTG; the simulator check stays as a backstop."
D-132 (21 Dec 2026): 100 containers across 2 yard blocks, 1 QC, 4 TTs, 2 RTGs
(one RTG per block), which depends on this.

The Site used here has two yard blocks, BLOCK01 (RTG01) and BLOCK02 (RTG02),
laid out like the import_v1 snapshot: RTGs name their block through
``current_asset_id`` -> a ``yard_block`` asset, and yard slots carry
``logical_address.block``. Discharge orders are QC -> TT -> RTG; the RTG is the
chained H2 receiver (Q18), chosen when H1 has transferred.
"""

import copy
import threading
import uuid

from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from .models import (
    DispatchAssignment,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    Handoff,
    SimulationSession,
)
from .services import auto_dispatch as auto_dispatch_service
from .services.dispatch import dispatch_next_operation
from .services.ingestion import ingest_released_order
from .test_handoffs import CONTAINER, QC_TYPE, RESULT_NS, RTG_TYPE, TT_TYPE, HandoffTestBase

BLOCK01_ASSET, BLOCK02_ASSET = 6, 7


def two_block_snapshot():
    """import_v1-shaped Site snapshot with BLOCK01 (RTG01) and BLOCK02 (RTG02)."""
    positions = []
    pid = 1000
    slots = {}
    for block in ("BLOCK01", "BLOCK02"):
        for n in range(3):
            pid += 1
            code = f"{block}.{5 + 2 * n}.1.01"
            slots[code] = pid
            positions.append({
                "id": pid, "code": code, "position_kind": "yard_slot",
                "asset_id": BLOCK01_ASSET if block == "BLOCK01" else BLOCK02_ASSET,
                "logical_address": {"bay": str(5 + 2 * n), "block": block,
                                     "row": "1", "tier": 1},
            })
    lanes = {}
    for block, asset in (("BLOCK01", BLOCK01_ASSET), ("BLOCK02", BLOCK02_ASSET)):
        pid += 1
        lanes[block] = pid
        positions.append({
            "id": pid, "code": f"{block}-TL.01", "position_kind": "transfer_position",
            "asset_id": asset, "logical_address": {"interface": f"{block}-TL", "lane": 1,
                                                    "position": 1},
        })
    positions.append({"id": 123, "code": "QC01-L1.01", "position_kind": "transfer_position",
                      "asset_id": 5, "logical_address": {"interface": "QC01-L1"}})
    return {
        "layout": {
            "assets": [
                {"id": 4, "code": "ROAD-01", "asset_kind": "road"},
                {"id": 5, "code": "QUAY-01", "asset_kind": "quay"},
                {"id": BLOCK01_ASSET, "code": "BLOCK01", "asset_kind": "yard_block"},
                {"id": BLOCK02_ASSET, "code": "BLOCK02", "asset_kind": "yard_block"},
            ],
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
                {"id": 21, "name": "RTG01", "equipment_type_id": RTG_TYPE,
                 "current_asset_id": BLOCK01_ASSET},
                {"id": 22, "name": "RTG02", "equipment_type_id": RTG_TYPE,
                 "current_asset_id": BLOCK02_ASSET},
            ],
        },
    }, slots, lanes


class TwoBlockSiteMixin:
    tt_ids = (11, 12)

    def setUp(self):
        super().setUp()
        snapshot, self.slots, self.lanes = two_block_snapshot()
        self.snapshot = snapshot
        self.save_snapshot(snapshot)
        self.rtg01 = self.rtg
        self.rtg02 = self.che(22, "RTG02", RTG_TYPE, "RTG")

    def save_snapshot(self, snapshot):
        self.site.snapshot_payload = copy.deepcopy(snapshot)
        self.site.save(update_fields=["snapshot_payload"])

    def release_to(self, order_id, block, *, slot_index=0, destination_code=None,
                   destination_position=True):
        """A released QC -> TT -> RTG discharge order whose RTG leg ends in ``block``."""
        slot_code = f"{block}.{5 + 2 * slot_index}.1.01"
        slot_id = self.slots.get(slot_code)
        lane_id = self.lanes.get(block, self.lanes["BLOCK01"])
        rtg_leg = {
            "id": order_id * 100 + 3, "sequence": 3, "equipment_type": RTG_TYPE,
            "start_position": lane_id,
            "end_position": slot_id if destination_position else None,
            "destination_inventory_position_id": 5000 + order_id,
            "destination_position_code": (
                slot_code if destination_code is None else destination_code
            ),
        }
        if destination_code == "":
            rtg_leg.pop("destination_position_code")
        legs = [
            {"id": order_id * 100 + 1, "sequence": 1, "equipment_type": QC_TYPE,
             "start_position": 124, "end_position": 123},
            {"id": order_id * 100 + 2, "sequence": 2, "equipment_type": TT_TYPE,
             "start_position": 123, "end_position": lane_id},
            rtg_leg,
        ]
        for leg in legs:
            leg.update({"leg_kind": "handle", "status": "planned", "movement_mode": "road"})
        return ingest_released_order(
            f"scms/v2/enterprise-a/site-a/tos/orders/{order_id}/released",
            {
                "schema": "scms.order.released.v1",
                "event_id": str(uuid.uuid5(RESULT_NS, f"release:{order_id}")),
                "occurred_at": timezone.now().isoformat(),
                "enterprise": {"id": str(self.enterprise.source_id), "code": "enterprise-a",
                               "name": "Enterprise A"},
                "site": {"id": str(self.site.source_id), "code": "site-a", "name": "Site A",
                         "source_location_id": 1},
                "terminal": {"id": 1, "code": "site-a"},
                "data": {
                    "order": {"id": order_id, "status": "released", "priority": 20,
                              "container_number": 101, "container_unit_number": CONTAINER,
                              "released_at": timezone.now().isoformat()},
                    "legs": legs,
                },
            },
        )

    # --- driving an order to the H2 (TT -> RTG) dispatch -------------------
    def bring_to_h2(self, order, at_ms=20_000):
        with transaction.atomic():  # result ingest locks rows (no-op inside TestCase)
            return self._bring_to_h2(order, at_ms)

    def _bring_to_h2(self, order, at_ms=20_000):
        dispatch_next_operation(order.pk)  # QC + TT
        tt_leg = order.operations.get(sequence=2)
        qc_leg = order.operations.get(sequence=1)
        qc_cmd = self.leg_command(qc_leg)
        tt_cmd = self.leg_command(tt_leg)
        self.result(qc_cmd, "acknowledged", 0)
        self.result(qc_cmd, "started", 0)
        self.result(tt_cmd, "acknowledged", 0)
        self.result(tt_cmd, "started", 0)
        self.result(qc_cmd, "handoff_completed", at_ms)
        self.result(qc_cmd, "completed", at_ms)
        self.result(tt_cmd, "container_picked_up", at_ms)
        self.result(tt_cmd, "handoff_completed", at_ms)

    def leg_command(self, leg):
        return EquipmentCommand.objects.filter(
            assignment__operation=leg,
        ).exclude(command_type="cancel").order_by("created_at").first()

    def rtg_of(self, order):
        leg = order.operations.get(sequence=3)
        assignment = DispatchAssignment.objects.filter(operation=leg).first()
        return assignment.equipment if assignment else None

    def finish_rtg(self, order, at_ms=130_000):
        with transaction.atomic():
            return self._finish_rtg(order, at_ms)

    def _finish_rtg(self, order, at_ms=130_000):
        """Complete the RTG leg and the TT leg of a dispatched H2."""
        rtg = self.rtg_of(order)
        rtg_cmd = self.leg_command(order.operations.get(sequence=3))
        tt_cmd = self.leg_command(order.operations.get(sequence=2))
        h2 = EquipmentCommand.objects.filter(
            assignment__operation=order.operations.get(sequence=2), command_type="assign_handoff",
        ).order_by("created_at").last()
        self.result(rtg_cmd, "acknowledged", at_ms - 100_000)
        self.result(rtg_cmd, "started", at_ms - 100_000)
        self.result(h2, "handoff_completed", at_ms - 30_000)
        self.result(rtg_cmd, "handoff_completed", at_ms - 30_000)
        self.result(tt_cmd, "completed", at_ms - 30_000)
        self.result(rtg_cmd, "container_dropped", at_ms)
        self.result(rtg_cmd, "completed", at_ms)
        return rtg

    def set_busy(self, che, busy=True):
        EquipmentState.objects.filter(pk=che.pk).update(
            working=busy, is_dispatched=busy, is_available=not busy,
        )

    def refusal(self, order, **kwargs):
        with self.assertRaises(ValidationError) as caught:
            dispatch_next_operation(order.pk, **kwargs)
        return caught.exception

    def assert_nothing_dispatched(self, order):
        self.assertIsNone(self.rtg_of(order))
        self.assertEqual(order.operations.get(sequence=3).status, ExecutionOperation.PLANNED)
        self.assertFalse(order.operations.get(sequence=2).outgoing_handoffs.exists())


class RtgBlockSelectionTests(TwoBlockSiteMixin, HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.order.delete()  # the base order (BLOCK01-C-1-1) is not used here

    def test_block02_order_picks_rtg02_even_when_rtg01_is_idle_and_first(self):
        order = self.release_to(51, "BLOCK02")
        self.bring_to_h2(order)
        # RTG01 idle for longer than RTG02: longest-idle alone would pick RTG01.
        EquipmentState.objects.filter(pk=self.rtg01.pk).update(idle_since_event_ms=0)
        EquipmentState.objects.filter(pk=self.rtg02.pk).update(idle_since_event_ms=5_000)
        dispatch_next_operation(order.pk)
        self.assertEqual(self.rtg_of(order), self.rtg02)

    def test_block01_order_picks_rtg01(self):
        order = self.release_to(52, "BLOCK01")
        self.bring_to_h2(order)
        EquipmentState.objects.filter(pk=self.rtg02.pk).update(idle_since_event_ms=0)
        EquipmentState.objects.filter(pk=self.rtg01.pk).update(idle_since_event_ms=5_000)
        dispatch_next_operation(order.pk)
        self.assertEqual(self.rtg_of(order), self.rtg01)

    def test_block02_order_waits_when_rtg02_busy_and_rtg01_idle(self):
        order = self.release_to(53, "BLOCK02")
        self.bring_to_h2(order)
        self.set_busy(self.rtg02)
        exc = self.refusal(order)
        self.assertEqual(exc.code, "no_equipment")
        self.assertIn("BLOCK02", "; ".join(exc.messages))
        self.assert_nothing_dispatched(order)
        self.rtg01.refresh_from_db()
        self.assertFalse(self.rtg01.is_dispatched)

    def test_block02_order_is_dispatched_to_rtg02_once_rtg02_is_free(self):
        first = self.release_to(54, "BLOCK02", slot_index=0)
        self.bring_to_h2(first)
        dispatch_next_operation(first.pk)
        self.assertEqual(self.rtg_of(first), self.rtg02)
        second = self.release_to(55, "BLOCK02", slot_index=1)
        self.bring_to_h2(second, at_ms=25_000)
        self.assertEqual(self.refusal(second).code, "no_equipment")
        self.finish_rtg(first)
        dispatch_next_operation(second.pk)
        self.assertEqual(self.rtg_of(second), self.rtg02)

    def test_no_rtg_serves_the_destination_block_is_refused_explicitly(self):
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["layout"]["assets"].append(
            {"id": 8, "code": "BLOCK03", "asset_kind": "yard_block"},
        )
        snapshot["layout"]["operational_positions"].append({
            "id": 1300, "code": "BLOCK03.5.1.01", "position_kind": "yard_slot",
            "asset_id": 8, "logical_address": {"block": "BLOCK03"},
        })
        self.save_snapshot(snapshot)
        self.slots["BLOCK03.5.1.01"] = 1300
        order = self.release_to(56, "BLOCK03")
        self.bring_to_h2(order)
        exc = self.refusal(order)
        self.assertEqual(exc.code, "no_rtg_serves_block")
        self.assertIn("BLOCK03", "; ".join(exc.messages))
        # #172 SME #20 / TL n-1: operator wording without the decision id.
        self.assertEqual(exc.messages, ["No RTG serves destination block BLOCK03."])
        self.assert_nothing_dispatched(order)

    def test_unreadable_destination_block_is_refused_on_a_block_configured_site(self):
        order = self.release_to(57, "BLOCK02", destination_code="BLOCK02-TL.01",
                                destination_position=False)
        self.bring_to_h2(order)
        exc = self.refusal(order)
        self.assertEqual(exc.code, "rtg_destination_block_unknown")
        self.assertEqual(exc.messages, [
            "The destination block of this RTG leg is unknown; "
            "no RTG can be chosen for it.",
        ])
        self.assert_nothing_dispatched(order)

    def test_older_slot_format_names_its_block(self):
        order = self.release_to(58, "BLOCK02", destination_code="BLOCK02-03-02-1",
                                destination_position=False)
        self.bring_to_h2(order)
        dispatch_next_operation(order.pk)
        self.assertEqual(self.rtg_of(order), self.rtg02)

    def test_destination_position_id_names_the_block_when_no_code_is_sent(self):
        order = self.release_to(59, "BLOCK02", destination_code="")
        self.bring_to_h2(order)
        EquipmentState.objects.filter(pk=self.rtg01.pk).update(idle_since_event_ms=0)
        EquipmentState.objects.filter(pk=self.rtg02.pk).update(idle_since_event_ms=5_000)
        dispatch_next_operation(order.pk)
        self.assertEqual(self.rtg_of(order), self.rtg02)

    def test_manual_dispatch_to_the_wrong_block_rtg_is_refused(self):
        order = self.release_to(60, "BLOCK02")
        self.bring_to_h2(order)
        exc = self.refusal(order, equipment_id=self.rtg01.pk)
        self.assertEqual(exc.code, "rtg_block_mismatch")
        self.assertIn("RTG01", "; ".join(exc.messages))
        self.assertIn("BLOCK02", "; ".join(exc.messages))
        self.assertEqual(exc.messages, [
            "RTG01 serves block BLOCK01; this RTG leg is for destination block BLOCK02.",
        ])
        self.assert_nothing_dispatched(order)

    def test_manual_dispatch_to_the_right_block_rtg_is_accepted(self):
        order = self.release_to(61, "BLOCK02")
        self.bring_to_h2(order)
        dispatch_next_operation(order.pk, equipment_id=self.rtg02.pk)
        self.assertEqual(self.rtg_of(order), self.rtg02)

    def test_manual_dispatch_while_the_block_rtg_is_busy_does_not_fall_back(self):
        order = self.release_to(62, "BLOCK02")
        self.bring_to_h2(order)
        self.set_busy(self.rtg02)
        self.refusal(order, equipment_id=self.rtg01.pk)
        self.assert_nothing_dispatched(order)

    def test_rtg_without_a_block_is_not_picked_on_a_block_configured_site(self):
        snapshot = copy.deepcopy(self.snapshot)
        for che in snapshot["equipment"]["ches"]:
            if che["id"] == 22:
                che["current_asset_id"] = 4  # RTG02 parked on the road: no block
        self.save_snapshot(snapshot)
        rtg03 = self.che(23, "RTG03", RTG_TYPE, "RTG")
        order = self.release_to(63, "BLOCK02")
        self.bring_to_h2(order)
        exc = self.refusal(order)
        self.assertEqual(exc.code, "no_rtg_serves_block")
        self.assert_nothing_dispatched(order)
        self.assertFalse(EquipmentState.objects.get(pk=rtg03.pk).is_dispatched)

    def test_two_orders_for_two_blocks_run_on_their_own_rtgs_at_the_same_time(self):
        # BLOCK02 first: without the block filter the first H2 takes RTG01.
        a = self.release_to(64, "BLOCK02")
        b = self.release_to(65, "BLOCK01")
        self.bring_to_h2(a)
        self.bring_to_h2(b, at_ms=25_000)
        dispatch_next_operation(a.pk)
        dispatch_next_operation(b.pk)
        self.assertEqual(self.rtg_of(a), self.rtg02)
        self.assertEqual(self.rtg_of(b), self.rtg01)
        self.assertEqual(
            Handoff.objects.filter(receiver_equipment=self.rtg02, status=Handoff.PENDING).count(), 1,
        )

    def test_auto_dispatch_skips_a_block02_order_while_rtg02_is_busy(self):
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])
        order = self.release_to(66, "BLOCK02")
        self.bring_to_h2(order)
        self.set_busy(self.rtg02)
        sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertEqual(sweep.skipped.get(order.pk), "no_equipment")
        self.assert_nothing_dispatched(order)
        self.set_busy(self.rtg02, busy=False)
        sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertIn(order.pk, sweep.dispatched_order_ids)
        self.assertEqual(self.rtg_of(order), self.rtg02)

    def test_session_bootstrap_blocks_win_over_a_later_site_snapshot(self):
        boot = copy.deepcopy(self.snapshot)
        self.session.bootstrap_payload = {"projection": boot}
        self.session.save(update_fields=["bootstrap_payload"])
        later = copy.deepcopy(self.snapshot)
        for che in later["equipment"]["ches"]:
            if che["id"] == 21:
                che["current_asset_id"] = BLOCK02_ASSET
            elif che["id"] == 22:
                che["current_asset_id"] = BLOCK01_ASSET
        self.save_snapshot(later)
        order = self.release_to(67, "BLOCK02")
        self.bring_to_h2(order)
        dispatch_next_operation(order.pk)
        self.assertEqual(self.rtg_of(order), self.rtg02)



class D128FollowUpTests(TwoBlockSiteMixin, HandoffTestBase):
    """#172 follow-ups: TL n-2 / SME two-order sweep (no head-of-line blocking)
    and QA n-1 (a malformed, non-string destination_position_code)."""

    def setUp(self):
        super().setUp()
        self.order.delete()  # the base order (BLOCK01-C-1-1) is not used here

    def test_two_order_sweep_skips_the_busy_block_and_dispatches_the_other(self):
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])
        # Order 1 (lower tos order id, swept first) is for BLOCK02, whose RTG is busy.
        first = self.release_to(71, "BLOCK02")
        second = self.release_to(72, "BLOCK01")
        self.bring_to_h2(first)
        self.bring_to_h2(second, at_ms=25_000)
        self.set_busy(self.rtg02)
        sweep = auto_dispatch_service.auto_dispatch_sweep(self.site.pk)
        self.assertEqual(sweep.skipped.get(first.pk), "no_equipment")
        self.assertNotIn(first.pk, sweep.dispatched_order_ids)
        self.assert_nothing_dispatched(first)
        self.assertIn(second.pk, sweep.dispatched_order_ids)
        self.assertEqual(self.rtg_of(second), self.rtg01)
        self.assertNotEqual(self.rtg_of(first), self.rtg01)

    def test_non_string_destination_position_code_is_refused(self):
        for index, bad in enumerate((123, [])):
            with self.subTest(code=bad):
                order = self.release_to(
                    80 + index, "BLOCK02", destination_code=bad, destination_position=False,
                )
                self.bring_to_h2(order, at_ms=20_000 + index * 5_000)
                exc = self.refusal(order)
                self.assertEqual(exc.code, "rtg_destination_block_unknown")
                self.assert_nothing_dispatched(order)
                for rtg in (self.rtg01, self.rtg02):
                    rtg.refresh_from_db()
                    self.assertFalse(rtg.is_dispatched)
                # Free the TT waiting at H2 for this refused order before the next case.
                EquipmentState.objects.filter(equipment_type_code="TT").update(
                    working=False, is_dispatched=False, is_available=True,
                )


class LegacySiteWithoutBlocksTests(HandoffTestBase):
    """A Site whose snapshot names no RTG block keeps choosing any idle RTG."""

    def test_legacy_site_still_dispatches_the_rtg_leg_to_the_only_rtg(self):
        self.che(22, "RTG02", RTG_TYPE, "RTG")
        self.run_h1()
        qc_cmd = self.command_for(self.qc)
        # run_h1 already dispatched; finish H1 then H2 as run_happy_path does.
        tt = self.chosen_tt()
        self.transfer_h1(qc_cmd, self.command_for(tt))
        dispatch_next_operation(self.order.pk)
        self.assertIsNotNone(self.order.operations.get(sequence=3).assignment.equipment)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentTwoBlockDispatchTests(TwoBlockSiteMixin, TransactionTestCase):
    # HandoffTestBase is a TestCase (one transaction per test), which threads
    # cannot see; borrow its helpers on a TransactionTestCase instead.
    che = HandoffTestBase.che
    release = HandoffTestBase.release
    result = HandoffTestBase.result
    command_for = HandoffTestBase.command_for

    def setUp(self):
        HandoffTestBase.setUp(self)
        snapshot, self.slots, self.lanes = two_block_snapshot()
        self.snapshot = snapshot
        self.save_snapshot(snapshot)
        self.rtg01 = self.rtg
        self.rtg02 = self.che(22, "RTG02", RTG_TYPE, "RTG")
        self.order.delete()

    def _dispatch_in_thread(self, order, barrier, outcomes):
        def run():
            try:
                barrier.wait(timeout=10)
                dispatch_next_operation(order.pk)
                outcomes[order.pk] = "dispatched"
            except ValidationError as exc:
                outcomes[order.pk] = exc.code
            except Exception as exc:  # surfaced by the assertion
                outcomes[order.pk] = f"{type(exc).__name__}: {exc}"
            finally:
                connections.close_all()
        return threading.Thread(target=run)

    def test_concurrent_h2_dispatch_of_two_blocks_uses_each_blocks_rtg(self):
        if connections["default"].vendor != "postgresql":
            self.skipTest("needs Postgres row locks")
        a = self.release_to(71, "BLOCK02")
        b = self.release_to(72, "BLOCK01")
        self.bring_to_h2(a)
        self.bring_to_h2(b, at_ms=25_000)
        barrier = threading.Barrier(2)
        outcomes = {}
        threads = [self._dispatch_in_thread(o, barrier, outcomes) for o in (a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(outcomes, {a.pk: "dispatched", b.pk: "dispatched"})
        self.assertEqual(self.rtg_of(a), self.rtg02)
        self.assertEqual(self.rtg_of(b), self.rtg01)

    def test_concurrent_h2_dispatch_of_two_block02_orders_never_uses_rtg01(self):
        if connections["default"].vendor != "postgresql":
            self.skipTest("needs Postgres row locks")
        a = self.release_to(73, "BLOCK02", slot_index=0)
        b = self.release_to(74, "BLOCK02", slot_index=1)
        self.bring_to_h2(a)
        self.bring_to_h2(b, at_ms=25_000)
        barrier = threading.Barrier(2)
        outcomes = {}
        threads = [self._dispatch_in_thread(o, barrier, outcomes) for o in (a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(sorted(outcomes.values()), ["dispatched", "no_equipment"])
        chosen = [self.rtg_of(a), self.rtg_of(b)]
        self.assertEqual([c for c in chosen if c is not None], [self.rtg02])
        self.rtg01.refresh_from_db()
        self.assertFalse(self.rtg01.is_dispatched)
        self.assertEqual(SimulationSession.objects.filter(pk=self.session.pk).count(), 1)
