"""QC/RTG lift speeds on the MiniTOS execution snapshot (D-152 T-QC, S6/S7).

Godot reads `lifting_speed_empty_m_per_min` / `lifting_speed_full_load_m_per_min`
from each CHE's `equipment.types` entry in the bootstrap projection, but the
snapshot's `equipment.types` was built from concrete model fields only, and the
two lift speeds are properties over the hoist component profile. Every real run
therefore used the default speeds. These tests pin the additive keys.
"""
import math
from unittest import mock

from django.test import TestCase

from minitos_core.models import (
    Che,
    EquipmentType,
    LayoutVersion,
    SiteConfigurationSnapshot,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.services import site_sync
from minitos_core.services.site_sync import publish_site_configuration

EMPTY = "lifting_speed_empty_m_per_min"
LADEN = "lifting_speed_full_load_m_per_min"


class SnapshotLiftSpeedTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Seed once per class; each test runs in a rolled-back transaction.
        reset_scenario("import_v1", containers=1, reset_epoch="20261229T120000Z-lift01")

    def republish(self):
        layout = LayoutVersion.objects.order_by("-pk").first()
        publish_site_configuration(layout)
        return SiteConfigurationSnapshot.objects.order_by("-revision").first()

    def types_by_code(self, snapshot):
        return {t["equipment_type"]: t for t in snapshot.payload["equipment"]["types"]}

    def type_of(self, code):
        return Che.objects.filter(equipment_type__equipment_type=code).first().equipment_type

    def set_hoist(self, equipment_type, *, empty=None, laden=None):
        hoist = equipment_type.component_profiles.get(role="hoist")
        config = dict(hoist.default_configuration)
        if empty is not None:
            config["maximum_speed_empty_m_s"] = empty
        if laden is not None:
            config["maximum_speed_loaded_m_s"] = laden
        hoist.default_configuration = config
        hoist.save(update_fields=["default_configuration"])


class SnapshotLiftSpeedTests(SnapshotLiftSpeedTestBase):
    def test_unset_lift_speeds_are_published_as_zero(self):
        types = self.types_by_code(self.republish())
        for code in ("STS", "RTG"):
            with self.subTest(code=code):
                self.assertEqual(types[code][EMPTY], 0.0)
                self.assertEqual(types[code][LADEN], 0.0)

    def test_every_equipment_type_carries_both_keys_as_floats(self):
        snapshot = self.republish()
        entries = snapshot.payload["equipment"]["types"]
        self.assertGreaterEqual(len(entries), 3)
        self.assertEqual({t["equipment_type"] for t in entries}, {"STS", "TT", "RTG"})
        for entry in entries:
            with self.subTest(code=entry["equipment_type"]):
                self.assertIn(EMPTY, entry)
                self.assertIn(LADEN, entry)
                self.assertIsInstance(entry[EMPTY], float)
                self.assertIsInstance(entry[LADEN], float)

    def test_configured_qc_and_rtg_lift_speeds_are_published(self):
        qc = self.type_of("STS")
        qc.lifting_speed_empty_m_per_min = 90.0
        qc.lifting_speed_full_load_m_per_min = 45.0
        qc.save()
        rtg = self.type_of("RTG")
        rtg.lifting_speed_empty_m_per_min = 72.0
        rtg.lifting_speed_full_load_m_per_min = 60.0
        rtg.save()

        types = self.types_by_code(self.republish())
        self.assertEqual(types["STS"][EMPTY], 90.0)
        self.assertEqual(types["STS"][LADEN], 45.0)
        self.assertEqual(types["RTG"][EMPTY], 72.0)
        self.assertEqual(types["RTG"][LADEN], 60.0)
        # A type without a hoist keeps the default.
        self.assertEqual(types["TT"][EMPTY], 0.0)
        self.assertEqual(types["TT"][LADEN], 0.0)

    def test_negative_stored_lift_speeds_are_published_as_zero(self):
        self.set_hoist(self.type_of("STS"), empty=-1.5, laden=-0.25)
        types = self.types_by_code(self.republish())
        self.assertEqual(types["STS"][EMPTY], 0.0)
        self.assertEqual(types["STS"][LADEN], 0.0)

    def test_non_finite_or_unreadable_lift_speeds_are_published_as_zero(self):
        # The JSON column cannot store NaN or Infinity, so the property is
        # patched to return each unusable value.
        qc = self.type_of("STS")
        for bad in (math.nan, math.inf, -math.inf, "fast", None, True):
            with self.subTest(value=bad):
                def fake(self_, name, default, _bad=bad):
                    if self_.pk == qc.pk and name in (EMPTY, LADEN):
                        return _bad
                    return default

                with mock.patch.object(EquipmentType, "_component_profile_value", fake):
                    snapshot = self.republish()
                types = self.types_by_code(snapshot)
                self.assertEqual(types["STS"][EMPTY], 0.0)
                self.assertEqual(types["STS"][LADEN], 0.0)
                # The payload stays canonical JSON, so the checksum is computable.
                self.assertEqual(snapshot.checksum, site_sync.snapshot_checksum(snapshot.payload))

    def test_existing_type_fields_are_unchanged(self):
        types = self.types_by_code(self.republish())
        self.assertIn("max_lift_weight_kg", types["STS"])
        self.assertEqual(types["STS"]["id"], self.type_of("STS").pk)


class SnapshotStoredMalformedLiftSpeedTests(SnapshotLiftSpeedTestBase):
    """QA #230 m-2: malformed values stored in the hoist profile publish 0.0.

    The values are written straight into the stored hoist configuration, not
    patched onto the property, because ``get_equipment_type_legacy_value``
    converts the stored value (``float(True) * 60`` = 60.0) or raises
    (list, dict) before ``_published_lift_speed`` sees it.
    """

    def publish_with(self, *, empty=None, laden=None):
        self.set_hoist(self.type_of("STS"), empty=empty, laden=laden)
        snapshot = self.republish()
        self.assertEqual(snapshot.checksum, site_sync.snapshot_checksum(snapshot.payload))
        return self.types_by_code(snapshot)["STS"]

    def test_stored_boolean_true_is_published_as_zero(self):
        row = self.publish_with(empty=True, laden=True)
        self.assertEqual(row[EMPTY], 0.0)
        self.assertEqual(row[LADEN], 0.0)

    def test_stored_boolean_false_is_published_as_zero(self):
        row = self.publish_with(empty=False, laden=False)
        self.assertEqual(row[EMPTY], 0.0)
        self.assertEqual(row[LADEN], 0.0)

    def test_stored_list_is_published_as_zero(self):
        row = self.publish_with(empty=[1.5], laden=[])
        self.assertEqual(row[EMPTY], 0.0)
        self.assertEqual(row[LADEN], 0.0)

    def test_stored_dict_is_published_as_zero(self):
        row = self.publish_with(empty={"v": 1.5}, laden={})
        self.assertEqual(row[EMPTY], 0.0)
        self.assertEqual(row[LADEN], 0.0)

    def test_stored_malformed_value_on_one_key_leaves_the_other_key(self):
        row = self.publish_with(empty=True, laden=0.75)
        self.assertEqual(row[EMPTY], 0.0)
        self.assertEqual(row[LADEN], 45.0)
        row = self.publish_with(empty=1.5, laden={})
        self.assertEqual(row[EMPTY], 90.0)
        self.assertEqual(row[LADEN], 0.0)

    def test_stored_numeric_and_unreadable_strings(self):
        # Existing conversion: a numeric string is read as m/min without * 60.
        for empty, laden, expected_empty, expected_laden in (
            ("90", "abc", 90.0, 0.0),
            ("abc", "90", 0.0, 90.0),
        ):
            with self.subTest(empty=empty, laden=laden):
                row = self.publish_with(empty=empty, laden=laden)
                self.assertIsInstance(row[EMPTY], float)
                self.assertIsInstance(row[LADEN], float)
                self.assertEqual(row[EMPTY], expected_empty)
                self.assertEqual(row[LADEN], expected_laden)



class SnapshotLiftSpeedPrecisionTests(SnapshotLiftSpeedTestBase):
    """QA #230 m-1: kill S12 (fractional speeds truncated) and S14 (positive
    speeds below 30 m/min treated as unset)."""

    def test_fractional_lift_speeds_are_published_unchanged(self):
        # 1.234 m/s -> 74.04 m/min; 0.7555 m/s -> 45.33 m/min.
        self.set_hoist(self.type_of("STS"), empty=1.234, laden=0.7555)
        row = self.types_by_code(self.republish())["STS"]
        self.assertAlmostEqual(row[EMPTY], 74.04, places=6)
        self.assertAlmostEqual(row[LADEN], 45.33, places=6)
        self.assertNotEqual(row[EMPTY], float(int(row[EMPTY])))

    def test_small_positive_lift_speeds_are_published_unchanged(self):
        # 0.25 m/s -> 15 m/min; 0.1 m/s -> 6 m/min; both positive and below 30.
        self.set_hoist(self.type_of("RTG"), empty=0.25, laden=0.1)
        row = self.types_by_code(self.republish())["RTG"]
        self.assertAlmostEqual(row[EMPTY], 15.0, places=6)
        self.assertAlmostEqual(row[LADEN], 6.0, places=6)
