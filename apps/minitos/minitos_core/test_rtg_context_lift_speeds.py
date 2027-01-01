"""RTG execution-context lift speeds are sanitised like the snapshot (D-152 T-QC).

The SME re-check of #230 (vault e538323, point 7) found that
`scms.site.execution-context.v1` `rtg_lift_speeds` read the equipment
properties directly: a stored `true` reached the RTG ideal as 60.0 m/min while
the snapshot sent 0.0, and a stored list or dict made publishing fail.
"""
from django.test import TestCase

from minitos_core.models import (
    Che,
    IntegrationOutbox,
    LayoutVersion,
    SiteConfigurationSnapshot,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.services.site_sync import (
    EXECUTION_CONTEXT_SCHEMA,
    publish_site_configuration,
    snapshot_checksum,
)

# (stored hoist key, snapshot key, execution-context key)
EMPTY = ("maximum_speed_empty_m_s", "lifting_speed_empty_m_per_min", "lift_empty_m_per_min")
LADEN = ("maximum_speed_loaded_m_s", "lifting_speed_full_load_m_per_min", "lift_laden_m_per_min")


class RtgExecutionContextLiftSpeedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Seed once per class; each test runs in a rolled-back transaction.
        reset_scenario("import_v1", containers=1, reset_epoch="20270101T082000Z-rtg01")

    def setUp(self):
        self.rtgs = list(
            Che.objects.filter(equipment_type__equipment_type="RTG").select_related("equipment_type")
        )
        self.assertTrue(self.rtgs)
        self.rtg_type = self.rtgs[0].equipment_type

    def store(self, *, empty, laden):
        hoist = self.rtg_type.component_profiles.get(role="hoist", is_active=True)
        config = dict(hoist.default_configuration)
        config[EMPTY[0]] = empty
        config[LADEN[0]] = laden
        hoist.default_configuration = config
        hoist.save(update_fields=["default_configuration"])

    def assert_published(self, *, empty, laden, expected_empty, expected_laden):
        self.store(empty=empty, laden=laden)
        layout = LayoutVersion.objects.order_by("-pk").first()
        publish_site_configuration(layout)
        snapshot = SiteConfigurationSnapshot.objects.order_by("-revision").first()
        self.assertEqual(snapshot.checksum, snapshot_checksum(snapshot.payload))
        context = (
            IntegrationOutbox.objects.filter(schema=EXECUTION_CONTEXT_SCHEMA)
            .order_by("-created_at", "-pk")
            .first()
            .payload["data"]
        )
        self.assertEqual(context["snapshot_checksum"], snapshot.checksum)
        speeds = {r["che_id"]: r for r in context["rtg_lift_speeds"]}
        snap = next(
            t for t in snapshot.payload["equipment"]["types"] if t["id"] == self.rtg_type.pk
        )
        for rtg in self.rtgs:
            self.assertIn(rtg.pk, speeds)
            for (_, snap_key, ctx_key), expected in ((EMPTY, expected_empty), (LADEN, expected_laden)):
                published = speeds[rtg.pk][ctx_key]
                self.assertIsInstance(published, float)
                self.assertAlmostEqual(published, expected, places=6)
                # The RTG ideal and the simulator must see the same speed.
                self.assertEqual(published, snap[snap_key])

    def check_both_keys(self, bad_values):
        for bad in bad_values:
            with self.subTest(key="empty", value=bad):
                self.assert_published(empty=bad, laden=0.25, expected_empty=0.0, expected_laden=15.0)
            with self.subTest(key="laden", value=bad):
                self.assert_published(empty=1.5, laden=bad, expected_empty=90.0, expected_laden=0.0)

    def test_stored_true_is_published_as_zero(self):
        self.check_both_keys([True])

    def test_stored_list_is_published_as_zero(self):
        self.check_both_keys([[1.5], []])

    def test_stored_dict_is_published_as_zero(self):
        self.check_both_keys([{"v": 1.5}, {}])

    def test_stored_nan_is_published_as_zero(self):
        # The JSON column cannot store a NaN number, but the property returns
        # stored strings unchanged, so a stored "nan" becomes float NaN.
        self.check_both_keys(["nan"])

    def test_valid_and_unset_speeds_agree_with_the_snapshot(self):
        self.assert_published(empty=1.234, laden=0.25, expected_empty=74.04, expected_laden=15.0)
        self.assert_published(empty=None, laden=None, expected_empty=0.0, expected_laden=0.0)

    def test_stored_numeric_and_unreadable_strings(self):
        # Existing conversion: a numeric string is read as m/min without * 60.
        for empty, laden, expected_empty, expected_laden in (
            ("90", "abc", 90.0, 0.0),
            ("abc", "90", 0.0, 90.0),
        ):
            with self.subTest(empty=empty, laden=laden):
                self.assert_published(
                    empty=empty, laden=laden,
                    expected_empty=expected_empty, expected_laden=expected_laden,
                )
