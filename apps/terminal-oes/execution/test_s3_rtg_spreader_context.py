"""S3 RTG spreader context, finding 9 bay labels and OES S4 Command/BlockMaxTier.

Contract: vault Design/BE-rtg-spreader-context-contract-2026-12-27.md.
"""

import copy
import uuid

from django.db.models import Q

from .models import DispatchAssignment, EquipmentState, Handoff, OutboxEvent
from .services import dispatch
from .services import spreader_profile as sp
from .sparkplug import decode_payload
from .test_spreader_profile import SpreaderTestBase


class RtgContextBase(SpreaderTestBase):
    def setUp(self):
        super().setUp()
        self.leg = self.order.operations.get(sequence=3)
        self.tt_leg = self.order.operations.get(sequence=2)
        self.tt = self.tts[0]

    @property
    def layout(self):
        return self.snapshot["layout"]

    @property
    def grid(self):
        return self.layout["storage_grids"][0]

    def save(self):
        self.site.snapshot_payload = self.snapshot
        self.site.save(update_fields=["snapshot_payload"])

    def slot(self, code):
        for p in self.layout["operational_positions"]:
            if p.get("code") == code:
                return p
        raise AssertionError(code)

    def anchor(self, label):
        pts = [
            p for p in self.layout["operational_positions"]
            if p.get("position_kind") == "yard_slot"
            and str(p.get("code", "")).split(".")[0] == "BLOCK01"
            and str(p.get("code", "")).split(".")[1:2] == [label]
        ]
        if not pts:
            pts = [e for e in self.layout["even_bays"] if e["bay_name"] == label]
        return (
            sum(p["latitude"] for p in pts) / len(pts),
            sum(p["longitude"] for p in pts) / len(pts),
        )

    def stand(self, label=None, *, latlon=None):
        if latlon is None:
            latlon = self.anchor(label) if label is not None else (None, None)
        EquipmentState.objects.filter(pk=self.rtg.pk).update(
            latitude=latlon[0], longitude=latlon[1],
        )

    def assign_leg(self, code="BLOCK01.5.1.01", *, pick=False):
        position = self.slot(code)
        if pick:
            self.leg.source_position_id = position["id"]
            self.leg.destination_position_id = 121
        else:
            self.leg.source_position_id = 121
            self.leg.destination_position_id = position["id"]
        payload = dict(self.leg.source_payload or {})
        if pick:
            payload.pop("destination_position_code", None)
        else:
            payload["destination_position_code"] = code
        self.leg.source_payload = payload
        self.leg.save()
        assignment = DispatchAssignment.objects.filter(operation=self.leg).first()
        if assignment is None:
            assignment = DispatchAssignment.objects.create(
                equipment=self.rtg, operation=self.leg,
                status=DispatchAssignment.EXECUTING,
            )
        return assignment

    def handoff(self, *, status=Handoff.PENDING, state="at_destination_waiting", receiver=False):
        EquipmentState.objects.filter(pk=self.tt.pk).update(work_state=state)
        if receiver:
            giver, receiver_eq = self.rtg, self.tt
            giver_op, receiver_op = self.leg, self.tt_leg
        else:
            giver, receiver_eq = self.tt, self.rtg
            giver_op, receiver_op = self.tt_leg, self.leg
        Handoff.objects.filter(order=self.order).filter(
            Q(giver_operation=self.leg) | Q(receiver_operation=self.leg)
        ).delete()
        return Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=giver_op, receiver_operation=receiver_op,
            giver_equipment=giver, receiver_equipment=receiver_eq, status=status,
        )

    def body(self, che=None, query=""):
        response, body = self.get_json(che or self.rtg, query)
        self.assertEqual(response.status_code, 200)
        return body

    def context(self):
        body = self.body()
        self.assertIn("context", body)
        return body["context"]

    def resize(self, bays=10, rows=6, tiers=5, *, reverse=False, letters=False):
        """Build a single-block layout from the fixture's pattern."""
        layout = self.layout
        template_slot = copy.deepcopy(self.slot("BLOCK01.1.1.01"))
        template_pile = copy.deepcopy(layout["piles"][0])
        template_even = copy.deepcopy(layout["even_bays"][0])
        grid = self.grid
        grid.update(
            max_bays=bays, max_rows=rows, max_tier=tiers,
            row_order="reverse" if reverse else "forward",
            row_naming="A,B,C..." if letters else "1,2,3...",
        )
        others = [p for p in layout["operational_positions"] if p["position_kind"] != "yard_slot"]
        slots, piles, evens = [], [], []
        next_id = 1000
        for b in range(1, bays + 1):
            for r in range(1, rows + 1):
                logical = rows - r + 1 if reverse else r
                row_label = chr(64 + logical) if letters else str(logical)
                bay_label = str(2 * b - 1)
                lat = 17.969656102210525 + (logical - 1) * 0.000025
                lon = -102.166755421 + (b - 1) * 0.000061
                next_id += 1
                pile = copy.deepcopy(template_pile)
                pile.update(id=next_id, bay=b, bay_name=bay_label, row=r, row_name=row_label,
                            latitude=lat, longitude=lon, tiers=tiers)
                piles.append(pile)
                for t in range(1, tiers + 1):
                    next_id += 1
                    p = copy.deepcopy(template_slot)
                    code = f"BLOCK01.{bay_label}.{row_label}.{t:02d}"
                    p.update(id=next_id, code=code, name=code, latitude=lat, longitude=lon,
                             logical_address={"block": "BLOCK01", "bay": bay_label,
                                              "row": row_label, "tier": t})
                    slots.append(p)
                if b < bays:
                    e = copy.deepcopy(template_even)
                    even = str(2 * b)
                    e.update(bay_name=even, label=even, row=r, row_name=row_label,
                             latitude=lat, longitude=lon + 0.0000305,
                             spans=[bay_label, str(2 * b + 1)])
                    evens.append(e)
        # Store in reverse order so the payload order cannot come from storage order.
        layout["operational_positions"] = list(reversed(slots)) + others
        layout["piles"] = list(reversed(piles))
        layout["even_bays"] = list(reversed(evens))
        self.save()


class BayLabelTests(RtgContextBase):
    def test_finding9_active_leg_shows_slot_bay_label(self):
        # Live walkthrough: RTG01 stood over bay label 3 while working BLOCK01.5.1.01.
        EquipmentState.objects.filter(pk=self.rtg.pk).update(
            latitude=17.96973498327562, longitude=-102.16668958887512,
        )
        self.assign_leg("BLOCK01.5.1.01")
        body = self.body()
        self.assertEqual(body["chips"]["block"], "BLOCK01")
        self.assertEqual(body["chips"]["bay"], "5")
        self.assertEqual(body["context"]["bay_label"], "5")
        self.assertEqual(body["context"]["bay_label_source"], "active_leg")

    def test_gantrying_shows_the_legs_bay(self):
        self.stand(latlon=(17.96969, -102.1667249))
        self.assign_leg("BLOCK01.9.2.02")
        EquipmentState.objects.filter(pk=self.rtg.pk).update(speed_mps=1.2)
        body = self.body()
        self.assertTrue(body["chips"]["gantrying"])
        self.assertEqual(body["chips"]["bay"], "9")
        self.assertEqual(body["context"]["bay_label"], "9")

    def test_finished_leg_returns_to_standing_bay(self):
        self.stand("3")
        assignment = self.assign_leg("BLOCK01.5.1.01")
        self.assertEqual(self.body()["chips"]["bay"], "5")
        assignment.status = DispatchAssignment.COMPLETE
        assignment.save(update_fields=["status"])
        body = self.body()
        self.assertEqual(body["chips"]["bay"], "3")
        self.assertEqual(body["context"]["bay_label"], "3")
        self.assertEqual(body["context"]["bay_label_source"], "standing_position")

    def test_odd_and_even_anchors_use_slot_code_labels(self):
        # A snapshot that stores the physical index in logical_address.bay must
        # not mix that index with the even labels.
        piles = {p["id"]: p for p in self.layout["piles"]}
        positions = {p["id"]: p for p in self.layout["positions"]}
        for p in self.layout["operational_positions"]:
            if p["position_kind"] == "yard_slot":
                pile = piles[positions[p["stack_position_id"]]["pile_id"]]
                p["logical_address"]["bay"] = pile["bay"]
        self.save()
        anchors = [label for label, _, _ in sp._bay_anchors(self.snapshot, "BLOCK01")]
        self.assertEqual(sorted(anchors, key=int), [str(n) for n in range(1, 20)])
        for label in ("1", "2", "3", "4", "5", "6", "18", "19"):
            with self.subTest(label=label):
                self.stand(label)
                self.assertEqual(self.body()["chips"]["bay"], label)

    def test_padded_labels_are_kept_for_idle_and_active(self):
        for p in self.layout["operational_positions"]:
            if p["position_kind"] == "yard_slot":
                parts = p["code"].split(".")
                parts[1] = f"{int(parts[1]):02d}"
                p["code"] = ".".join(parts)
                p["logical_address"]["bay"] = parts[1]
        for pile in self.layout["piles"]:
            pile["bay_name"] = f"{int(pile['bay_name']):02d}"
        self.save()
        self.stand("05")
        self.assertEqual(self.body()["chips"]["bay"], "05")
        self.assign_leg("BLOCK01.07.1.01")
        body = self.body()
        self.assertEqual(body["chips"]["bay"], "07")
        self.assertEqual(body["context"]["bay_label"], "07")

    def test_letter_bay_labels_are_kept(self):
        mapping = {str(2 * n - 1): chr(64 + n) for n in range(1, 11)}
        for p in self.layout["operational_positions"]:
            if p["position_kind"] == "yard_slot":
                parts = p["code"].split(".")
                parts[1] = mapping[parts[1]]
                p["code"] = ".".join(parts)
                p["logical_address"]["bay"] = parts[1]
        for pile in self.layout["piles"]:
            pile["bay_name"] = mapping[pile["bay_name"]]
        self.layout["even_bays"] = []
        self.grid["bay_naming"] = "A,B,C..."
        self.save()
        self.stand("C")
        self.assertEqual(self.body()["chips"]["bay"], "C")
        self.assign_leg("BLOCK01.E.1.01")
        self.assertEqual(self.body()["chips"]["bay"], "E")

    def test_even_bay_is_one_bay_under_its_even_label(self):
        lat5, lon5 = self.anchor("5")
        lat7, lon7 = self.anchor("7")
        self.stand(latlon=(lat5 + 0.6 * (lat7 - lat5), lon5 + 0.6 * (lon7 - lon5)))
        ctx = self.context()
        self.assertEqual(ctx["bay_label"], "6")
        self.assertEqual(ctx["bay_span_labels"], ["5", "7"])
        self.stand("5")
        self.assertEqual(self.context()["bay_span_labels"], ["5"])

    def test_no_bay_at_all(self):
        self.stand(None)
        body = self.body()
        self.assertIsNone(body["chips"]["bay"])
        ctx = body["context"]
        self.assertIsNone(ctx["bay_label"])
        self.assertIsNone(ctx["bay_label_source"])
        self.assertEqual(ctx["bay_span_labels"], [])
        self.assertEqual(ctx["missing"], ["no_bay", "no_active_leg"])

    def test_qc_has_null_context_and_no_bay(self):
        body = self.body(self.qc)
        self.assertIn("context", body)
        self.assertIsNone(body["context"])
        self.assertIsNone(body["chips"]["bay"])
        self.assertIsNone(body["chips"]["block"])
        self.assertEqual(body["reference"], sp.reference_for("QC"))


class RtgContextTests(RtgContextBase):
    def test_full_context_for_set_down_with_truck(self):
        self.stand("3")
        self.assign_leg("BLOCK01.5.2.02")
        self.handoff()
        body = self.body()
        self.assertEqual(body["contract_version"], "tcl-002.7")
        self.assertEqual(body["context"], {
            "kind": "rtg",
            "block": "BLOCK01",
            "bay_label": "5",
            "bay_label_source": "active_leg",
            "bay_span_labels": ["5"],
            "max_rows": 4,
            "max_tier": 3,
            "rows": [
                {"label": "1", "offset_m": 4.0},
                {"label": "2", "offset_m": 6.8},
                {"label": "3", "offset_m": 9.6},
                {"label": "4", "offset_m": 12.4},
            ],
            "tiers": [
                {"tier": 1, "top_m": 2.59},
                {"tier": 2, "top_m": 5.18},
                {"tier": 3, "top_m": 7.77},
            ],
            "h_clear_m": 8.77,
            "h_top_m": 10.27,
            "truck_lane": {"offset_m": 0.0, "side": "left", "label": "truck lane"},
            "target_slot": {
                "code": "BLOCK01.5.2.02",
                "bay_label": "5",
                "row_label": "2",
                "tier": 2,
                "row_offset_m": 6.8,
                "top_m": 5.18,
                "role": "set_down",
            },
            "truck": {"present": True, "che": self.tt.name, "laden": True, "wait_state": "waiting_for_crane"},
            "missing": [],
        })
        self.assertEqual(body["reference"], {
            "yard_ground_m": 0.0, "tt_chassis_deck_m": 1.51, "tt_laden_top_m": 4.10, "container_height_m": 2.59,
            "tier_tops_m": [2.59, 5.18, 7.77], "max_tier_height_m": 7.77,
            "row_offsets_m": [4.0, 6.8, 9.6, 12.4],
            "h_clear_m": 8.77, "h_top_m": 10.27,
            "trolley_home_m": 0.0, "trolley_home_label": "truck lane",
            "trolley_max_m": 12.4, "trolley_far_label": "rows 1..4",
        })

    def test_pick_from_yard_slot(self):
        self.assign_leg("BLOCK01.7.4.03", pick=True)
        ctx = self.context()
        self.assertEqual(ctx["target_slot"]["role"], "pick")
        self.assertEqual(ctx["target_slot"]["code"], "BLOCK01.7.4.03")
        self.assertEqual(ctx["bay_label"], "7")

    def test_idle_context(self):
        self.stand("3")
        ctx = self.context()
        self.assertEqual(ctx["bay_label"], "3")
        self.assertIsNone(ctx["target_slot"])
        self.assertEqual(ctx["truck"], {"present": False, "che": None, "laden": None, "wait_state": None})
        self.assertEqual(ctx["missing"], ["no_active_leg"])

    def test_six_rows_five_tiers(self):
        self.resize(rows=6, tiers=5)
        self.assign_leg("BLOCK01.5.6.05")
        body = self.body()
        ctx = body["context"]
        self.assertEqual((ctx["max_rows"], ctx["max_tier"]), (6, 5))
        self.assertEqual([r["label"] for r in ctx["rows"]], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual([r["offset_m"] for r in ctx["rows"]], [4.0, 6.8, 9.6, 12.4, 15.2, 18.0])
        self.assertEqual([t["tier"] for t in ctx["tiers"]], [1, 2, 3, 4, 5])
        self.assertEqual(ctx["tiers"][-1]["top_m"], 12.95)
        self.assertEqual((ctx["h_clear_m"], ctx["h_top_m"]), (13.95, 15.45))
        self.assertEqual(ctx["target_slot"]["row_offset_m"], 18.0)
        self.assertEqual(ctx["target_slot"]["top_m"], 12.95)
        ref = body["reference"]
        self.assertEqual(ref["tier_tops_m"], [2.59, 5.18, 7.77, 10.36, 12.95])
        self.assertEqual(ref["max_tier_height_m"], 12.95)
        self.assertEqual(ref["row_offsets_m"], [4.0, 6.8, 9.6, 12.4, 15.2, 18.0])
        self.assertEqual((ref["h_clear_m"], ref["h_top_m"]), (13.95, 15.45))
        self.assertEqual(ref["trolley_max_m"], 18.0)
        self.assertEqual(ref["trolley_far_label"], "rows 1..6")

    def test_reversed_rows_are_in_ascending_numeric_label_order(self):
        self.resize(bays=2, rows=11, tiers=3, reverse=True)
        self.assign_leg("BLOCK01.1.1.01")
        ctx = self.context()
        self.assertEqual([r["label"] for r in ctx["rows"]], [str(n) for n in range(1, 12)])
        self.assertEqual(ctx["rows"][0]["offset_m"], 4.0)
        self.assertEqual(ctx["target_slot"]["row_offset_m"], 4.0)

    def test_rows_without_piles_come_from_slot_codes(self):
        self.layout.pop("piles")
        self.save()
        self.assertEqual([r["label"] for r in self.context()["rows"]], ["1", "2", "3", "4"])

    def test_letter_rows_give_null_context(self):
        self.resize(rows=4, tiers=5, letters=True)
        self.assign_leg("BLOCK01.5.A.01")
        body = self.body()
        self.assertIn("context", body)
        self.assertIsNone(body["context"])
        self.assertEqual(body["reference"], sp.reference_for("RTG"))

    def test_missing_grid_gives_null_context_and_default_reference(self):
        self.grid["max_tier"] = 5
        self.save()
        self.assertEqual(self.body()["reference"]["h_clear_m"], 13.95)
        self.layout["storage_grids"] = []
        self.save()
        body = self.body()
        self.assertIn("context", body)
        self.assertIsNone(body["context"])
        self.assertEqual(body["reference"], sp.reference_for("RTG"))
        self.assertEqual(body["reference"]["h_clear_m"], 8.77)

    def test_unknown_block_gives_null_context(self):
        self.site.snapshot_payload = {}
        self.site.save(update_fields=["snapshot_payload"])
        body = self.body()
        self.assertIn("context", body)
        self.assertIsNone(body["context"])

    def test_malformed_or_outside_target_is_unreadable(self):
        self.stand("3")
        self.assign_leg("BLOCK01.5.1.01")
        p = self.slot("BLOCK01.5.1.01")
        cases = [
            ("BLOCK01.5.1", "5"),
            ("BLOCK01.5.1.01.02", "5"),
            ("BLOCK01.5.A.01", "5"),
            ("BLOCK01.5.1.B", "5"),
            ("BLOCK01.5.0.01", "5"),
            ("BLOCK01.5.1.00", "5"),
            ("BLOCK01.5.5.01", "5"),
            ("BLOCK01.5.1.04", "5"),
            ("BLOCK01.5.-1.01", "5"),
            ("BLOCK01-TL.5.1.01", "3"),
            ("BLOCK01-DUMMY-03.5.1.01", "3"),
            ("BLOCK01.99.1.01", "3"),
            ("", "3"),
            (None, "3"),
        ]
        for code, expected_bay in cases:
            with self.subTest(code=code):
                p["code"] = code
                self.save()
                body = self.body()
                ctx = body["context"]
                self.assertIsNone(ctx["target_slot"])
                self.assertIn("target_slot_unreadable", ctx["missing"])
                self.assertEqual(body["chips"]["bay"], expected_bay)
                self.assertEqual(ctx["bay_label"], expected_bay)
        p["code"] = "BLOCK01.5.4.03"
        self.save()
        self.assertEqual(self.context()["target_slot"]["code"], "BLOCK01.5.4.03")

    def test_bay_outside_the_grid_is_unreadable_with_or_without_piles(self):
        self.stand("3")
        self.assign_leg("BLOCK01.5.1.01")
        p = self.slot("BLOCK01.5.1.01")
        # The block has bays 1..19. Bay 21 is the first one past its end.
        for with_piles in (True, False):
            if not with_piles:
                self.layout.pop("piles")
            for bay in ("21", "99", "0", "Z"):
                with self.subTest(with_piles=with_piles, bay=bay):
                    p["code"] = f"BLOCK01.{bay}.1.01"
                    self.save()
                    body = self.body()
                    self.assertIsNone(body["context"]["target_slot"])
                    self.assertEqual(body["context"]["missing"], ["target_slot_unreadable"])
                    self.assertEqual(body["chips"]["bay"], "3")
                    self.assertEqual(body["context"]["bay_label_source"], "standing_position")
            for bay in ("19", "18"):
                with self.subTest(with_piles=with_piles, valid_bay=bay):
                    p["code"] = f"BLOCK01.{bay}.1.01"
                    self.save()
                    ctx = self.context()
                    self.assertEqual(ctx["target_slot"]["bay_label"], bay)
                    self.assertEqual(ctx["bay_label"], bay)

    def test_lane_or_dummy_code_stored_as_yard_slot_does_not_set_the_bay(self):
        self.stand("3")
        for pile in self.layout["piles"]:
            if pile["bay_name"] == "1":
                pile["bay_name"] = "01"
        self.assign_leg("BLOCK01.5.1.01")
        p = self.slot("BLOCK01.5.1.01")
        for code in (
            "BLOCK01-TL.5.1.01", "BLOCK01-DUMMY-03.5.1.01",
            "BLOCK01-TL.01", "BLOCK01-DUMMY-03",
        ):
            for pick in (False, True):
                with self.subTest(code=code, pick=pick):
                    p["code"] = code
                    self.save()
                    if pick:
                        self.leg.source_position_id = p["id"]
                        self.leg.destination_position_id = 121
                        self.leg.source_payload = {}
                    else:
                        self.leg.source_position_id = 121
                        self.leg.destination_position_id = p["id"]
                        self.leg.source_payload = {"destination_position_code": code}
                    self.leg.save()
                    body = self.body()
                    self.assertEqual(body["chips"]["block"], "BLOCK01")
                    self.assertEqual(body["chips"]["bay"], "3")
                    self.assertEqual(body["context"]["bay_label"], "3")
                    self.assertEqual(body["context"]["bay_label_source"], "standing_position")
                    self.assertIsNone(body["context"]["target_slot"])
                    self.assertEqual(body["context"]["missing"], ["target_slot_unreadable"])

        # No standing position either: there is no bay to show.
        self.stand(None)
        body = self.body()
        self.assertIsNone(body["chips"]["bay"])
        self.assertIsNone(body["context"]["bay_label"])

        # Another yard slot on the same leg is still used.
        real = self.slot("BLOCK01.7.1.01")
        self.leg.source_position_id = p["id"]
        self.leg.destination_position_id = real["id"]
        self.leg.source_payload = {}
        self.leg.save()
        body = self.body()
        self.assertEqual(body["chips"]["bay"], "7")
        self.assertEqual(body["context"]["target_slot"]["code"], "BLOCK01.7.1.01")

    def test_target_code_naming_another_block_is_unreadable(self):
        self.stand("3")
        self.assign_leg("BLOCK01.5.1.01")
        p = self.slot("BLOCK01.5.1.01")
        p["code"] = "BLOCK02.5.1.01"
        self.save()
        ctx = self.context()
        self.assertEqual(ctx["block"], "BLOCK01")
        self.assertIsNone(ctx["target_slot"])
        self.assertEqual(ctx["missing"], ["target_slot_unreadable"])
        # The address still places the position in BLOCK01, where bay 5 exists.
        self.assertEqual(ctx["bay_label"], "5")

    def test_two_blocks_each_use_their_own_grid(self):
        layout = self.layout
        asset = copy.deepcopy(next(a for a in layout["assets"] if a.get("code") == "BLOCK01"))
        asset.update(id=900, code="BLOCK02", name="Yard block BLOCK02")
        grid = copy.deepcopy(self.grid)
        grid.update(id=901, name="BLOCK02", layout_asset_id=900, max_rows=6, max_tier=5)
        lane = copy.deepcopy(next(t for t in layout["transfer_interfaces"] if t["code"] == "BLOCK01-TL"))
        lane.update(id=902, code="BLOCK02-TL", asset_id=900, storage_grid_id=901, side="right")
        layout["assets"].append(asset)
        layout["storage_grids"].insert(0, grid)
        layout["transfer_interfaces"].insert(0, lane)
        template_pile = layout["piles"][0]
        template_slot = copy.deepcopy(self.slot("BLOCK01.5.1.01"))
        next_id = 2000
        for row in range(6, 0, -1):
            next_id += 1
            pile = copy.deepcopy(template_pile)
            pile.update(id=next_id, storage_grid_id=901, bay=3, bay_name="5", row=row,
                        row_name=str(row), tiers=5)
            layout["piles"].insert(0, pile)
            next_id += 1
            slot = copy.deepcopy(template_slot)
            code = f"BLOCK02.5.{row}.05"
            slot.update(id=next_id, code=code, name=code, asset_id=900,
                        logical_address={"block": "BLOCK02", "bay": "5", "row": str(row), "tier": 5})
            layout["operational_positions"].insert(0, slot)
        self.save()

        self.assign_leg("BLOCK01.5.1.01")
        first = self.body()
        self.assertEqual(first["context"]["block"], "BLOCK01")
        self.assertEqual((first["context"]["max_rows"], first["context"]["max_tier"]), (4, 3))
        self.assertEqual([r["label"] for r in first["context"]["rows"]], ["1", "2", "3", "4"])
        self.assertEqual(first["context"]["truck_lane"]["side"], "left")
        self.assertEqual(first["reference"]["h_clear_m"], 8.77)

        self.assign_leg("BLOCK02.5.6.05")
        second = self.body()
        self.assertEqual(second["context"]["block"], "BLOCK02")
        self.assertEqual((second["context"]["max_rows"], second["context"]["max_tier"]), (6, 5))
        self.assertEqual([r["offset_m"] for r in second["context"]["rows"]],
                         [4.0, 6.8, 9.6, 12.4, 15.2, 18.0])
        self.assertEqual(second["context"]["truck_lane"]["side"], "right")
        self.assertEqual(second["context"]["target_slot"]["code"], "BLOCK02.5.6.05")
        self.assertEqual(second["context"]["target_slot"]["row_offset_m"], 18.0)
        self.assertEqual(second["reference"]["h_clear_m"], 13.95)

        self.assign_leg("BLOCK01.5.1.01")
        self.assertEqual(self.body()["reference"], first["reference"])

    def test_rows_from_grid_definition_when_no_piles_or_slots(self):
        self.layout["piles"] = []
        self.layout["operational_positions"] = [
            p for p in self.layout["operational_positions"] if p["position_kind"] != "yard_slot"
        ]
        self.grid.update(max_rows=3, row_naming="1,2,3...", initial_row="3")
        self.save()
        self.assertEqual([r["label"] for r in self.context()["rows"]], ["3", "4", "5"])

        self.grid.update(row_naming="1,3,5...", initial_row="1")
        self.save()
        self.assertEqual([r["label"] for r in self.context()["rows"]], ["1", "3", "5"])

        self.grid.update(row_naming="A,B,C...", initial_row="A")
        self.save()
        body = self.body()
        self.assertIsNone(body["context"])
        self.assertEqual(body["reference"], sp.reference_for("RTG"))

    def test_active_leg_without_yard_slot_in_block(self):
        self.stand("3")
        self.assign_leg()
        self.leg.destination_position_id = 121
        self.leg.source_payload = {"destination_position_code": "BLOCK01.5.1.01"}
        self.leg.save()
        ctx = self.context()
        self.assertIsNone(ctx["target_slot"])
        self.assertEqual(ctx["missing"], ["target_slot_unreadable"])
        self.assertEqual(ctx["bay_label"], "3")
        self.assertEqual(ctx["bay_label_source"], "standing_position")

    def test_missing_lane_side(self):
        self.stand("3")
        self.layout["transfer_interfaces"] = [
            t for t in self.layout["transfer_interfaces"] if t["code"] != "BLOCK01-TL"
        ]
        self.save()
        ctx = self.context()
        self.assertEqual(ctx["truck_lane"], {"offset_m": 0.0, "side": None, "label": "truck lane"})
        self.assertEqual(ctx["missing"], ["no_active_leg", "lane_side_unknown"])

    def test_right_lane_side_is_passed_through(self):
        for t in self.layout["transfer_interfaces"]:
            if t["code"] == "BLOCK01-TL":
                t["side"] = "right"
        self.save()
        self.assertEqual(self.context()["truck_lane"]["side"], "right")

    def test_context_ignores_since_and_changes_etag(self):
        self.assign_leg()
        self.handoff(state="driving_to_destination")
        first = self.client.get(f"/equipment/{self.rtg.pk}/spreader.json")
        full = first.json()
        incremental = self.body(query="?since_sim_ms=5000")
        self.assertIsNotNone(full.get("context"))
        self.assertEqual(incremental["context"], full["context"])
        EquipmentState.objects.filter(pk=self.tt.pk).update(work_state="at_destination_waiting")
        second = self.client.get(
            f"/equipment/{self.rtg.pk}/spreader.json", HTTP_IF_NONE_MATCH=first["ETag"],
        )
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["context"]["truck"]["present"])


class TruckPresentTests(RtgContextBase):
    def setUp(self):
        super().setUp()
        self.assign_leg()

    def truck(self):
        ctx = self.context()
        return ctx["truck"], ctx["missing"]

    def test_giver_pending_states(self):
        for state, present in [
            ("at_destination_waiting", True),
            ("driving_to_source", False),
            ("at_source_waiting", False),
            ("driving_to_destination", False),
            ("idle", False),
        ]:
            with self.subTest(state=state):
                self.handoff(state=state)
                truck, missing = self.truck()
                self.assertEqual(truck, {
                    "present": present, "che": self.tt.name,
                    "laden": True if present else None, "wait_state": "waiting_for_crane" if present else None,
                })
                self.assertEqual(missing, [])

    def test_receiver_is_present_only_at_its_pickup_point(self):
        for status in (Handoff.PENDING, Handoff.TRANSFERRED):
            for state, present in [
                ("at_source_waiting", True),
                ("at_destination_waiting", False),
                ("driving_to_destination", False),
                ("driving_to_source", False),
                ("idle", False),
            ]:
                with self.subTest(status=status, state=state):
                    self.handoff(status=status, state=state, receiver=True)
                    truck, missing = self.truck()
                    expected_laden = (status == Handoff.TRANSFERRED) if present else None
                    self.assertEqual(truck, {
                        "present": present, "che": self.tt.name, "laden": expected_laden,
                        "wait_state": "waiting_for_crane" if present and status == Handoff.PENDING else None,
                    })
                    self.assertEqual(missing, [])

    def test_closed_handoffs(self):
        for receiver in (False, True):
            for status in (Handoff.TRANSFERRED, Handoff.CANCELLED, Handoff.EXCEPTION):
                if receiver and status == Handoff.TRANSFERRED:
                    continue
                with self.subTest(receiver=receiver, status=status):
                    self.handoff(
                        status=status, receiver=receiver,
                        state="at_source_waiting" if receiver else "at_destination_waiting",
                    )
                    truck, missing = self.truck()
                    self.assertIs(truck["present"], False)
                    self.assertIsNone(truck["laden"])
                    self.assertEqual(missing, [])

    def test_laden_follows_the_handoff_while_the_truck_is_in_the_lane(self):
        # D-057 and the contract addendum of 29 Dec: laden says whether the
        # box is on the chassis.
        for receiver, status in [
            (False, Handoff.PENDING),
            (False, Handoff.TRANSFERRED),
            (True, Handoff.PENDING),
            (True, Handoff.TRANSFERRED),
        ]:
            with self.subTest(receiver=receiver, status=status):
                self.handoff(
                    status=status, receiver=receiver,
                    state="at_source_waiting" if receiver else "at_destination_waiting",
                )
                truck, missing = self.truck()
                if not receiver and status == Handoff.TRANSFERRED:
                    # Section 2.4: a giving TT that has transferred the box is
                    # no longer drawn, so laden is null.
                    self.assertEqual(truck, {"present": False, "che": self.tt.name, "laden": None, "wait_state": None})
                else:
                    laden = (status == Handoff.TRANSFERRED) if receiver else True
                    self.assertEqual(truck, {"present": True, "che": self.tt.name, "laden": laden,
                        "wait_state": "waiting_for_crane" if status == Handoff.PENDING else None})
                    self.assertIs(truck["laden"], laden)
                self.assertEqual(missing, [])

    def test_laden_value_for_each_role_and_handoff_state(self):
        cases = [
            (True, True, Handoff.PENDING, True),
            (True, True, Handoff.TRANSFERRED, False),
            (True, False, Handoff.PENDING, False),
            (True, False, Handoff.TRANSFERRED, True),
        ]
        for present, giver, status, expected in cases:
            with self.subTest(present=present, giver=giver, status=status):
                self.assertIs(sp._truck_laden(present, giver, status), expected)
        for giver in (True, False):
            for present in (False, None):
                for status in (Handoff.PENDING, Handoff.TRANSFERRED):
                    with self.subTest(present=present, giver=giver, status=status):
                        self.assertIsNone(sp._truck_laden(present, giver, status))
            for status in ("", None, "unknown", Handoff.CANCELLED, Handoff.EXCEPTION):
                with self.subTest(giver=giver, status=status):
                    self.assertIsNone(sp._truck_laden(True, giver, status))

    def test_laden_is_null_when_truck_is_absent_or_state_is_unknown(self):
        for receiver in (False, True):
            here = "at_source_waiting" if receiver else "at_destination_waiting"
            for status, state in [
                (Handoff.PENDING, "idle"),
                (Handoff.TRANSFERRED, "idle"),
                (Handoff.TRANSFERRED, "driving_to_destination"),
                (Handoff.PENDING, ""),
                (Handoff.TRANSFERRED, "something_else"),
                (Handoff.CANCELLED, here),
                (Handoff.EXCEPTION, here),
                ("unknown", here),
            ]:
                with self.subTest(receiver=receiver, status=status, state=state):
                    self.handoff(status=status, receiver=receiver, state=state)
                    truck, _ = self.truck()
                    self.assertIsNot(truck["present"], True)
                    self.assertIsNone(truck["laden"])

    def test_unknown_truck_state(self):
        for state in ("", "something_else", "waiting_for_handoff"):
            with self.subTest(state=state):
                self.handoff(state=state)
                truck, missing = self.truck()
                self.assertIsNone(truck["present"])
                self.assertIsNone(truck["laden"])
                self.assertEqual(missing, ["truck_state_unknown"])

    def test_no_handoff(self):
        truck, missing = self.truck()
        self.assertEqual(truck, {"present": False, "che": None, "laden": None, "wait_state": None})
        self.assertEqual(missing, [])

    def test_crane_handoff_partner_is_not_a_truck(self):
        qc_leg = self.order.operations.get(sequence=1)
        Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=qc_leg, receiver_operation=self.leg,
            giver_equipment=self.qc, receiver_equipment=self.rtg,
        )
        truck, _ = self.truck()
        self.assertEqual(truck, {"present": False, "che": None, "laden": None, "wait_state": None})


class BlockMaxTierTests(RtgContextBase):
    def setUp(self):
        super().setUp()
        # Link the fixture's RTG to the RTG under test by id.
        for che in self.snapshot["equipment"]["ches"]:
            if che["name"] == self.rtg.name:
                che["id"] = self.rtg.tos_che_id
        self.save()

    def issue(self, che, operation):
        # Dispatch loads the order afresh; the test's order still caches the
        # site as it was before the fixture saved its snapshot.
        self.order = type(self.order).objects.get(pk=self.order.pk)
        assignment = DispatchAssignment.objects.filter(operation=operation).first()
        if assignment is None:
            assignment = DispatchAssignment.objects.create(
                equipment=che, operation=operation, status=DispatchAssignment.ASSIGNED,
            )
        return dispatch._issue_leg_command(self.session, self.order, operation, che, assignment)

    def metric(self, command):
        event = OutboxEvent.objects.get(event_id=command.command_id)
        return [
            (m["type"], m["value"])
            for m in decode_payload(bytes(event.payload_bytes))["metrics"]
            if m.get("name") == "Command/BlockMaxTier"
        ]

    def rtg_metric(self):
        return self.metric(self.issue_or_reissue())

    def issue_or_reissue(self):
        # Each call creates another command; only the returned one is read.
        return self.issue(self.rtg, self.leg)

    def test_rtg_command_sends_the_blocks_max_tier(self):
        self.assign_leg()
        self.assertEqual(self.rtg_metric(), [("Int64", 3)])
        self.grid["max_tier"] = 5
        self.save()
        self.assertEqual(self.rtg_metric(), [("Int64", 5)])

    def test_pickup_from_yard_uses_source_block(self):
        self.grid["max_tier"] = 5
        self.save()
        self.assign_leg("BLOCK01.7.1.01", pick=True)
        self.assertEqual(self.rtg_metric(), [("Int64", 5)])

    def test_grid_found_by_layout_asset_code(self):
        self.grid.update(name="Renamed grid", max_tier=4)
        self.save()
        self.assign_leg()
        self.assertEqual(self.rtg_metric(), [("Int64", 4)])

    def test_leg_block_wins_over_rtg_block(self):
        asset = copy.deepcopy(next(a for a in self.layout["assets"] if a.get("code") == "BLOCK01"))
        asset.update(id=900, code="BLOCK02", name="Yard block BLOCK02")
        grid = copy.deepcopy(self.grid)
        grid.update(id=901, name="BLOCK02", layout_asset_id=900, max_tier=5)
        self.layout["assets"].append(asset)
        self.layout["storage_grids"].append(grid)
        p = copy.deepcopy(self.slot("BLOCK01.5.1.01"))
        p.update(id=902, code="BLOCK02.5.1.01", asset_id=900,
                 logical_address={"block": "BLOCK02", "bay": "5", "row": "1", "tier": 1})
        self.layout["operational_positions"].append(p)
        self.save()
        self.assign_leg()
        self.leg.destination_position_id = 902
        self.leg.source_payload = {"destination_position_code": "BLOCK02.5.1.01"}
        self.leg.save()
        self.assertEqual(self.rtg_metric(), [("Int64", 5)])

        # No yard slot on the leg: use the RTG's own block.
        self.leg.destination_position_id = 121
        self.leg.source_payload = {}
        self.leg.save()
        self.assertEqual(self.rtg_metric(), [("Int64", 3)])

    def test_omitted_when_unknown_or_invalid(self):
        self.assign_leg()
        for value in (None, 0, -1):
            with self.subTest(value=value):
                self.grid["max_tier"] = value
                self.save()
                self.assertEqual(self.rtg_metric(), [])
        self.grid.pop("max_tier")
        self.save()
        self.assertEqual(self.rtg_metric(), [])
        self.layout["storage_grids"] = []
        self.save()
        self.assertEqual(self.rtg_metric(), [])

    def freeze(self, projection=None):
        self.session.bootstrap_payload = {
            "projection": copy.deepcopy(self.snapshot if projection is None else projection),
        }
        self.session.save(update_fields=["bootstrap_payload"])

    def test_frozen_session_snapshot_wins_over_republished_site(self):
        self.assign_leg()
        self.grid["max_tier"] = 5
        self.save()
        self.freeze()
        self.grid["max_tier"] = 2
        self.save()
        self.assertEqual(self.rtg_metric(), [("Int64", 5)])
        # spreader.json still describes the live site snapshot.
        self.assertEqual(self.context()["max_tier"], 2)

        # Clearing the frozen projection falls back to the live site.
        self.session.bootstrap_payload = {}
        self.session.save(update_fields=["bootstrap_payload"])
        self.assertEqual(self.rtg_metric(), [("Int64", 2)])

    def test_frozen_unknown_block_is_not_replaced_by_live_value(self):
        self.assign_leg()
        frozen = copy.deepcopy(self.snapshot)
        frozen["layout"]["storage_grids"] = []
        self.freeze(frozen)
        self.assertEqual(self.rtg_metric(), [])

    def test_malformed_snapshot_omits_the_metric(self):
        self.assign_leg()
        no_slot = copy.deepcopy(self.snapshot)
        no_slot["equipment"] = ["malformed"]

        bad_positions = copy.deepcopy(self.snapshot)
        bad_positions["layout"]["operational_positions"] = 5

        bad_grids = copy.deepcopy(self.snapshot)
        bad_grids["layout"]["storage_grids"] = 5

        bad_assets = copy.deepcopy(self.snapshot)
        bad_assets["layout"]["storage_grids"][0]["name"] = "Renamed"
        bad_assets["layout"]["assets"] = 5

        bad_layout = copy.deepcopy(self.snapshot)
        bad_layout["layout"] = ["malformed"]

        for name, frozen, has_slot in [
            ("equipment", no_slot, False),
            ("positions", bad_positions, True),
            ("grids", bad_grids, True),
            ("assets", bad_assets, True),
            ("layout", bad_layout, True),
        ]:
            with self.subTest(name=name):
                if has_slot:
                    self.leg.destination_position_id = self.slot("BLOCK01.5.1.01")["id"]
                else:
                    self.leg.destination_position_id = None
                self.leg.source_position_id = 121
                self.leg.save()
                self.freeze(frozen)
                with self.assertLogs(sp.logger, level="WARNING") as logs:
                    command = self.issue(self.rtg, self.leg)
                self.assertEqual(command.command_type, "execute_order_leg")
                self.assertEqual(self.metric(command), [])
                self.assertMalformedWarning(logs)

        # The same malformed data on the live fallback is also omitted.
        self.session.bootstrap_payload = {}
        self.session.save(update_fields=["bootstrap_payload"])
        self.site.snapshot_payload = no_slot
        self.site.save(update_fields=["snapshot_payload"])
        self.leg.destination_position_id = None
        self.leg.save()
        with self.assertLogs(sp.logger, level="WARNING") as logs:
            self.assertEqual(self.rtg_metric(), [])
        self.assertMalformedWarning(logs)

    def assertMalformedWarning(self, logs):
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("WARNING", f"Omitting Command/BlockMaxTier: malformed site snapshot for RTG {self.rtg.name}")],
        )

    def test_non_object_snapshot_or_layout_warns_and_still_sends_command(self):
        self.assign_leg()
        for bad in (["malformed"], "malformed", 5, True):
            with self.subTest(frozen_layout=bad):
                frozen = copy.deepcopy(self.snapshot)
                frozen["layout"] = bad
                self.freeze(frozen)
                with self.assertLogs(sp.logger, level="WARNING") as logs:
                    command = self.issue(self.rtg, self.leg)
                self.assertEqual(command.command_type, "execute_order_leg")
                self.assertEqual(self.metric(command), [])
                self.assertMalformedWarning(logs)

        self.session.bootstrap_payload = {}
        self.session.save(update_fields=["bootstrap_payload"])
        live_cases = [("snapshot", bad) for bad in (["malformed"], [], "malformed", 5)]
        for bad in (["malformed"], "malformed"):
            live = copy.deepcopy(self.snapshot)
            live["layout"] = bad
            live_cases.append(("layout", live))
        for kind, live in live_cases:
            with self.subTest(live=kind, value=type(live).__name__):
                self.site.snapshot_payload = live
                self.site.save(update_fields=["snapshot_payload"])
                with self.assertLogs(sp.logger, level="WARNING") as logs:
                    command = self.issue(self.rtg, self.leg)
                self.assertEqual(command.command_type, "execute_order_leg")
                self.assertEqual(self.metric(command), [])
                self.assertMalformedWarning(logs)

    def test_cached_non_object_live_snapshot_warns_without_reloading(self):
        self.assign_leg()
        self.site.snapshot_payload = ["malformed"]
        self.site.save(update_fields=["snapshot_payload"])
        order = type(self.order).objects.get(pk=self.order.pk)
        sweep = dispatch.SweepContext()
        self.assertEqual(dispatch._session_site_snapshot(self.session, order.site, sweep_context=sweep), {})
        with self.assertNumQueries(0):
            for _ in range(2):
                with self.assertLogs(sp.logger, level="WARNING") as logs:
                    value = sp.command_block_max_tier(
                        self.session, order, self.leg, self.rtg, sweep_context=sweep,
                    )
                self.assertIsNone(value)
                self.assertMalformedWarning(logs)

        # A valid frozen snapshot still takes precedence over the live site.
        self.freeze()
        with self.assertNoLogs(sp.logger, level="WARNING"):
            value = sp.command_block_max_tier(
                self.session, order, self.leg, self.rtg, sweep_context=dispatch.SweepContext(),
            )
        self.assertEqual(value, self.grid["max_tier"])

    def test_unknown_or_boolean_max_tier_is_quietly_omitted(self):
        self.assign_leg()
        for value in (True, False):
            with self.subTest(max_tier=value):
                self.grid["max_tier"] = value
                self.save()
                with self.assertNoLogs(sp.logger, level="WARNING"):
                    self.assertEqual(self.rtg_metric(), [])
                self.assertIsNone(self.context())
        self.grid["max_tier"] = 3
        self.layout["storage_grids"] = []
        self.save()
        with self.assertNoLogs(sp.logger, level="WARNING"):
            self.assertEqual(self.rtg_metric(), [])
        self.site.snapshot_payload = {}
        self.site.save(update_fields=["snapshot_payload"])
        with self.assertNoLogs(sp.logger, level="WARNING"):
            self.assertEqual(self.rtg_metric(), [])

    def test_not_sent_on_cancel(self):
        self.assign_leg()
        command = self.issue(self.rtg, self.leg)
        self.assertEqual(self.metric(command), [("Int64", 3)])
        cancel = dispatch.queue_cancel_dcmd(command, reason="test")
        self.assertEqual(self.metric(cancel), [])

    def test_send_only_on_execute_order_leg(self):
        qc_leg = self.order.operations.get(sequence=1)
        self.assign_leg()
        qc = self.issue(self.qc, qc_leg)
        tt = self.issue(self.tt, self.tt_leg)
        self.assertEqual(qc.command_type, "execute_order_leg")
        self.assertEqual(self.metric(qc), [])
        self.assertEqual(self.metric(tt), [])
        h = self.handoff()
        self.tt_leg.refresh_from_db()
        assign = dispatch._issue_assign_handoff(self.session, self.order, self.tt_leg, h, self.rtg)
        self.assertEqual(self.metric(assign), [])


class RealDispatchBlockMaxTierTests(RtgContextBase):
    def test_normal_dispatch_of_h2(self):
        p = self.slot("BLOCK01.5.1.01")
        self.grid["max_tier"] = 5
        self.save()
        self.leg.destination_position_id = p["id"]
        payload = dict(self.leg.source_payload or {})
        payload["destination_position_code"] = p["code"]
        self.leg.source_payload = payload
        self.leg.save()
        _, _, h2_cmd, rtg_cmd = self.run_h2()
        self.assertIsNotNone(rtg_cmd)
        self.assertEqual(self.dcmd_metrics(rtg_cmd).get("Command/BlockMaxTier"), 5)
        self.assertNotIn("Command/BlockMaxTier", self.dcmd_metrics(h2_cmd))
        for che in (self.qc, *self.tts):
            cmd = self.command_for(che)
            if cmd is not None:
                self.assertNotIn("Command/BlockMaxTier", self.dcmd_metrics(cmd))


class TruckHeightTests(RtgContextBase):
    def references(self):
        yield "RTG", self.body(self.rtg)["reference"]
        yield "QC", self.body(self.qc)["reference"]
        self.layout["storage_grids"] = []
        self.save()
        body = self.body(self.rtg)
        self.assertIsNone(body["context"])
        yield "RTG without context", body["reference"]

    def test_chassis_deck_and_laden_top_replace_old_field(self):
        for name, ref in self.references():
            with self.subTest(name=name):
                self.assertNotIn("tt_chassis_top_m", ref)
                self.assertEqual(ref["tt_chassis_deck_m"], 1.51)
                self.assertEqual(ref["tt_laden_top_m"], 4.10)

    def test_laden_top_minus_chassis_deck_is_one_box(self):
        for name, ref in self.references():
            with self.subTest(name=name):
                difference = ref["tt_laden_top_m"] - ref["tt_chassis_deck_m"]
                self.assertAlmostEqual(difference, 2.59, delta=0.001)
                self.assertAlmostEqual(difference, ref["container_height_m"], delta=0.001)


class TruckWaitStateTests(RtgContextBase):
    def setUp(self):
        super().setUp()
        self.assignment = self.assign_leg()
        self.set_leg("dispatched")

    def set_leg(self, status):
        self.leg.refresh_from_db()
        self.leg.status = status
        self.leg.save(update_fields=["status"])

    def phase(self, phase, *, locked=False, session=None):
        raw = {
            "Session/Id": str((session or self.session).pk),
            "Sim/TimeMs": 1000,
            "Spreader/Phase": phase,
            "State/TwistlockClosed": locked,
        }
        EquipmentState.objects.filter(pk=self.rtg.pk).update(raw_state=raw)

    def wait_state(self):
        truck = self.context()["truck"]
        self.assertIn("wait_state", truck)
        return truck["wait_state"]

    def put_truck(self, receiver=False, status=Handoff.PENDING, state=None):
        if state is None:
            state = "at_source_waiting" if receiver else "at_destination_waiting"
        return self.handoff(status=status, state=state, receiver=receiver)

    def test_truck_in_lane_waits_until_rtg_starts_transfer(self):
        for receiver in (False, True):
            for status in ("planned", "dispatched", "working"):
                for phase in (None, "idle", "trolley_to_source"):
                    with self.subTest(receiver=receiver, status=status, phase=phase):
                        self.put_truck(receiver)
                        self.set_leg(status)
                        if phase is None:
                            EquipmentState.objects.filter(pk=self.rtg.pk).update(raw_state={})
                        else:
                            self.phase(phase)
                        self.assertEqual(self.wait_state(), "waiting_for_crane")

    def test_null_when_truck_is_not_in_the_lane(self):
        self.assertIsNone(self.wait_state())  # no hand-off
        for receiver in (False, True):
            other = "at_destination_waiting" if receiver else "at_source_waiting"
            for state in ("driving_to_source", "driving_to_destination", "idle", other, ""):
                with self.subTest(receiver=receiver, state=state):
                    self.put_truck(receiver, state=state)
                    self.assertIsNone(self.wait_state())

    def test_null_when_handoff_is_not_pending(self):
        for receiver in (False, True):
            for status in (Handoff.TRANSFERRED, Handoff.CANCELLED, Handoff.EXCEPTION, "unknown"):
                with self.subTest(receiver=receiver, status=status):
                    self.put_truck(receiver, status=status)
                    self.assertIsNone(self.wait_state())

    def test_null_when_rtg_has_started_transfer_from_giving_truck(self):
        self.put_truck(False)
        self.set_leg("working")
        for phase in (
            "hoist_down_source", "locking", "clear_up", "hoist_up_loaded",
            "traverse", "lower", "unlocking", "hoist_up_clear",
        ):
            with self.subTest(phase=phase):
                self.phase(phase)
                self.assertIsNone(self.wait_state())
        self.phase("idle", locked=True)
        self.assertIsNone(self.wait_state())

    def test_receiving_truck_waits_until_rtg_lowers_onto_it(self):
        self.assign_leg("BLOCK01.7.4.03", pick=True)
        self.put_truck(True)
        self.set_leg("working")
        for phase, locked in (("hoist_down_source", False), ("traverse", True)):
            with self.subTest(phase=phase):
                self.phase(phase, locked=locked)
                self.assertEqual(self.wait_state(), "waiting_for_crane")
        for phase in ("lower", "unlocking", "hoist_up_clear"):
            with self.subTest(phase=phase):
                self.phase(phase, locked=phase == "lower")
                self.assertIsNone(self.wait_state())

    def test_null_when_rtg_leg_is_closed_or_blocked(self):
        self.put_truck(False)
        for status in ("complete", "failed", "cancelled", "blocked"):
            with self.subTest(status=status):
                self.set_leg(status)
                self.assertIsNone(self.wait_state())

    def test_uses_rtg_leg_not_truck_leg(self):
        self.put_truck(False)
        self.tt_leg.status = "working"
        self.tt_leg.save(update_fields=["status"])
        self.assertEqual(self.wait_state(), "waiting_for_crane")

    def test_ignores_spreader_phase_from_another_session(self):
        self.put_truck(False)
        self.set_leg("working")
        self.phase("hoist_down_source")
        rtg = EquipmentState.objects.get(pk=self.rtg.pk)
        raw = dict(rtg.raw_state)
        raw["Session/Id"] = str(uuid.uuid4())
        EquipmentState.objects.filter(pk=self.rtg.pk).update(raw_state=raw)
        self.assertEqual(self.wait_state(), "waiting_for_crane")

    def test_null_without_active_leg(self):
        self.put_truck(False)
        self.assignment.status = DispatchAssignment.COMPLETE
        self.assignment.save(update_fields=["status"])
        self.assertEqual(self.context()["truck"], {
            "present": False, "che": None, "laden": None, "wait_state": None,
        })

    def test_wait_state_is_derived_independently_from_handoff(self):
        self.put_truck(False)
        equipment = EquipmentState.objects.get(pk=self.rtg.pk)
        h = Handoff.objects.get(receiver_operation=self.leg)
        tt = EquipmentState.objects.get(pk=self.tt.pk)
        self.assertEqual(sp._truck_wait_state(equipment, h, tt, True), "waiting_for_crane")


class SlotReadingRegressionTests(RtgContextBase):
    def setUp(self):
        super().setUp()
        self.stand("3")
        self.assign_leg("BLOCK01.5.1.01")

    def test_lane_or_dummy_destination_uses_real_source_slot(self):
        destination = self.slot("BLOCK01.5.1.01")
        source = self.slot("BLOCK01.7.2.02")
        for code in (
            "BLOCK01-DUMMY-03", "BLOCK01-DUMMY-03.5.1.01",
            "BLOCK01-TL.01", "BLOCK01-TL.5.1.01",
        ):
            with self.subTest(destination=code):
                destination["code"] = code
                self.save()
                self.leg.destination_position_id = destination["id"]
                self.leg.source_position_id = source["id"]
                self.leg.source_payload = {}
                self.leg.save()
                body = self.body()
                target = body["context"]["target_slot"]
                self.assertIsNotNone(target)
                self.assertEqual((target["code"], target["role"]), ("BLOCK01.7.2.02", "pick"))
                self.assertEqual(body["chips"]["bay"], "7")
                self.assertEqual(body["context"]["bay_label"], "7")
                self.assertEqual(body["context"]["missing"], [])

    def test_target_row_must_match_stored_padding(self):
        p = self.slot("BLOCK01.5.1.01")
        p["code"] = "BLOCK01.5.01.01"
        self.save()
        ctx = self.context()
        self.assertIsNone(ctx["target_slot"])
        self.assertEqual(ctx["missing"], ["target_slot_unreadable"])

        for pile in self.layout["piles"]:
            if pile["row_name"] == "1":
                pile["row_name"] = "01"
        self.save()
        ctx = self.context()
        self.assertEqual(ctx["target_slot"]["row_label"], "01")

        p["code"] = "BLOCK01.5.1.01"
        self.save()
        ctx = self.context()
        self.assertIsNone(ctx["target_slot"])
        self.assertEqual(ctx["missing"], ["target_slot_unreadable"])

    def test_absurdly_long_tier_is_unreadable(self):
        p = self.slot("BLOCK01.5.1.01")
        for pick in (False, True):
            for tier in ("1" * 4301, "1" * 5000, "1234567890"):
                with self.subTest(pick=pick, digits=len(tier)):
                    code = f"BLOCK01.5.1.{tier}"
                    p["code"] = code
                    self.save()
                    if pick:
                        self.leg.source_position_id = p["id"]
                        self.leg.destination_position_id = 121
                        self.leg.source_payload = {}
                    else:
                        self.leg.source_position_id = 121
                        self.leg.destination_position_id = p["id"]
                        self.leg.source_payload = {"destination_position_code": code}
                    self.leg.save()
                    body = self.body()
                    self.assertIsNone(body["context"]["target_slot"])
                    self.assertEqual(body["context"]["missing"], ["target_slot_unreadable"])

    def test_target_slot_itself_rejects_lane_and_dummy_codes(self):
        # Direct call: other endpoint paths also filter these codes.
        for block in ("BLOCK01", "BLOCK01-TL", "BLOCK01-DUMMY-01"):
            with self.subTest(block=block):
                snapshot = {"layout": {
                    "storage_grids": [{"id": 1, "name": block}],
                    "piles": [{"storage_grid_id": 1, "bay_name": "5", "row_name": "1"}],
                }}
                rows = [{"label": "1", "offset_m": 2.0}]
                result = sp._target_slot(
                    {"code": f"{block}.5.1.01"}, "set_down", snapshot, block, 3, rows,
                )
                if block == "BLOCK01":
                    self.assertIsNotNone(result)
                    self.assertEqual(result["tier"], 1)
                else:
                    self.assertIsNone(result)


class TruckWaitStateLatchTests(RtgContextBase):
    def setUp(self):
        super().setUp()
        self.assignment = self.assign_leg()
        self.t = 1000
        self.born = False

    def report(self, phase, *, locked=False):
        self.t += 1000
        metrics = self.spreader_metrics(self.t, hoist=6.0, trolley=0.0, phase=phase, locked=locked, working=True)
        self.send(self.rtg, metrics, kind="DDATA" if self.born else "DBIRTH")
        self.born = True

    def truck(self, receiver, state=None):
        if state is None:
            state = "at_source_waiting" if receiver else "at_destination_waiting"
        return self.handoff(receiver=receiver, state=state)

    def wait_state(self):
        return self.context()["truck"]["wait_state"]

    def restore_truck(self, receiver):
        EquipmentState.objects.filter(pk=self.tt.pk).update(
            work_state="at_source_waiting" if receiver else "at_destination_waiting",
        )

    def test_transfer_start_latches_null_without_polling_during_transfer(self):
        self.report("trolley_to_source")
        for receiver, start in ((False, "hoist_down_source"), (True, "lower")):
            for later in ("idle", "trolley_to_source", "unknown_phase"):
                with self.subTest(receiver=receiver, later=later):
                    self.report("trolley_to_source")
                    self.truck(receiver)
                    self.assertEqual(self.wait_state(), "waiting_for_crane")
                    # Nobody polls while the RTG is in the transfer phase.
                    self.report(start)
                    self.report(later)
                    self.restore_truck(receiver)
                    self.assertIsNone(self.wait_state())

    def test_latch_survives_pruning_and_truck_leaving_lane(self):
        for receiver, start in ((False, "hoist_down_source"), (True, "lower")):
            with self.subTest(receiver=receiver):
                self.report("trolley_to_source")
                self.truck(receiver, state="driving_to_source")
                self.report(start)
                self.t += 130_000
                self.report("idle")
                self.restore_truck(receiver)
                self.assertEqual([row[1] for row in self.samples(self.rtg)], ["idle"])
                self.assertIsNone(self.wait_state())

    def test_receiving_truck_is_not_latched_by_pickup_from_stack(self):
        self.report("trolley_to_source")
        self.truck(True)
        for phase, locked in (
            ("hoist_down_source", False), ("locking", True),
            ("hoist_up_loaded", True), ("traverse", True),
        ):
            self.report(phase, locked=locked)
            self.restore_truck(True)
            self.assertEqual(self.wait_state(), "waiting_for_crane")
        self.report("lower", locked=True)
        self.report("traverse", locked=True)
        self.restore_truck(True)
        self.assertIsNone(self.wait_state())

    def test_next_leg_starts_unlatched(self):
        self.report("trolley_to_source")
        self.truck(False)
        self.report("hoist_down_source")
        self.report("idle")
        self.restore_truck(False)
        self.assertIsNone(self.wait_state())

        self.assignment.status = DispatchAssignment.COMPLETE
        self.assignment.save(update_fields=["status"])
        order = self.order
        ops = list(order.operations.order_by("sequence"))
        operation_model = type(self.leg)
        sequence = max(o.sequence for o in ops)
        created = []
        for offset, template in enumerate((self.tt_leg, self.leg), 1):
            nxt = operation_model.objects.get(pk=template.pk)
            nxt.pk = None
            nxt._state.adding = True
            nxt.sequence = sequence + offset
            nxt.tos_leg_id = max(o.tos_leg_id for o in ops) + offset
            nxt.status = "dispatched"
            nxt.save(force_insert=True)
            created.append(nxt)
        self.tt_leg, self.leg = created
        DispatchAssignment.objects.create(
            equipment=self.rtg, operation=self.leg, status=DispatchAssignment.EXECUTING,
        )
        self.truck(False)
        self.report("trolley_to_source")
        self.restore_truck(False)
        self.assertEqual(self.wait_state(), "waiting_for_crane")

    def test_transfer_does_not_latch_another_pending_leg(self):
        self.report("trolley_to_source")
        for receiver, start in ((False, "hoist_down_source"), (True, "lower")):
            with self.subTest(receiver=receiver):
                self.report("idle")
                self.truck(receiver)
                ops = list(self.order.operations.order_by("sequence"))
                created = []
                for offset, template in enumerate((self.tt_leg, self.leg), 1):
                    nxt = type(self.leg).objects.get(pk=template.pk)
                    nxt.pk = None
                    nxt._state.adding = True
                    nxt.sequence = max(o.sequence for o in ops) + offset
                    nxt.tos_leg_id = max(o.tos_leg_id for o in ops) + offset
                    nxt.status = "planned"
                    nxt.save(force_insert=True)
                    created.append(nxt)
                tt_op, rtg_op = created
                if receiver:
                    other = Handoff.objects.create(
                        handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
                        giver_operation=rtg_op, receiver_operation=tt_op,
                        giver_equipment=self.rtg, receiver_equipment=self.tt,
                    )
                else:
                    other = Handoff.objects.create(
                        handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
                        giver_operation=tt_op, receiver_operation=rtg_op,
                        giver_equipment=self.tt, receiver_equipment=self.rtg,
                    )
                self.report(start)
                self.report("idle")
                self.restore_truck(receiver)
                self.assertIsNone(self.wait_state())

                self.assignment.status = DispatchAssignment.COMPLETE
                self.assignment.save(update_fields=["status"])
                rtg_op.status = "dispatched"
                rtg_op.save(update_fields=["status"])
                self.tt_leg, self.leg = tt_op, rtg_op
                self.assignment = DispatchAssignment.objects.create(
                    equipment=self.rtg, operation=rtg_op, status=DispatchAssignment.EXECUTING,
                )
                self.assertEqual(self.wait_state(), "waiting_for_crane")
                other.refresh_from_db()
                self.assertFalse(other.rtg_transfer_started)
