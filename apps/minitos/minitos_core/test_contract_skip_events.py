"""D-056 CT-1: schema and golden tests for skip-step and Discharged additions.

MiniTOS does not yet apply ``step_skipped`` or emit the Discharged milestone
(BE-2 / BL-37b). This module only validates fixtures against the schemas and
must not feed skip goldens to ``apply_execution_message``.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from django.test import SimpleTestCase

from minitos_core.test_contract_status_events import (
    SCHEMA_PATH as VISIT_SCHEMA_PATH,
    SUPPORTED_KEYWORDS,
    check_schema as check_visit_schema,
    keywords,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS_DIR = REPO_ROOT / 'contracts'
EXECUTION_SCHEMA_PATH = CONTRACTS_DIR / 'schemas' / 'scms.execution.event.v1.schema.json'
SKIP_DIR = CONTRACTS_DIR / 'golden' / 'scms.execution.event.v1' / 'skip'
VISIT_GOLDEN = CONTRACTS_DIR / 'golden' / 'scms.visit.status_changed.v1' / '01_discharged_synthetic.json'
SPARKPLUG_PATH = CONTRACTS_DIR / 'sparkplug' / 'tcl-002.5-skip.json'
KEPT_0024 = [
    CONTRACTS_DIR / 'golden' / 'scms.execution.event.v1' / 'handoff' / '03_handoff_exception_simulator_failure.json',
    CONTRACTS_DIR / 'golden' / 'scms.execution.event.v1' / 'failure' / '05_leg_exception_simulator_failure.json',
]

SKIPPED_STEP = [
    'tt_drive_to_source',
    'qc_cycle',
    'rtg_positioning',
    'tt_drive_to_destination',
    'rtg_drop',
]
SKIP_WAIT = ['W1', 'W2', 'W3', 'W4', 'STALL']


TYPES = {
    'object': dict, 'string': str, 'integer': int, 'array': list,
    'boolean': bool, 'null': type(None), 'number': (int, float),
}


def load_json(path):
    return json.loads(Path(path).read_text())


def check_execution_schema(instance, schema, path='$'):
    """Stdlib subset used by the execution schema, including items and format."""
    errors = []
    expected = schema.get('type')
    if expected:
        allowed = expected if isinstance(expected, list) else [expected]
        if not any(
            isinstance(instance, TYPES[name]) and not (name in ('integer', 'number') and isinstance(instance, bool))
            for name in allowed
        ):
            return [f'{path}: expected {expected}, got {type(instance).__name__}']
    if 'const' in schema and instance != schema['const']:
        errors.append(f'{path}: expected const {schema["const"]!r}, got {instance!r}')
    if 'enum' in schema and instance not in schema['enum']:
        errors.append(f'{path}: {instance!r} not in enum')
    if schema.get('format') == 'uuid' and isinstance(instance, str):
        try:
            uuid.UUID(instance)
        except ValueError:
            errors.append(f'{path}: {instance!r} is not a uuid')
    if isinstance(instance, list) and 'items' in schema:
        for index, item in enumerate(instance):
            errors.extend(check_execution_schema(item, schema['items'], f'{path}[{index}]'))
    if isinstance(instance, dict):
        for key in schema.get('required', []):
            if key not in instance:
                errors.append(f"{path}: missing required property '{key}'")
        for key, child in schema.get('properties', {}).items():
            if key in instance:
                errors.extend(check_execution_schema(instance[key], child, f'{path}.{key}'))
    for branch in schema.get('allOf', []):
        if 'if' in branch:
            if not check_execution_schema(instance, branch['if'], path) and 'then' in branch:
                errors.extend(check_execution_schema(instance, branch['then'], path))
        else:
            errors.extend(check_execution_schema(instance, branch, path))
    return errors


class SkipContractSchemaTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not EXECUTION_SCHEMA_PATH.exists() or not VISIT_SCHEMA_PATH.exists():
            raise AssertionError('contract schemas are missing from this checkout')
        cls.execution_schema = load_json(EXECUTION_SCHEMA_PATH)
        cls.visit_schema = load_json(VISIT_SCHEMA_PATH)
        cls.spark = load_json(SPARKPLUG_PATH)

    def test_visit_schema_still_uses_only_supported_keywords(self):
        self.assertTrue(keywords(self.visit_schema) <= SUPPORTED_KEYWORDS)

    def test_old_and_new_execution_goldens_validate(self):
        for path in KEPT_0024:
            self.assertTrue(path.exists(), f'002.4 golden missing (must stay until BE-4): {path}')
            self.assertEqual(check_execution_schema(load_json(path)['payload'], self.execution_schema), [])
        files = sorted(SKIP_DIR.glob('*.json'))
        self.assertEqual(
            [path.name for path in files],
            [
                '01_step_skipped_wait_w1.json',
                '02_step_skipped_stall_qc_cycle.json',
                '03_container_transferred_synthetic.json',
                '04_container_dropped_synthetic.json',
            ],
        )
        for path in files:
            errors = check_execution_schema(load_json(path)['payload'], self.execution_schema)
            self.assertEqual(errors, [], f'{path}: {errors}')

    def test_discharged_synthetic_golden_validates(self):
        payload = load_json(VISIT_GOLDEN)['payload']
        errors = check_visit_schema(payload, self.visit_schema)
        self.assertEqual(errors, [], errors)
        data = payload['data']
        self.assertEqual(data['milestone'], 'Discharged')
        self.assertEqual(data['from_status'], 'OnEquipment')
        self.assertEqual(data['to_status'], 'OnEquipment')
        self.assertTrue(data['synthetic'])
        uuid.UUID(data['skip_id'])
        self.assertIsInstance(data['discharged_at_ms'], int)
        self.assertEqual(
            load_json(VISIT_GOLDEN)['topic'],
            'scms/v2/enterprise-a/site-a/tos/container-visits/101/status-changed',
        )

    def test_discharged_is_a_milestone_not_a_new_status(self):
        container_branch = next(
            branch['then']['properties']
            for branch in self.visit_schema['properties']['data']['allOf']
            if branch.get('if', {}).get('properties', {}).get('entity_type', {}).get('const') == 'container_visit'
        )
        self.assertNotIn('Discharged', container_branch['to_status']['enum'])
        self.assertIn('OnEquipment', container_branch['to_status']['enum'])
        self.assertEqual(self.visit_schema['properties']['data']['properties']['milestone']['enum'], ['Discharged'])

    def test_schema_rejects_qc_hold_and_a_discharged_status_change(self):
        payload = load_json(SKIP_DIR / '01_step_skipped_wait_w1.json')['payload']
        bad = json.loads(json.dumps(payload))
        bad['data']['skipped_step'] = 'qc_hold'
        errors = check_execution_schema(bad, self.execution_schema)
        self.assertTrue(any('qc_hold' in error for error in errors), errors)

        discharged = json.loads(json.dumps(load_json(VISIT_GOLDEN)['payload']))
        discharged['data']['to_status'] = 'AtYard'
        errors = check_visit_schema(discharged, self.visit_schema)
        self.assertTrue(errors, 'Discharged must keep to_status OnEquipment')

        missing = json.loads(json.dumps(payload))
        missing['data'].pop('stuck_since_ms')
        missing['data'].pop('affected_che_ids')
        errors = check_execution_schema(missing, self.execution_schema)
        self.assertTrue(any('stuck_since_ms' in error for error in errors), errors)
        self.assertTrue(any('affected_che_ids' in error for error in errors), errors)

    def test_closed_lists_and_skip_wait_are_not_part_of_skip_id(self):
        props = self.execution_schema['properties']['data']['properties']
        self.assertEqual(props['skipped_step']['enum'], SKIPPED_STEP)
        self.assertEqual(props['wait']['enum'], SKIP_WAIT)
        self.assertNotIn('qc_hold', SKIPPED_STEP)
        formula = self.spark['skip_only_result_metrics'][5]['formula']
        self.assertEqual(formula, "uuid5(Session/Id, HandoffId + ':' + SkippedStep)")
        self.assertNotIn('SkipWait', formula)
        self.assertIn('not part of', self.spark['skip_only_result_metrics'][3]['notes'])
        nbirth = {row['name']: row for row in self.spark['nbirth_metrics']}
        self.assertEqual(nbirth['Sim/FaultInject']['type'], 'String')
        self.assertEqual(nbirth['Sim/FaultInject']['unset'], '')
        self.assertIn('sorted by CHE name', nbirth['Sim/FaultInject']['canonical'])

    def test_step_skipped_is_on_the_event_enum(self):
        self.assertIn(
            'step_skipped',
            self.execution_schema['properties']['data']['properties']['event']['enum'],
        )
