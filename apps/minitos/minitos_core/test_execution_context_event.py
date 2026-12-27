"""Tests for the shared epoch event scms.site.execution-context.v1 (D-152 / S1b)."""
from unittest import mock

from django.test import TestCase

from minitos_core.models import (
    SiteConfigurationSnapshot,
    Che,
    EquipmentType,
    IntegrationOutbox,
    LayoutVersion,
    StorageGrid,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.services.reset_epoch import current_epoch
from minitos_core.services.site_sync import (
    EXECUTION_CONTEXT_SCHEMA,
    publish_site_configuration,
)


class ExecutionContextEventTests(TestCase):
    def test_publish_emits_retained_execution_context_event_with_epoch_and_layout(self):
        reset_scenario("import_v1", containers=1, reset_epoch="20261227T180000Z-test01")
        self.assertEqual(current_epoch(), "20261227T180000Z-test01")

        row = IntegrationOutbox.objects.get(schema=EXECUTION_CONTEXT_SCHEMA)
        self.assertTrue(row.retain)
        self.assertTrue(row.topic.endswith("/tos/execution-context"))
        self.assertEqual(row.payload["schema"], EXECUTION_CONTEXT_SCHEMA)
        self.assertEqual(row.payload["reset_epoch"], "20261227T180000Z-test01")
        self.assertIn("occurred_at", row.payload)

        data = row.payload["data"]
        self.assertEqual(data["configuration_revision"], 1)
        self.assertTrue(data["snapshot_checksum"])
        grids = {g["code"]: g for g in data["storage_grids"]}
        self.assertIn("BLOCK01", grids)
        self.assertEqual(grids["BLOCK01"]["max_block_tier"], 3)
        self.assertEqual(grids["BLOCK01"]["bay_naming"], StorageGrid.ODD_NUMBERS)
        self.assertEqual(grids["BLOCK01"]["initial_bay"], "1")

        speeds = {r["che_name"]: r for r in data["rtg_lift_speeds"]}
        self.assertIn("RTG01", speeds)
        self.assertEqual(speeds["RTG01"]["lift_empty_m_per_min"], 0.0)
        self.assertEqual(speeds["RTG01"]["lift_laden_m_per_min"], 0.0)
        # #216 seeds a real vessel_profiles section; the event carries it through.
        snapshot = SiteConfigurationSnapshot.objects.get(revision=data["configuration_revision"])
        self.assertEqual(data["vessel_profiles"], snapshot.payload["vessel_profiles"])
        self.assertTrue(data["vessel_profiles"])

    def test_seeded_import_v1_context_carries_the_real_snapshot_vessel_profiles(self):
        reset_scenario("import_v1", containers=1, reset_epoch="20261227T210000Z-vp0001")
        row = IntegrationOutbox.objects.get(schema=EXECUTION_CONTEXT_SCHEMA)
        data = row.payload["data"]
        snapshot = SiteConfigurationSnapshot.objects.get(
            revision=data["configuration_revision"],
            checksum=data["snapshot_checksum"],
        )
        real = snapshot.payload.get("vessel_profiles")
        self.assertIsInstance(real, dict)
        self.assertTrue(real, "seeded snapshot vessel_profiles should be non-empty")
        self.assertTrue(real.get("vessels"))
        self.assertTrue(real.get("visits"))
        self.assertEqual(data["vessel_profiles"], real)
        self.assertEqual(data["snapshot_checksum"], snapshot.checksum)

    def test_publish_records_configured_rtg_lift_speeds_and_carries_vessel_profiles_when_present(self):
        reset_scenario("import_v1", containers=1, reset_epoch="20261227T180500Z-test02")
        rtg = Che.objects.filter(equipment_type__equipment_type=EquipmentType.RTG).first()
        self.assertIsNotNone(rtg)
        rtg.equipment_type.lifting_speed_empty_m_per_min = 90.0
        rtg.equipment_type.lifting_speed_full_load_m_per_min = 45.0
        rtg.equipment_type.save()

        layout = LayoutVersion.objects.order_by("-pk").first()
        fake_vp = {"quay": {"height_m": 15.0}, "vessels": [], "visits": []}

        from minitos_core.services import site_sync

        real_build = site_sync.build_execution_snapshot

        def _build_with_vp(site, lv, rev):
            snap = real_build(site, lv, rev)
            snap["vessel_profiles"] = fake_vp
            return snap

        with mock.patch.object(site_sync, "build_execution_snapshot", side_effect=_build_with_vp):
            publish_site_configuration(layout)

        latest = IntegrationOutbox.objects.filter(schema=EXECUTION_CONTEXT_SCHEMA).order_by("-created_at", "-pk").first()
        self.assertIsNotNone(latest)
        self.assertTrue(latest.retain)
        data = latest.payload["data"]
        self.assertEqual(data["configuration_revision"], 2)
        speeds = {r["che_name"]: r for r in data["rtg_lift_speeds"]}
        self.assertEqual(speeds[rtg.name]["lift_empty_m_per_min"], 90.0)
        self.assertEqual(speeds[rtg.name]["lift_laden_m_per_min"], 45.0)
        self.assertEqual(data["vessel_profiles"], fake_vp)
