"""S6: MiniTOS accepts and ignores the optional leg_started qc_geometry."""

from django.test import override_settings

from minitos_core.models import IntegrationInbox, Order
from minitos_core.services import apply_execution_message
from minitos_core.test_contract_execution_events import (
    REPO_ROOT,
    GoldenExecutionEventConsumerTests,
    load_golden,
)
from minitos_core.test_contract_skip_events import check_execution_schema, load_json


REAL = {
    "source": "vessel_slot",
    "configuration_revision": 1,
    "vessel_slot": {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"},
    "pick_height_m": 16.59,
    "trolley_offset_m": 40.85,
    "below_deck": False,
    "coaming_top_m": 14.0,
    "neighbour_top_m": 32.13,
    "obstacle_height_m": 32.13,
    "lift_empty_m_per_min": 0.0,
    "lift_laden_m_per_min": 0.0,
    "bay_size": "20ft",
    "bay_offset_m": 99.975,
    "bow_direction": {"along_axis": "decreasing_chainage", "heading_deg": 270.0, "compass": "west"},
    "flags": [],
}
FALLBACK = dict(
    REAL,
    source="fallback",
    pick_height_m=18.1,
    trolley_offset_m=45.0,
    below_deck=None,
    coaming_top_m=None,
    neighbour_top_m=None,
    obstacle_height_m=18.1,
    flags=["invalid_command_metrics"],
)


@override_settings(MES_API_TOKEN='test-mes-token')
class QcGeometryConsumerTests(GoldenExecutionEventConsumerTests):
    def apply_with(self, geometry):
        import json

        schema_path = REPO_ROOT / 'contracts' / 'schemas' / 'scms.execution.event.v1.schema.json'
        schema = load_json(schema_path)
        golden = load_golden()
        added = 0
        for name, document in golden:
            topic, raw = self.rebind(document)
            payload = json.loads(raw)
            if payload['data']['event'] == 'leg_started':
                payload['data']['qc_geometry'] = geometry
                added += 1
                self.assertEqual(check_execution_schema(payload, schema), [])
            try:
                apply_execution_message(topic, json.dumps(payload, separators=(',', ':')))
            except Exception as exc:
                self.fail(f'{name} rejected by apply_execution_message: {exc}')
        self.assertEqual(added, 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.COMPLETE)
        self.assertEqual(
            IntegrationInbox.objects.filter(
                source='terminal-oes', status=IntegrationInbox.PROCESSED,
            ).count(),
            len(golden),
        )

    def test_real_qc_geometry_is_accepted(self):
        self.apply_with(REAL)
        schema = load_json(REPO_ROOT / 'contracts' / 'schemas' / 'scms.execution.event.v1.schema.json')
        qc_schema = schema['properties']['data']['properties']['qc_geometry']
        self.assertNotEqual(check_execution_schema(dict(REAL, pick_height_m='16.59'), qc_schema), [])
        self.assertNotEqual(check_execution_schema(dict(REAL, below_deck=False, lift_empty_m_per_min=True), qc_schema), [])
        self.assertNotEqual(check_execution_schema(dict(REAL, coaming_top_m=[]), qc_schema), [])

    def test_fallback_qc_geometry_is_accepted(self):
        self.apply_with(FALLBACK)


# The inherited tests run in their own modules; run only the S6 consumer tests here.
for _name in dir(GoldenExecutionEventConsumerTests):
    if _name.startswith('test') and _name not in QcGeometryConsumerTests.__dict__:
        setattr(QcGeometryConsumerTests, _name, None)


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromTestCase(QcGeometryConsumerTests)
