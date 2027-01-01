"""Live QC/RTG spreader side-profile: GET /equipment/<id>/spreader.json (tcl-002.7).

Contract: vault Design/BE-spreader-side-profile-contract-2026-12-24.md (aligned with
FE-spreader-side-profile-2026-12-24.md v0.2, eec19e9).
"""

import io
import json
import uuid
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command

from .models import (
    DispatchAssignment,
    EquipmentState,
    Handoff,
    SimulationSession,
)
from .services.oee_ideal_cycle import OEE_IDEAL_CYCLE_CONFIG as CFG
from .services.sparkplug_runtime import process_sparkplug_message
from .sparkplug import encode_payload
from .test_handoffs import CONTAINER, HandoffTestBase

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "scenario_import_v1_events.json"


def EquipmentSpreaderSample_model():
    from .models import EquipmentSpreaderSample
    return EquipmentSpreaderSample


def url(equipment):
    pk = equipment.pk if hasattr(equipment, "pk") else equipment
    return f"/equipment/{pk}/spreader.json"


class SpreaderTestBase(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="ops", password="secret")
        self.client.force_login(self.user)
        self.snapshot = json.loads(FIXTURE.read_text())["snapshot_document"]["payload"]
        self.site.snapshot_payload = self.snapshot
        self.site.save(update_fields=["snapshot_payload"])
        self.mseq = 10

    def topic(self, kind, che):
        return f"spBv1.0/{self.session.sparkplug_group_id}/{kind}/{self.session.sparkplug_node_id}/{che.sparkplug_device_id}"

    def spreader_metrics(self, sim_ms, *, hoist=21.6, trolley=0.0, phase="idle",
                         locked=False, working=False, **extra):
        metrics = {
            "Session/Id": str(self.session.pk),
            "Sim/TimeMs": sim_ms,
            "State/Working": working,
            "Position/HoistHeightM": hoist,
            "Position/TrolleyOffsetM": trolley,
            "Motion/HoistSpeedMps": 0.0,
            "Motion/TrolleySpeedMps": 0.0,
            "State/TwistlockClosed": locked,
            "Spreader/Phase": phase,
            "Energy/PowerKw": 12.5,
            "Energy/ConsumedKwhSinceStart": 1.25,
            "Equipment/EnergySource": "Electric",
            "Motion/DrivingSpeedMps": 0.0,
        }
        metrics.update(extra)
        return {k: v for k, v in metrics.items() if v is not _MISSING}

    def send(self, che, metrics, kind="DDATA"):
        self.mseq += 1
        encoded = []
        for name, value in metrics.items():
            if isinstance(value, bool):
                typ = "Boolean"
            elif isinstance(value, int):
                typ = "Int64"
            elif isinstance(value, float):
                typ = "Double"
            else:
                typ = "String"
            encoded.append({"name": name, "type": typ, "value": value})
        if kind == "DBIRTH":
            encoded.append({"name": "Identity/Id", "type": "Int64", "value": che.tos_che_id})
        process_sparkplug_message(self.topic(kind, che), encode_payload(encoded, sequence=self.mseq))

    def samples(self, che):
        return list(
            EquipmentSpreaderSample_model().objects.filter(equipment=che)
            .order_by("sim_time_ms", "id")
            .values_list("sim_time_ms", "phase", "twistlock_locked", "edge")
        )

    def get_json(self, equipment, query=""):
        response = self.client.get(url(equipment) + query)
        return response, (response.json() if response.status_code != 304 else None)


class _Missing:
    pass


_MISSING = _Missing()


class SpreaderEndpointTests(SpreaderTestBase):
    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(url(self.qc))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_non_get_is_405(self):
        for method in ("post", "put", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(url(self.qc))
                self.assertEqual(response.status_code, 405)

    def test_unknown_id_is_404(self):
        response = self.client.get("/equipment/999999/spreader.json")
        self.assertEqual(response.status_code, 404)

    def test_tt_is_404_not_spreader_equipment(self):
        tt = self.tts[0]
        response = self.client.get(url(tt))
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertEqual(body["code"], "not_spreader_equipment")
        self.assertEqual(body["equipment_id"], tt.pk)
        self.assertEqual(body["type"], "TT")

    def test_qc_and_rtg_top_level(self):
        for che, kind, code in ((self.qc, "QC", "QC01"), (self.rtg, "RTG", "RTG01")):
            with self.subTest(kind=kind):
                response, body = self.get_json(che)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(body["equipment_id"], che.pk)
                self.assertEqual(body["code"], code)
                self.assertEqual(body["kind"], kind)
                self.assertEqual(body["contract_version"], "tcl-002.7")
                self.assertEqual(set(body), {
                    "equipment_id", "code", "kind", "contract_version", "latest",
                    "samples", "chips", "reference", "context", "cadence",
                })
                self.assertIsNone(body["latest"])
                self.assertEqual(body["samples"], [])
                self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_latest_fields_from_raw_state(self):
        self.send(self.qc, self.spreader_metrics(
            50_000, hoist=-2.5, trolley=30.0, phase="locking", locked=False, working=True,
            **{"Motion/HoistSpeedMps": 1.44, "Motion/TrolleySpeedMps": 2.05},
        ), kind="DBIRTH")
        _, body = self.get_json(self.qc)
        latest = body["latest"]
        self.assertEqual(set(latest), {
            "sim_time_ms", "received_at", "hoist_height_m", "trolley_offset_m",
            "hoist_speed_mps", "trolley_speed_mps", "twistlock_locked", "phase",
            "working", "power_kw", "consumed_kwh_since_start", "edge",
        })
        self.assertEqual(latest["sim_time_ms"], 50_000)
        self.assertEqual(latest["hoist_height_m"], -2.5)
        self.assertEqual(latest["trolley_offset_m"], 30.0)
        self.assertEqual(latest["hoist_speed_mps"], 1.44)
        self.assertEqual(latest["trolley_speed_mps"], 2.05)
        self.assertIs(latest["twistlock_locked"], False)
        self.assertEqual(latest["phase"], "locking")
        self.assertIs(latest["working"], True)
        self.assertEqual(latest["power_kw"], 12.5)
        self.assertEqual(latest["consumed_kwh_since_start"], 1.25)
        self.assertIs(latest["edge"], True)
        self.assertTrue(latest["received_at"].endswith("Z"))

    def test_etag_and_if_none_match_304(self):
        self.send(self.qc, self.spreader_metrics(1000), kind="DBIRTH")
        first = self.client.get(url(self.qc))
        etag = first["ETag"]
        self.assertTrue(etag)
        again = self.client.get(url(self.qc), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again["ETag"], etag)
        self.send(self.qc, self.spreader_metrics(3000, hoist=20.0))
        changed = self.client.get(url(self.qc), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], etag)

    def test_since_sim_ms_is_strictly_greater(self):
        self.send(self.qc, self.spreader_metrics(1000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(3000, hoist=20.0))
        self.send(self.qc, self.spreader_metrics(5000, hoist=18.0))
        _, body = self.get_json(self.qc, "?since_sim_ms=3000")
        self.assertEqual([s["sim_time_ms"] for s in body["samples"]], [5000])
        _, body = self.get_json(self.qc, "?since_sim_ms=0")
        self.assertEqual([s["sim_time_ms"] for s in body["samples"]], [1000, 3000, 5000])
        _, body = self.get_json(self.qc, "?since_sim_ms=5000")
        self.assertEqual(body["samples"], [])
        # latest is not filtered by since_sim_ms
        self.assertEqual(body["latest"]["sim_time_ms"], 5000)

    def test_since_sim_ms_invalid_is_400(self):
        for bad in ("-1", "abc", "1.5", "+1", "", "\u0661\u0662", "\uff11", " 1", "1e3"):
            with self.subTest(bad=bad):
                response = self.client.get(url(self.qc) + "?since_sim_ms=" + bad)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], "invalid_since_sim_ms")

    def test_sample_shape(self):
        self.send(self.rtg, self.spreader_metrics(2000, hoist=10.27), kind="DBIRTH")
        _, body = self.get_json(self.rtg)
        self.assertEqual(body["samples"], [{
            "sim_time_ms": 2000, "hoist_height_m": 10.27, "trolley_offset_m": 0.0,
            "twistlock_locked": False, "phase": "idle", "edge": True,
        }])


class SpreaderIngestionTests(SpreaderTestBase):
    def test_dbirth_and_ddata_record_samples_with_edge_flag(self):
        self.send(self.qc, self.spreader_metrics(1000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(3000, hoist=20.0))
        self.send(self.qc, self.spreader_metrics(3200, hoist=19.8, phase="trolley_to_source"))
        self.send(self.qc, self.spreader_metrics(5200, hoist=17.0, phase="trolley_to_source", locked=True))
        self.send(self.qc, self.spreader_metrics(7200, hoist=16.0, phase="trolley_to_source", locked=True))
        self.assertEqual(self.samples(self.qc), [
            (1000, "idle", False, True),
            (3000, "idle", False, False),
            (3200, "trolley_to_source", False, True),
            (5200, "trolley_to_source", True, True),
            (7200, "trolley_to_source", True, False),
        ])

    def test_tt_and_messages_without_spreader_metrics_record_nothing(self):
        self.send(self.tts[0], self.spreader_metrics(1000), kind="DBIRTH")
        self.assertEqual(EquipmentSpreaderSample_model().objects.count(), 0)
        plain = {"Session/Id": str(self.session.pk), "Sim/TimeMs": 2000, "State/Working": True}
        self.send(self.qc, plain, kind="DBIRTH")
        self.assertEqual(EquipmentSpreaderSample_model().objects.count(), 0)
        no_sim = self.spreader_metrics(0)
        del no_sim["Sim/TimeMs"]
        self.send(self.qc, no_sim)
        self.assertEqual(EquipmentSpreaderSample_model().objects.count(), 0)

    def test_prune_window_is_120s_of_sim_time(self):
        self.send(self.qc, self.spreader_metrics(0), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(1000))
        self.send(self.qc, self.spreader_metrics(121_000))
        times = [row[0] for row in self.samples(self.qc)]
        self.assertEqual(times, [1000, 121_000])  # 0 is exactly 121000-120000: not older than the window, kept
        self.send(self.qc, self.spreader_metrics(121_001))
        times = [row[0] for row in self.samples(self.qc)]
        self.assertEqual(times, [121_000, 121_001])

    def test_hard_cap_300_rows_per_crane(self):
        self.send(self.qc, self.spreader_metrics(0), kind="DBIRTH")
        for i in range(1, 305):
            self.send(self.qc, self.spreader_metrics(i * 100, hoist=20.0))
        rows = self.samples(self.qc)
        self.assertEqual(len(rows), 300)
        self.assertEqual(rows[0][0], 500)
        self.assertEqual(rows[-1][0], 30_400)
        # another crane keeps its own rows
        self.send(self.rtg, self.spreader_metrics(30_400), kind="DBIRTH")
        self.assertEqual(len(self.samples(self.rtg)), 1)
        self.assertEqual(len(self.samples(self.qc)), 300)

    def test_scenario_reset_clears_samples(self):
        self.send(self.qc, self.spreader_metrics(1000), kind="DBIRTH")
        self.assertEqual(EquipmentSpreaderSample_model().objects.count(), 1)
        self.session.actual_state = SimulationSession.STOPPED
        self.session.save(update_fields=["actual_state"])
        call_command("scenario_reset", "import_v1", "--noinput", stdout=io.StringIO())
        self.assertEqual(EquipmentSpreaderSample_model().objects.count(), 0)

    def test_equipment_delete_cascades(self):
        self.send(self.rtg, self.spreader_metrics(1000), kind="DBIRTH")
        EquipmentSpreaderSample_model().objects.filter(equipment=self.rtg).exists()
        self.assertEqual(EquipmentSpreaderSample_model()._meta.get_field("equipment").remote_field.on_delete.__name__, "CASCADE")


class SpreaderReferenceTests(SpreaderTestBase):
    def test_qc_reference(self):
        _, body = self.get_json(self.qc)
        ref = body["reference"]
        self.assertEqual(ref["quay_datum_m"], 0.0)
        self.assertNotIn("tt_chassis_top_m", ref)
        self.assertEqual(ref["tt_laden_top_m"], CFG.tt_set_down_height_m)
        self.assertAlmostEqual(ref["tt_chassis_deck_m"], CFG.tt_set_down_height_m - CFG.container_height_m)
        self.assertEqual(ref["container_height_m"], CFG.container_height_m)
        self.assertEqual(ref["hatch_coaming_top_m"], 16.0)
        self.assertAlmostEqual(ref["deck_top_m"], 15.51)
        self.assertEqual(ref["deck_tier1_top_m"], 18.1)
        self.assertEqual(ref["h_clear_baseline_m"], 17.5)
        self.assertEqual(ref["h_top_baseline_m"], 19.5)
        self.assertAlmostEqual(ref["h_clear_deck_m"], 19.6)
        self.assertAlmostEqual(ref["h_top_deck_m"], 21.6)
        self.assertEqual(ref["trolley_home_m"], 0.0)
        self.assertEqual(ref["trolley_home_label"], "quay lane")
        self.assertEqual(ref["trolley_default_m"], 45.0)
        self.assertEqual(ref["trolley_far_label"], "seaside")
        self.assertNotIn("yard_ground_m", ref)
        self.assertNotIn("row_offsets_m", ref)

    def test_rtg_reference(self):
        _, body = self.get_json(self.rtg)
        ref = body["reference"]
        self.assertEqual(ref["yard_ground_m"], 0.0)
        self.assertNotIn("tt_chassis_top_m", ref)
        self.assertEqual(ref["tt_chassis_deck_m"], 1.51)
        self.assertEqual(ref["tt_laden_top_m"], 4.10)
        self.assertEqual(ref["container_height_m"], 2.59)
        self.assertEqual(ref["tier_tops_m"], [2.59, 5.18, 7.77])
        self.assertEqual(ref["max_tier_height_m"], 7.77)
        self.assertEqual(ref["row_offsets_m"], [4.0, 6.8, 9.6, 12.4])
        self.assertAlmostEqual(ref["h_clear_m"], 8.77)
        self.assertAlmostEqual(ref["h_top_m"], 10.27)
        self.assertEqual(ref["trolley_home_m"], 0.0)
        self.assertEqual(ref["trolley_home_label"], "truck lane")
        self.assertEqual(ref["trolley_max_m"], 12.4)
        self.assertEqual(ref["trolley_far_label"], "rows 1..4")
        self.assertNotIn("quay_datum_m", ref)

    def test_reference_follows_config(self):
        from unittest import mock
        from dataclasses import replace
        changed = replace(CFG, tt_set_down_height_m=4.5)
        with mock.patch("execution.services.oee_ideal_cycle.OEE_IDEAL_CYCLE_CONFIG", changed):
            _, body = self.get_json(self.qc)
        self.assertNotIn("tt_chassis_top_m", body["reference"])
        self.assertEqual(body["reference"]["tt_laden_top_m"], 4.5)
        self.assertEqual(body["reference"]["tt_chassis_deck_m"], 1.91)


class SpreaderChipsTests(SpreaderTestBase):
    def chips(self, che):
        return self.get_json(che)[1]["chips"]

    def bay_anchor(self, bay, block="BLOCK01"):
        pts = [
            p for p in self.snapshot["layout"]["operational_positions"]
            if p.get("position_kind") == "yard_slot"
            and (p.get("logical_address") or {}).get("block") == block
            and str((p.get("logical_address") or {}).get("bay")) == str(bay)
        ]
        return (
            sum(p["latitude"] for p in pts) / len(pts),
            sum(p["longitude"] for p in pts) / len(pts),
        )

    def slot_id(self, bay, block="BLOCK01"):
        return next(
            p["id"] for p in self.snapshot["layout"]["operational_positions"]
            if p.get("position_kind") == "yard_slot"
            and (p.get("logical_address") or {}).get("block") == block
            and str((p.get("logical_address") or {}).get("bay")) == str(bay)
        )

    def assign(self, che, operation, status=DispatchAssignment.EXECUTING):
        return DispatchAssignment.objects.create(operation=operation, equipment=che, status=status)

    def test_chip_keys_and_defaults(self):
        chips = self.chips(self.qc)
        self.assertEqual(set(chips), {
            "spreader_size_ft", "container_number", "wait_cause_che", "waiting_for",
            "block", "bay", "gantrying", "freshness", "energy_source", "representative",
        })
        self.assertIsNone(chips["spreader_size_ft"])
        self.assertIsNone(chips["container_number"])
        self.assertIsNone(chips["wait_cause_che"])
        self.assertIsNone(chips["waiting_for"])
        self.assertIsNone(chips["block"])
        self.assertIsNone(chips["bay"])
        self.assertIs(chips["gantrying"], False)
        self.assertEqual(set(chips["freshness"]), {"stale", "connected", "last_seen"})
        self.assertIs(chips["freshness"]["connected"], True)

    def test_energy_source_and_representative(self):
        self.send(self.qc, self.spreader_metrics(1000), kind="DBIRTH")
        self.assertEqual(self.chips(self.qc)["energy_source"], "Electric")
        for profile, expected in (("realistic", True), ("fast", False), (None, None), ("other", None)):
            with self.subTest(profile=profile):
                SimulationSession.objects.filter(pk=self.session.pk).update(timing_profile=profile)
                self.assertIs(self.chips(self.qc)["representative"], expected)

    def test_freshness_disconnected(self):
        EquipmentState.objects.filter(pk=self.qc.pk).update(device_connected=False)
        chips = self.chips(self.qc)
        self.assertIs(chips["freshness"]["connected"], False)
        self.assertIs(chips["freshness"]["stale"], True)

    def test_container_number_from_active_order(self):
        qc_leg = self.order.operations.get(sequence=1)
        self.assign(self.qc, qc_leg)
        self.assertEqual(self.chips(self.qc)["container_number"], CONTAINER)

    def handoff_with_tt(self, crane, crane_seq, tt):
        crane_leg = self.order.operations.get(sequence=crane_seq)
        tt_leg = self.order.operations.get(sequence=2)
        self.assign(crane, crane_leg)
        DispatchAssignment.objects.create(operation=tt_leg, equipment=tt, status=DispatchAssignment.EXECUTING)
        if crane_seq == 1:
            giver, receiver = crane_leg, tt_leg
            giver_eq, receiver_eq = crane, tt
        else:
            giver, receiver = tt_leg, crane_leg
            giver_eq, receiver_eq = tt, crane
        return Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=giver, receiver_operation=receiver,
            giver_equipment=giver_eq, receiver_equipment=receiver_eq,
            status=Handoff.PENDING,
        )

    def test_waiting_for_tt_with_cause(self):
        self.handoff_with_tt(self.qc, 1, self.tts[1])
        EquipmentState.objects.filter(pk=self.qc.pk).update(work_state="waiting_for_tt")
        chips = self.chips(self.qc)
        self.assertEqual(chips["waiting_for"], "TT")
        self.assertEqual(chips["wait_cause_che"], self.tts[1].name)

    def test_waiting_for_tt_without_assigned_tt(self):
        EquipmentState.objects.filter(pk=self.rtg.pk).update(work_state="waiting_for_tt")
        chips = self.chips(self.rtg)
        self.assertEqual(chips["waiting_for"], "TT")
        self.assertIsNone(chips["wait_cause_che"])

    def test_waiting_for_handoff(self):
        self.handoff_with_tt(self.rtg, 3, self.tts[0])
        EquipmentState.objects.filter(pk=self.rtg.pk).update(work_state="waiting_for_handoff")
        chips = self.chips(self.rtg)
        self.assertEqual(chips["waiting_for"], "handoff")
        self.assertEqual(chips["wait_cause_che"], self.tts[0].name)

    def test_waiting_for_tt_cause_is_only_a_tt(self):
        # Defensive: a hand-off partner that is itself a crane is not reported as the TT cause.
        qc_leg = self.order.operations.get(sequence=1)
        rtg_leg = self.order.operations.get(sequence=3)
        self.assign(self.qc, qc_leg)
        Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=qc_leg, receiver_operation=rtg_leg,
            giver_equipment=self.qc, receiver_equipment=self.rtg, status=Handoff.PENDING,
        )
        EquipmentState.objects.filter(pk=self.qc.pk).update(work_state='waiting_for_tt')
        chips = self.chips(self.qc)
        self.assertEqual(chips['waiting_for'], 'TT')
        self.assertIsNone(chips['wait_cause_che'])

    def test_not_waiting_when_working(self):
        self.handoff_with_tt(self.qc, 1, self.tts[1])
        EquipmentState.objects.filter(pk=self.qc.pk).update(work_state="holding")
        chips = self.chips(self.qc)
        self.assertIsNone(chips["waiting_for"])
        self.assertIsNone(chips["wait_cause_che"])

    def test_gantrying_from_driving_speed(self):
        self.send(self.rtg, self.spreader_metrics(1000, **{"Motion/DrivingSpeedMps": 1.2}), kind="DBIRTH")
        self.assertIs(self.chips(self.rtg)["gantrying"], True)
        self.send(self.rtg, self.spreader_metrics(3000, **{"Motion/DrivingSpeedMps": 0.0}))
        self.assertIs(self.chips(self.rtg)["gantrying"], False)

    def test_rtg_block_from_snapshot_asset(self):
        self.assertEqual(self.chips(self.rtg)["block"], "BLOCK01")

    def test_rtg_bay_projected_from_live_position(self):
        lat, lon = self.bay_anchor("5")
        EquipmentState.objects.filter(pk=self.rtg.pk).update(latitude=lat, longitude=lon)
        bay = self.chips(self.rtg)["bay"]
        self.assertEqual(bay, "5")
        self.assertIsInstance(bay, str)
        # mid-gantry between bay 5 and bay 7: the 40 ft even bay 6 sits between them
        lat5, lon5 = self.bay_anchor("5")
        lat7, lon7 = self.bay_anchor("7")
        EquipmentState.objects.filter(pk=self.rtg.pk).update(
            latitude=lat5 + 0.6 * (lat7 - lat5), longitude=lon5 + 0.6 * (lon7 - lon5),
        )
        self.assertEqual(self.chips(self.rtg)["bay"], "6")

    def test_rtg_bay_keeps_zero_padding(self):
        for p in self.snapshot["layout"]["operational_positions"]:
            la = p.get("logical_address") or {}
            if p.get("position_kind") == "yard_slot" and la.get("bay") is not None:
                la["bay"] = f"{int(la['bay']):02d}"
                parts = p["code"].split(".")
                parts[1] = la["bay"]
                p["code"] = ".".join(parts)
        for pile in self.snapshot["layout"].get("piles") or []:
            pile["bay_name"] = f"{int(pile['bay_name']):02d}"
        for e in self.snapshot["layout"].get("even_bays") or []:
            e["bay_name"] = f"{int(e['bay_name']):02d}"
        self.site.snapshot_payload = self.snapshot
        self.site.save(update_fields=["snapshot_payload"])
        lat, lon = self.bay_anchor("05")
        EquipmentState.objects.filter(pk=self.rtg.pk).update(latitude=lat, longitude=lon)
        self.assertEqual(self.chips(self.rtg)["bay"], "05")

    def test_rtg_bay_falls_back_to_active_order_position(self):
        rtg_leg = self.order.operations.get(sequence=3)
        rtg_leg.destination_position_id = self.slot_id("9")
        rtg_leg.save(update_fields=["destination_position_id"])
        self.assign(self.rtg, rtg_leg)
        # far away from the block: projection cannot match a bay
        EquipmentState.objects.filter(pk=self.rtg.pk).update(latitude=0.0, longitude=0.0)
        self.assertEqual(self.chips(self.rtg)["bay"], "9")
        EquipmentState.objects.filter(pk=self.rtg.pk).update(latitude=None, longitude=None)
        self.assertEqual(self.chips(self.rtg)["bay"], "9")

    def test_qc_has_no_block_or_bay(self):
        lat, lon = self.bay_anchor("5")
        EquipmentState.objects.filter(pk=self.qc.pk).update(latitude=lat, longitude=lon)
        chips = self.chips(self.qc)
        self.assertIsNone(chips["block"])
        self.assertIsNone(chips["bay"])


class SpreaderEtagSinceTests(SpreaderTestBase):
    def test_etag_differs_by_since_sim_ms_when_body_is_equal(self):
        self.send(self.qc, self.spreader_metrics(1000), kind='DBIRTH')
        a = self.client.get(url(self.qc) + '?since_sim_ms=5000')
        b = self.client.get(url(self.qc) + '?since_sim_ms=6000')
        self.assertEqual(a.json()['samples'], [])
        self.assertEqual(b.json()['samples'], [])
        self.assertNotEqual(a['ETag'], b['ETag'])
        c = self.client.get(url(self.qc) + '?since_sim_ms=6000', HTTP_IF_NONE_MATCH=a['ETag'])
        self.assertEqual(c.status_code, 200)


class SpreaderCadenceTests(SpreaderTestBase):
    def test_cadence_defaults(self):
        _, body = self.get_json(self.qc)
        self.assertEqual(body["cadence"], {
            "working_ms": 2000, "idle_ms": 20000, "edge_publish": True, "time_scale": 1.0,
        })

    def test_time_scale_from_session(self):
        SimulationSession.objects.filter(pk=self.session.pk).update(time_scale=2.5)
        _, body = self.get_json(self.rtg)
        self.assertEqual(body["cadence"]["time_scale"], 2.5)
        self.assertIsInstance(body["cadence"]["time_scale"], float)

    def test_time_scale_default_without_session(self):
        EquipmentState.objects.filter(pk=self.qc.pk).update(simulation_session=None)
        _, body = self.get_json(self.qc)
        self.assertEqual(body["cadence"]["time_scale"], 1.0)


class SpreaderSessionScopeTests(SpreaderTestBase):
    """Review M-1: the sample window belongs to one simulation session / clock run."""

    def new_session(self):
        SimulationSession.objects.filter(pk=self.session.pk).update(
            actual_state=SimulationSession.STOPPED, node_connected=False,
        )
        session2 = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum='a' * 64,
            sparkplug_group_id=self.session.sparkplug_group_id,
            sparkplug_node_id=self.session.sparkplug_node_id,
            actual_state=SimulationSession.RUNNING, node_connected=True,
        )
        # NBIRTH rebinds every CHE row of the site to the new session.
        EquipmentState.objects.filter(site=self.site).update(simulation_session=session2)
        self.session = session2
        self.qc.refresh_from_db()
        self.rtg.refresh_from_db()
        return session2

    def run1(self):
        self.send(self.qc, self.spreader_metrics(600_000, hoist=19.6), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(602_000, hoist=17.5))
        self.assertEqual([r[0] for r in self.samples(self.qc)], [600_000, 602_000])

    def test_new_session_without_scenario_reset_drops_previous_run(self):
        self.run1()
        self.new_session()
        self.send(self.qc, self.spreader_metrics(0, hoist=21.6), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(2_000, hoist=20.0))
        self.assertEqual([r[0] for r in self.samples(self.qc)], [0, 2_000])
        _, body = self.get_json(self.qc)
        self.assertEqual(body['latest']['sim_time_ms'], 2_000)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [0, 2_000])
        self.send(self.qc, self.spreader_metrics(4_000, hoist=18.0))
        self.send(self.qc, self.spreader_metrics(200_000, hoist=21.6))
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [200_000])

    def test_read_filters_to_current_session(self):
        self.run1()
        self.new_session()
        # No run 2 telemetry yet: run 1 samples must not be served.
        _, body = self.get_json(self.qc)
        self.assertEqual(body['samples'], [])

    def test_same_session_dbirth_clock_restart_clears_samples(self):
        self.run1()
        self.send(self.qc, self.spreader_metrics(0, hoist=21.6), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(2_000, hoist=20.0))
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [0, 2_000])

    def test_same_session_backwards_jump_beyond_window_clears_samples(self):
        self.run1()
        self.send(self.qc, self.spreader_metrics(1_000, hoist=21.6))
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [1_000])

    def test_new_session_with_short_previous_run_deletes_old_rows(self):
        # Run 1 ended below 120 s, so the backwards-jump rule alone would keep its rows.
        self.send(self.qc, self.spreader_metrics(3_000), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(5_000, hoist=20.0))
        run1 = self.session.pk
        self.new_session()
        self.send(self.qc, self.spreader_metrics(0, hoist=21.6))  # DDATA, not DBIRTH
        model = EquipmentSpreaderSample_model()
        self.assertEqual(model.objects.filter(equipment=self.qc, simulation_session_id=run1).count(), 0)
        self.assertEqual([r[0] for r in self.samples(self.qc)], [0])

    def test_dbirth_restart_within_window_clears_samples(self):
        self.send(self.qc, self.spreader_metrics(3_000), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(5_000, hoist=20.0))
        self.send(self.qc, self.spreader_metrics(0, hoist=21.6), kind='DBIRTH')
        self.assertEqual([r[0] for r in self.samples(self.qc)], [0])
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [0])

    def test_backwards_jump_just_beyond_window_clears_samples(self):
        self.send(self.qc, self.spreader_metrics(130_000), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(5_000, hoist=20.0))  # 125 s back, DDATA
        self.assertEqual([r[0] for r in self.samples(self.qc)], [5_000])

    def test_small_backwards_ddata_within_window_is_kept(self):
        self.send(self.qc, self.spreader_metrics(5_000), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(200, hoist=20.0))
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [200, 5_000])

    def test_dbirth_same_clock_keeps_samples(self):
        self.send(self.qc, self.spreader_metrics(5_000), kind='DBIRTH')
        self.send(self.qc, self.spreader_metrics(7_000, hoist=20.0))
        self.send(self.qc, self.spreader_metrics(7_000, hoist=20.0), kind='DBIRTH')
        _, body = self.get_json(self.qc)
        self.assertEqual([x['sim_time_ms'] for x in body['samples']], [5_000, 7_000, 7_000])

    def test_samples_store_their_session(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind='DBIRTH')
        model = EquipmentSpreaderSample_model()
        self.assertEqual(
            list(model.objects.filter(equipment=self.qc).values_list('simulation_session_id', flat=True)),
            [self.session.pk],
        )


class SpreaderSinceLengthTests(SpreaderTestBase):
    """Review m-1: huge since_sim_ms digit strings are 400, never 500."""

    def test_huge_since_sim_ms_is_400(self):
        for bad in ('9' * 5000, '9' * 4301, '9223372036854775808', '1' + '0' * 19):
            with self.subTest(length=len(bad)):
                response = self.client.get(url(self.qc) + '?since_sim_ms=' + bad)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()['code'], 'invalid_since_sim_ms')

    def test_int64_max_since_sim_ms_is_accepted(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind='DBIRTH')
        for ok in ('9223372036854775807', '0' * 30 + '1000', '0' * 25 + '9' * 18):
            with self.subTest(value=ok[:8]):
                response = self.client.get(url(self.qc) + '?since_sim_ms=' + ok)
                self.assertEqual(response.status_code, 200)
        response = self.client.get(url(self.qc) + '?since_sim_ms=' + '0' * 30 + '999')
        self.assertEqual([x['sim_time_ms'] for x in response.json()['samples']], [1_000])


class SpreaderSampleHardeningTests(SpreaderTestBase):
    """Post-merge QA #194 n-2 and n-4 (QA-PR191-194-postmerge-8270d90 §6)."""

    def new_session(self):
        return SpreaderSessionScopeTests.new_session(self)

    def served_times(self, che, query=""):
        _, body = self.get_json(che, query)
        return body, [s["sim_time_ms"] for s in body["samples"]]

    # --- n-2: a far-future Sim/TimeMs must not prune real samples ---

    def test_far_future_sample_does_not_prune_real_samples(self):
        self.send(self.qc, self.spreader_metrics(600_000, hoist=19.6), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(602_000, hoist=17.5))
        for bad in (10 ** 18, 2 ** 63 - 1):
            with self.subTest(sim_time_ms=bad):
                self.send(self.qc, self.spreader_metrics(bad, hoist=16.0))
                self.assertEqual([r[0] for r in self.samples(self.qc)], [600_000, 602_000])
                body, times = self.served_times(self.qc)
                self.assertEqual(times, [600_000, 602_000])
                # latest stays on the retained clock so the trail is not dropped.
                self.assertEqual(body["latest"]["sim_time_ms"], 602_000)

    def test_far_future_dbirth_does_not_prune_real_samples(self):
        self.send(self.qc, self.spreader_metrics(10_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(12_000, hoist=20.0))
        self.send(self.qc, self.spreader_metrics(10 ** 18, hoist=21.6), kind="DBIRTH")
        body, times = self.served_times(self.qc)
        self.assertEqual(times, [10_000, 12_000])

    def test_real_samples_continue_after_far_future_sample(self):
        self.send(self.qc, self.spreader_metrics(600_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(602_000, hoist=17.5))
        self.send(self.qc, self.spreader_metrics(2 ** 63 - 1, hoist=16.0))
        self.send(self.qc, self.spreader_metrics(604_000, hoist=16.5, phase="locking"))
        body, times = self.served_times(self.qc)
        self.assertEqual(times, [600_000, 602_000, 604_000])
        self.assertEqual(body["latest"]["sim_time_ms"], 604_000)
        # The 120 s window still prunes normally afterwards.
        self.send(self.qc, self.spreader_metrics(724_000, hoist=18.0))
        _, times = self.served_times(self.qc)
        self.assertEqual(times, [604_000, 724_000])
        self.send(self.qc, self.spreader_metrics(724_001, hoist=18.0))
        _, times = self.served_times(self.qc)
        self.assertEqual(times, [724_000, 724_001])

    def test_far_future_sample_on_empty_window_is_replaced_by_real_sample(self):
        self.send(self.qc, self.spreader_metrics(10 ** 18), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(2_000, hoist=20.0))
        _, times = self.served_times(self.qc)
        self.assertEqual(times, [2_000])

    def test_large_legitimate_forward_jump_still_prunes(self):
        # QA probe: an RTG jump to sim 10,000,000 prunes the RTG's old samples.
        self.send(self.rtg, self.spreader_metrics(1_000), kind="DBIRTH")
        self.send(self.rtg, self.spreader_metrics(3_000, hoist=9.0))
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        self.send(self.rtg, self.spreader_metrics(10_000_000, hoist=10.27))
        _, times = self.served_times(self.rtg)
        self.assertEqual(times, [10_000_000])
        _, qc_times = self.served_times(self.qc)
        self.assertEqual(qc_times, [1_000])

    def test_forward_jump_at_far_future_horizon_still_prunes(self):
        # A forward jump of exactly the horizon is still a real sample and prunes;
        # one millisecond beyond it is far-future and must not prune.
        horizon = 31_536_000_000  # 365 days of sim time
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(1_000 + horizon, hoist=20.0))
        _, times = self.served_times(self.qc)
        self.assertEqual(times, [1_000 + horizon])
        self.send(self.qc, self.spreader_metrics(1_000 + 2 * horizon + 1, hoist=19.0))
        _, times = self.served_times(self.qc)
        self.assertEqual(times, [1_000 + horizon])

    # --- n-4: latest must not show the previous run after a session rebind ---

    def test_latest_is_null_after_rebind_before_new_run_telemetry(self):
        self.send(self.qc, self.spreader_metrics(600_000, hoist=19.6), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(602_000, hoist=17.5))
        self.send(self.rtg, self.spreader_metrics(602_000, hoist=10.27), kind="DBIRTH")
        self.new_session()
        for che in (self.qc, self.rtg):
            with self.subTest(che=che.name):
                response, body = self.get_json(che)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(body["samples"], [])
                self.assertIsNone(body["latest"])
                self.assertEqual(set(body), {
                    "equipment_id", "code", "kind", "contract_version", "latest",
                    "samples", "chips", "reference", "context", "cadence",
                })

    def test_latest_returns_after_new_run_reports(self):
        self.send(self.qc, self.spreader_metrics(600_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(602_000, hoist=17.5))
        self.new_session()
        _, body = self.get_json(self.qc)
        self.assertIsNone(body["latest"])
        self.send(self.qc, self.spreader_metrics(0, hoist=21.6), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(2_000, hoist=20.0))
        _, body = self.get_json(self.qc)
        self.assertEqual(body["latest"]["sim_time_ms"], 2_000)
        self.assertEqual([s["sim_time_ms"] for s in body["samples"]], [0, 2_000])
        self.assertIs(body["latest"]["edge"], False)

    def test_latest_kept_when_since_sim_ms_filters_every_sample(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(3_000, hoist=20.0))
        body, times = self.served_times(self.qc, "?since_sim_ms=3000")
        self.assertEqual(times, [])
        self.assertEqual(body["latest"]["sim_time_ms"], 3_000)

    def test_latest_kept_after_same_session_disconnect(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        EquipmentState.objects.filter(pk=self.qc.pk).update(
            device_connected=False, data_valid=False,
        )
        _, body = self.get_json(self.qc)
        self.assertEqual(body["latest"]["sim_time_ms"], 1_000)
        self.assertEqual([s["sim_time_ms"] for s in body["samples"]], [1_000])

    def test_latest_kept_when_raw_state_has_no_session_id(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        qc = EquipmentState.objects.get(pk=self.qc.pk)
        raw = dict(qc.raw_state)
        raw.pop("Session/Id", None)
        EquipmentState.objects.filter(pk=self.qc.pk).update(raw_state=raw)
        self.new_session()
        _, body = self.get_json(self.qc)
        self.assertEqual(body["samples"], [])
        self.assertEqual(body["latest"]["sim_time_ms"], 1_000)

    def test_latest_follows_forward_jump_of_exactly_the_horizon(self):
        horizon = 31_536_000_000
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        self.send(self.qc, self.spreader_metrics(1_000 + horizon, hoist=20.0))
        body, times = self.served_times(self.qc)
        self.assertEqual(times, [1_000 + horizon])
        self.assertEqual(body["latest"]["sim_time_ms"], 1_000 + horizon)

    def test_latest_is_null_when_session_was_deleted(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        EquipmentState.objects.filter(pk=self.qc.pk).update(simulation_session=None)
        _, body = self.get_json(self.qc)
        self.assertEqual(body["samples"], [])
        self.assertIsNone(body["latest"])

    def test_latest_kept_when_raw_state_session_id_is_unparseable(self):
        self.send(self.qc, self.spreader_metrics(1_000), kind="DBIRTH")
        qc = EquipmentState.objects.get(pk=self.qc.pk)
        raw = dict(qc.raw_state)
        raw["Session/Id"] = "not-a-session"
        EquipmentState.objects.filter(pk=self.qc.pk).update(raw_state=raw)
        _, body = self.get_json(self.qc)
        self.assertEqual(body["latest"]["sim_time_ms"], 1_000)
