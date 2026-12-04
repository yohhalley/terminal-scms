"""D-056 BE-2 + BL-37b: MiniTOS applies simulator skips and the Discharged milestone.

Design note v0.3 (signed off): section 2.1 (results per wait), 2.4 (what every
skip records), 2.6 (F2 fields), 3.3 (event shapes), task rows BE-2 and BL-37b;
wt-notes BL-37b-prep (TL answers, 20 Nov). Events are fed through the real
consumer (``apply_execution_message`` / ``apply_execution_event``) with the
``data`` shapes OES BE-1 (#97) publishes.
"""

import json
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import TransactionTestCase

from minitos_core.models import (
    Che,
    ContainerOwner,
    ContainerUnit,
    ContainerVisit,
    EquipmentType,
    ExceptionReason,
    ExecutionSkip,
    IntegrationInbox,
    IntegrationOutbox,
    ISOType,
    LayoutAsset,
    Order,
    OrderLeg,
    OrderRoutePlan,
    Position,
    StorageGrid,
    WorkQueue,
)
from minitos_core.services import apply_execution_message, sync_yard_grid
from minitos_core.services.order_execution import (
    apply_execution_event,
    relocate_container_after_exception,
)
from minitos_core.services.site_sync import ensure_site_for_location
from minitos_core.services.status_events import SCHEMA as STATUS_SCHEMA
from minitos_core.test_contract_status_events import SCHEMA_PATH, check_schema
from minitos_core.test_yard_grid import LayoutTestCase

GOLDEN_SKIP_DIR = (
    Path(__file__).resolve().parents[3] / 'contracts' / 'golden' / 'scms.execution.event.v1' / 'skip'
)
EXECUTION_TOPIC = 'scms/v2/test/site/oes/orders/1/execution'
SIM_EPOCH_MS = 1_790_000_000_000  # an OES Event/TimeMs value (sim ms)


def sim_time(ms):
    return datetime.fromtimestamp(ms / 1000, tz=dt_timezone.utc)


class SkipFixture(LayoutTestCase):
    """An import on the vessel: QC01 -> TT01 -> RTG01 into a reserved slot of BLOCK02."""

    def setUp(self):
        super().setUp()
        self.site, _ = ensure_site_for_location(self.location, emit_event=False)
        self.exception_block = self.create_grid(name='BLOCK01')
        sync_yard_grid(self.exception_block)
        self.block = self.create_grid_with_code('A02', name='BLOCK02', initial_bay='E')
        sync_yard_grid(self.block)
        self.planned = Position.objects.get(
            pile__storage_grid=self.block, pile__bay=1, pile__row=1, tier=1,
        )
        self.planned.is_reserved = True
        self.planned.save(update_fields=['is_reserved'])
        iso_type = ISOType.objects.create(iso_type='22G1')
        owner = ContainerOwner.objects.create(name='Line', code='LINE', is_shippingline=True)
        self.unit = ContainerUnit.objects.create(
            container_number='QZXU1234568', iso_type=iso_type, owner=owner,
        )
        self.visit = ContainerVisit.objects.create(
            location=self.location, container_number=self.unit,
            category=ContainerVisit.IMPORT, status=ContainerVisit.ON_VESSEL,
        )
        self.queue = WorkQueue.objects.create(
            name='QC01-WQ', location=self.location, is_active=True,
        )
        self.order = Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.IN_PROGRESS, priority=10,
            container_number=self.visit, work_queue=self.queue,
            to_position=self.planned.operational_position,
        )
        plan = OrderRoutePlan.objects.create(
            order=self.order, layout_version=self.layout, version=1,
            status=OrderRoutePlan.ACTIVE,
        )
        self.qc = self.make_che('QC01', EquipmentType.STS, 'STS')
        self.tt = self.make_che('TT01', EquipmentType.TT, 'TT')
        self.rtg = self.make_che('RTG01', EquipmentType.RTG, 'RTG')
        self.legs = [
            OrderLeg.objects.create(
                order=self.order, route_plan=plan, sequence=seq, leg_kind=OrderLeg.HANDLE,
                che=che, status=OrderLeg.WORKING,
            )
            for seq, che in ((1, self.qc), (2, self.tt), (3, self.rtg))
        ]
        self.h1 = uuid.uuid4()
        self.h2 = uuid.uuid4()

    def create_grid_with_code(self, code, **overrides):
        source = self.exception_block.layout_asset
        asset = LayoutAsset.objects.create(
            layout_version=self.layout, code=code, name=overrides['name'],
            asset_kind=LayoutAsset.YARD_BLOCK, geometry=source.geometry,
        )
        values = {
            'max_bays': 2, 'max_rows': 2, 'max_tier': 2, 'latitude': 40, 'longitude': -3,
            'bay_use_heading_axis': True, 'bay_naming': StorageGrid.LETTERS,
            'initial_bay': 'C', **overrides,
        }
        return StorageGrid.objects.create(layout_asset=asset, **values)

    def make_che(self, name, kind, type_name):
        equipment_type, _ = EquipmentType.objects.get_or_create(
            name=type_name, defaults={'equipment_type': kind},
        )
        return Che.objects.create(
            name=name, equipment_type=equipment_type, location=self.location,
            powered_on=True, is_available=False, is_dispatched=True, latitude=40, longitude=-3,
        )

    # --- message helpers -------------------------------------------------

    def message(self, event, *, ms, event_id=None, **data):
        """Feed one scms.execution.event.v1 through the real MQTT consumer."""
        data = {
            'event': event, 'order_id': self.order.pk,
            'occurred_at': sim_time(ms).isoformat(),
            'container_visit_id': self.visit.pk, 'container_number': 'QZXU1234568',
            **data,
        }
        payload = {
            'schema': 'scms.execution.event.v1',
            'event_id': str(event_id or uuid.uuid4()),
            'terminal': {'id': self.location.pk},
            'correlation_id': 'skip-test',
            'data': data,
        }
        apply_execution_message(EXECUTION_TOPIC, json.dumps(payload))
        return payload

    def pickup(self, ms=SIM_EPOCH_MS):
        return self.message(
            'container_picked_up', ms=ms, che_id=self.qc.pk, leg_id=self.legs[0].pk,
            source='VESSEL',
        )

    def transfer(self, giver, receiver, *, ms, handoff_id, skip_id=None, leg=None, **extra):
        data = {
            'che_id': receiver.pk, 'from_che_id': giver.pk, 'to_che_id': receiver.pk,
            'handoff_id': str(handoff_id),
        }
        if leg is not None:
            data['leg_id'] = leg.pk
        if skip_id is not None:
            data.update({'synthetic': True, 'skip_id': str(skip_id)})
        data.update(extra)
        return self.message('container_transferred', ms=ms, **data)

    def step_skipped(self, *, ms, skip_id, wait='W1', skipped_step='tt_drive_to_source',
                     leg=None, che=None, giver=None, receiver=None, handoff_id=None,
                     detail='no TT within 300 s', stuck_since_ms=None, affected=None,
                     event_id=None):
        leg = leg or self.legs[1]
        che = che or self.tt
        giver = giver or self.qc
        receiver = receiver or self.tt
        return self.message(
            'step_skipped', ms=ms, event_id=event_id,
            leg_id=leg.pk, che_id=che.pk,
            reason='SIMULATOR_FAILURE', detail=detail, wait=wait,
            skipped_step=skipped_step, skip_id=str(skip_id),
            handoff_id=str(handoff_id or self.h1),
            from_che_id=giver.pk, to_che_id=receiver.pk,
            from_che_name=giver.name, to_che_name=receiver.name,
            stuck_since_ms=ms - 300_000 if stuck_since_ms is None else stuck_since_ms,
            affected_che_ids=affected or [che.pk, giver.pk],
        )

    def drop(self, *, ms, skip_id=None, event_id=None):
        data = {
            'che_id': self.rtg.pk, 'leg_id': self.legs[2].pk, 'position_id': self.planned.pk,
        }
        if skip_id is not None:
            data.update({'synthetic': True, 'skip_id': str(skip_id)})
        return self.message('container_dropped', ms=ms, event_id=event_id, **data)

    def leg_completed(self, index, *, ms, skip_id=None):
        leg = self.legs[index]
        data = {'che_id': leg.che_id, 'leg_id': leg.pk}
        if skip_id is not None:
            data.update({'synthetic': True, 'skip_id': str(skip_id)})
        return self.message('leg_completed', ms=ms, **data)

    # --- outbox helpers --------------------------------------------------

    def discharged_events(self):
        return [
            row.payload for row in IntegrationOutbox.objects.filter(schema=STATUS_SCHEMA)
            .order_by('created_at', 'pk')
            if row.payload['data'].get('milestone') == 'Discharged'
        ]

    def visit_events(self):
        return [
            row.payload for row in IntegrationOutbox.objects.filter(
                schema=STATUS_SCHEMA, payload__aggregate__id=self.visit.pk,
                payload__aggregate__type='container_visit',
            ).order_by('created_at', 'pk')
        ]


class DischargedMilestoneTests(SkipFixture):
    """BL-37b / D-057: Discharged at the QC-to-TT landing, once, in sim time."""

    def test_real_qc_to_tt_landing_emits_one_discharged_and_keeps_on_equipment(self):
        self.pickup(SIM_EPOCH_MS)
        landing_ms = SIM_EPOCH_MS + 95_000
        self.transfer(self.qc, self.tt, ms=landing_ms, handoff_id=self.h1, leg=self.legs[1])
        self.visit.refresh_from_db()
        self.unit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.ON_EQUIPMENT)
        self.assertEqual(self.visit.current_che, self.tt)
        self.assertEqual(self.visit.discharged_at, sim_time(landing_ms))
        self.assertTrue(self.unit.is_in_terminal)  # D-033 custody at the landing
        self.assertIsNone(self.visit.dwell_started_at)  # D-074 E24: dwell starts at the drop
        events = self.discharged_events()
        self.assertEqual(len(events), 1)
        data = events[0]['data']
        self.assertEqual(data['from_status'], 'OnEquipment')
        self.assertEqual(data['to_status'], 'OnEquipment')
        self.assertEqual(data['discharged_at_ms'], landing_ms)
        self.assertEqual(data['entity_id'], self.visit.pk)
        self.assertEqual(data['source'], 'oes.execution')
        self.assertNotIn('synthetic', data)
        self.assertNotIn('skip_id', data)
        # The milestone is an event of the aggregate: revision strictly increases.
        revisions = [event['aggregate']['revision'] for event in self.visit_events()]
        self.assertEqual(revisions, sorted(set(revisions)))
        self.assertEqual(self.visit.status_revision, revisions[-1])

    def test_replay_and_tt_to_rtg_transfer_do_not_emit_or_move_discharged_at(self):
        self.pickup(SIM_EPOCH_MS)
        landing_ms = SIM_EPOCH_MS + 95_000
        first = self.transfer(self.qc, self.tt, ms=landing_ms, handoff_id=self.h1)
        # Same event id (inbox dedupe) and a fresh id for the same landing.
        apply_execution_message(EXECUTION_TOPIC, json.dumps(first))
        self.transfer(self.qc, self.tt, ms=landing_ms + 5_000, handoff_id=self.h1)
        self.transfer(self.tt, self.rtg, ms=landing_ms + 200_000, handoff_id=self.h2)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.current_che, self.rtg)
        self.assertEqual(self.visit.discharged_at, sim_time(landing_ms))
        self.assertEqual(len(self.discharged_events()), 1)

    def test_second_qc_to_tt_transfer_does_not_move_discharged_at(self):
        """m-1: discharged_at is set once. QC→TT→QC→TT must not emit a second Discharged
        or move the stamp (mutation of the ``discharged_at is None`` guard)."""
        self.pickup(SIM_EPOCH_MS)
        landing_ms = SIM_EPOCH_MS + 95_000
        later_ms = landing_ms + 200_000
        self.transfer(self.qc, self.tt, ms=landing_ms, handoff_id=self.h1)
        self.transfer(self.tt, self.qc, ms=landing_ms + 10_000, handoff_id=uuid.uuid4())
        self.transfer(self.qc, self.tt, ms=later_ms, handoff_id=uuid.uuid4())
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.current_che, self.tt)
        self.assertEqual(self.visit.status, ContainerVisit.ON_EQUIPMENT)
        self.assertEqual(self.visit.discharged_at, sim_time(landing_ms))
        events = self.discharged_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['data']['discharged_at_ms'], landing_ms)

    def test_status_order_preadvised_on_equipment_discharged_at_yard(self):
        """BL-37c order: OnEquipment(QC) -> Discharged -> AtYard, revisions increasing."""
        self.pickup(SIM_EPOCH_MS)
        self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 90_000, handoff_id=self.h1)
        self.transfer(self.tt, self.rtg, ms=SIM_EPOCH_MS + 300_000, handoff_id=self.h2)
        drop_ms = SIM_EPOCH_MS + 360_000
        self.drop(ms=drop_ms)
        sequence = [
            (event['data'].get('milestone') or event['data']['to_status'])
            for event in self.visit_events()
        ]
        self.assertEqual(sequence[-3:], ['OnEquipment', 'Discharged', 'AtYard'])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.dwell_started_at, sim_time(drop_ms))

    def test_ac38c_relocation_sets_time_in_and_emits_no_discharged(self):
        """AC3.8c kept: a no-show relocation never reaches a TT, so no Discharged."""
        self.pickup(SIM_EPOCH_MS)
        relocation_ms = SIM_EPOCH_MS + 300_000
        self.message(
            'handoff_exception', ms=relocation_ms, leg_id=self.legs[0].pk, che_id=self.qc.pk,
            reason='SIMULATOR_FAILURE', detail='no TT within 300 s',
            from_che_id=self.qc.pk, to_che_id=self.tt.pk,
        )
        self.visit.refresh_from_db()
        self.unit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.AT_YARD)
        self.assertTrue(self.unit.is_in_terminal)
        self.assertIsNone(self.visit.discharged_at)
        self.assertEqual(self.visit.dwell_started_at, sim_time(relocation_ms))
        self.assertEqual(self.visit.exception_source, ContainerVisit.EXCEPTION_SOURCE_RELOCATION)
        self.assertEqual(self.discharged_events(), [])

    def test_discharged_payload_matches_the_visit_schema(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=skip_id)
        self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 400_000, handoff_id=self.h1,
                      skip_id=skip_id)
        if not SCHEMA_PATH.exists():
            if os.environ.get('SCMS_CONTRACT_STRICT'):
                raise AssertionError(f'{SCHEMA_PATH} is missing (strict mode)')
            self.skipTest(f'{SCHEMA_PATH} is not available (app-only Docker image)')
        schema = json.loads(SCHEMA_PATH.read_text())
        # #92 (CT-1) is on main: Discharged fields are required, not optional to skip.
        self.assertIn(
            'milestone', schema['properties']['data']['properties'],
            'visit schema is missing data.milestone (CT-1 / #92)',
        )
        events = self.discharged_events()
        self.assertEqual(len(events), 1)
        for event in self.visit_events():
            self.assertEqual(check_schema(event, schema), [], event)


class StepSkippedTests(SkipFixture):
    """D-056 BE-2: step_skipped is stored once per SkipId and flags visit and order."""

    def test_step_skipped_is_stored_with_f2_fields_and_flags(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        skip_ms = SIM_EPOCH_MS + 400_000
        payload = self.step_skipped(
            ms=skip_ms, skip_id=skip_id, stuck_since_ms=SIM_EPOCH_MS + 100_000,
            affected=[self.qc.pk, self.tt.pk, self.qc.pk],
        )
        skip = ExecutionSkip.objects.get()
        self.assertEqual(skip.skip_id, skip_id)
        self.assertEqual(str(skip.event_id), payload['event_id'])
        self.assertEqual(skip.order, self.order)
        self.assertEqual(skip.container_visit, self.visit)
        self.assertEqual(skip.container_number, 'QZXU1234568')
        self.assertEqual(skip.order_leg, self.legs[1])
        self.assertEqual(skip.che, self.tt)
        self.assertEqual(skip.from_che, self.qc)
        self.assertEqual(skip.to_che, self.tt)
        self.assertEqual(skip.handoff_id, self.h1)
        self.assertEqual(skip.reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(skip.detail, 'no TT within 300 s')
        self.assertEqual(skip.wait, 'W1')
        self.assertEqual(skip.skipped_step, 'tt_drive_to_source')
        self.assertEqual(skip.stuck_since_ms, SIM_EPOCH_MS + 100_000)
        self.assertEqual(skip.affected_che_ids, [self.qc.pk, self.tt.pk])
        self.assertEqual(skip.occurred_at, sim_time(skip_ms))
        self.visit.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.visit.exception_reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(self.visit.exception_source, ContainerVisit.EXCEPTION_SOURCE_SKIP)
        self.assertEqual(self.visit.exception_detail, 'no TT within 300 s')
        self.assertTrue(self.order.skipped_by_simulator)
        # Nothing moves on step_skipped alone: no relocation, box still on the QC.
        self.assertEqual(self.visit.current_che, self.qc)
        self.assertFalse(Position.objects.filter(container_visit=self.visit).exists())
        self.assertEqual(self.order.status, Order.IN_PROGRESS)

    def test_replay_same_event_or_same_skip_id_is_a_no_op(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        payload = self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=skip_id)
        outbox_before = IntegrationOutbox.objects.count()
        apply_execution_message(EXECUTION_TOPIC, json.dumps(payload))
        self.step_skipped(ms=SIM_EPOCH_MS + 401_000, skip_id=skip_id)
        self.assertEqual(ExecutionSkip.objects.count(), 1)
        self.assertEqual(IntegrationOutbox.objects.count(), outbox_before)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.exception_detail, 'no TT within 300 s')
        self.assertEqual(
            IntegrationInbox.objects.filter(status=IntegrationInbox.PROCESSED).count(), 3,
        )

    def test_two_skips_on_one_box_append_the_detail(self):
        """BE N12: W1 then W3; reason stays, detail appends "; <detail>" (200 max)."""
        self.pickup(SIM_EPOCH_MS)
        self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=uuid.uuid4())
        self.step_skipped(
            ms=SIM_EPOCH_MS + 900_000, skip_id=uuid.uuid4(), wait='W3',
            skipped_step='rtg_positioning', leg=self.legs[2], che=self.rtg,
            giver=self.tt, receiver=self.rtg, handoff_id=self.h2,
            detail='no RTG within 300 s',
        )
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.exception_reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(
            self.visit.exception_detail, 'no TT within 300 s; no RTG within 300 s',
        )
        self.assertEqual(ExecutionSkip.objects.count(), 2)
        self.step_skipped(ms=SIM_EPOCH_MS + 990_000, skip_id=uuid.uuid4(), detail='x' * 300)
        self.visit.refresh_from_db()
        self.assertEqual(len(self.visit.exception_detail), 200)

    def test_invalid_step_skipped_fails_the_inbox_row(self):
        self.pickup(SIM_EPOCH_MS)
        cases = (
            ({'skip_id': ''}, 'skip_id_required'),
            ({'skip_id': 'nope'}, 'skip_id_invalid'),
            ({'wait': 'W9'}, 'wait_unknown'),
            ({'skipped_step': 'qc_hold'}, 'skipped_step_unknown'),
            ({'reason': 'NO_TT_TIMEOUT'}, 'reason_unknown'),
            ({'stuck_since_ms': None}, 'stuck_since_ms_invalid'),
            ({'stuck_since_ms': '12'}, 'stuck_since_ms_invalid'),
            ({'affected_che_ids': []}, 'affected_che_ids_invalid'),
            ({'affected_che_ids': ['1']}, 'affected_che_ids_invalid'),
            ({'from_che_id': 999999}, 'che_unknown'),
        )
        base = {
            'leg_id': self.legs[1].pk, 'che_id': self.tt.pk, 'reason': 'SIMULATOR_FAILURE',
            'detail': 'no TT within 300 s', 'wait': 'W1', 'skipped_step': 'tt_drive_to_source',
            'handoff_id': str(self.h1), 'from_che_id': self.qc.pk, 'to_che_id': self.tt.pk,
            'stuck_since_ms': SIM_EPOCH_MS, 'affected_che_ids': [self.tt.pk, self.qc.pk],
        }
        for override, code in cases:
            with self.subTest(code=code, override=override):
                data = {**base, 'skip_id': str(uuid.uuid4()), **override}
                event_id = uuid.uuid4()
                with self.assertRaises(ValidationError) as caught:
                    self.message('step_skipped', ms=SIM_EPOCH_MS + 1, event_id=event_id, **data)
                self.assertEqual(caught.exception.code, code)
                inbox = IntegrationInbox.objects.get(event_id=event_id)
                self.assertEqual(inbox.status, IntegrationInbox.FAILED)
        self.assertEqual(ExecutionSkip.objects.count(), 0)
        self.order.refresh_from_db()
        self.assertFalse(self.order.skipped_by_simulator)

    def test_skip_id_of_another_order_is_refused(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=skip_id)
        other = Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.IN_PROGRESS, priority=10,
            work_queue=self.queue,
        )
        with self.assertRaises(ValidationError) as caught:
            apply_execution_event(
                other.pk, 'step_skipped', occurred_at=sim_time(SIM_EPOCH_MS),
                details={
                    'skip_id': str(skip_id), 'wait': 'W1', 'skipped_step': 'qc_cycle',
                    'stuck_since_ms': 1, 'affected_che_ids': [1],
                },
            )
        self.assertEqual(caught.exception.code, 'skip_id_conflict')


class SyntheticTransferTests(SkipFixture):
    """D-056 BE-2: synthetic container_transferred; QC-giver-only auto-place (C5/C6)."""

    def test_synthetic_h1_emits_synthetic_discharged_at_skip_time(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        skip_ms = SIM_EPOCH_MS + 400_000
        self.step_skipped(ms=skip_ms, skip_id=skip_id)
        self.transfer(self.qc, self.tt, ms=skip_ms, handoff_id=self.h1, skip_id=skip_id,
                      leg=self.legs[1])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.ON_EQUIPMENT)
        self.assertEqual(self.visit.current_che, self.tt)
        self.assertEqual(self.visit.discharged_at, sim_time(skip_ms))
        events = self.discharged_events()
        self.assertEqual(len(events), 1)
        data = events[0]['data']
        self.assertIs(data['synthetic'], True)
        self.assertEqual(data['skip_id'], str(skip_id))
        self.assertEqual(data['discharged_at_ms'], skip_ms)
        # D-063: the planned slot stays reserved and empty after a synthetic H1.
        self.planned.refresh_from_db()
        self.assertTrue(self.planned.is_reserved)
        self.assertIsNone(self.planned.container_visit_id)

    def test_qc_giver_transfer_before_the_pickup_auto_places_and_lands(self):
        """A synthetic QC-giver transfer that overtook the vessel pickup still lands."""
        skip_id = uuid.uuid4()
        skip_ms = SIM_EPOCH_MS + 400_000
        self.transfer(self.qc, self.tt, ms=skip_ms, handoff_id=self.h1, skip_id=skip_id)
        self.visit.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.ON_EQUIPMENT)
        self.assertEqual(self.visit.current_che, self.tt)
        self.assertEqual(self.visit.discharged_at, sim_time(skip_ms))
        self.assertEqual(self.visit.exception_reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(self.visit.exception_source, ContainerVisit.EXCEPTION_SOURCE_SKIP)
        self.assertTrue(self.order.skipped_by_simulator)
        sequence = [
            (event['data'].get('milestone') or event['data']['to_status'])
            for event in self.visit_events()
        ]
        # Auto-place publishes OnVessel -> OnEquipment like a real pickup, then Discharged.
        self.assertEqual(sequence[-2:], ['OnEquipment', 'Discharged'])
        self.assertEqual(self.visit_events()[-2]['data']['from_status'], 'OnVessel')
        # The late real vessel pickup is history, not an error.
        with self.assertLogs('minitos_core.services.order_execution', 'WARNING'):
            self.pickup(SIM_EPOCH_MS + 100_000)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.current_che, self.tt)
        self.assertEqual(len(self.discharged_events()), 1)

    def test_non_qc_giver_with_no_box_fails_loudly(self):
        """H2 transfer before H1: TT giver, box still on the vessel -> ERROR, inbox FAILED."""
        skip_id = uuid.uuid4()
        event_id = uuid.uuid4()
        with self.assertLogs('minitos_core.services.order_execution', 'ERROR'):
            with self.assertRaisesMessage(ValidationError, 'giving CHE'):
                payload = {
                    'che_id': self.rtg.pk, 'from_che_id': self.tt.pk, 'to_che_id': self.rtg.pk,
                    'handoff_id': str(self.h2), 'synthetic': True, 'skip_id': str(skip_id),
                }
                self.message('container_transferred', ms=SIM_EPOCH_MS, event_id=event_id,
                             **payload)
        inbox = IntegrationInbox.objects.get(event_id=event_id)
        self.assertEqual(inbox.status, IntegrationInbox.FAILED)
        self.visit.refresh_from_db()
        self.order.refresh_from_db()
        # Rolled back: no placement from nowhere, no flags.
        self.assertEqual(self.visit.status, ContainerVisit.ON_VESSEL)
        self.assertIsNone(self.visit.current_che)
        self.assertEqual(self.visit.exception_reason, '')
        self.assertFalse(self.order.skipped_by_simulator)
        self.assertEqual(self.discharged_events(), [])

    def test_non_qc_giver_never_auto_places_even_when_box_is_on_another_che(self):
        self.pickup(SIM_EPOCH_MS)
        with self.assertLogs('minitos_core.services.order_execution', 'ERROR'):
            with self.assertRaisesMessage(ValidationError, 'giving CHE'):
                self.transfer(self.tt, self.rtg, ms=SIM_EPOCH_MS + 1, handoff_id=self.h2,
                              skip_id=uuid.uuid4())
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.current_che, self.qc)

    def test_real_transfer_with_box_not_on_giver_is_not_auto_placed(self):
        """Auto-place is a skip rule only; a real out-of-order transfer still fails."""
        with self.assertRaisesMessage(ValidationError, 'giving CHE'):
            self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS, handoff_id=self.h1)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.ON_VESSEL)

    def test_qc_giver_auto_place_refuses_a_box_in_the_yard(self):
        self.planned.container_visit = self.visit
        self.planned.save()
        ContainerVisit.objects.filter(pk=self.visit.pk).update(status=ContainerVisit.AT_YARD)
        with self.assertRaisesMessage(ValidationError, 'in the yard'):
            self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS, handoff_id=self.h1,
                          skip_id=uuid.uuid4())

    def test_synthetic_without_skip_id_is_refused(self):
        self.pickup(SIM_EPOCH_MS)
        with self.assertRaises(ValidationError) as caught:
            self.message(
                'container_transferred', ms=SIM_EPOCH_MS + 1, from_che_id=self.qc.pk,
                to_che_id=self.tt.pk, synthetic=True,
            )
        self.assertEqual(caught.exception.code, 'skip_id_required')

    def test_synthetic_transfer_replay_is_a_no_op(self):
        self.pickup(SIM_EPOCH_MS)
        skip_id = uuid.uuid4()
        first = self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 400_000, handoff_id=self.h1,
                              skip_id=skip_id)
        count = IntegrationOutbox.objects.count()
        apply_execution_message(EXECUTION_TOPIC, json.dumps(first))
        self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 400_000, handoff_id=self.h1,
                      skip_id=skip_id)
        self.assertEqual(IntegrationOutbox.objects.count(), count)
        self.assertEqual(len(self.discharged_events()), 1)


class SyntheticDropTests(SkipFixture):
    """D-056 BE-2: synthetic drop -> planned slot, AtYard, dwell, order done with flag."""

    def run_w1_then_rtg_drop_skip(self):
        self.pickup(SIM_EPOCH_MS)
        w1 = uuid.uuid4()
        w1_ms = SIM_EPOCH_MS + 400_000
        # W1 (design 2.1): step_skipped, QC giver done, TT receiver.
        self.step_skipped(ms=w1_ms, skip_id=w1)
        self.transfer(self.qc, self.tt, ms=w1_ms, handoff_id=self.h1, skip_id=w1,
                      leg=self.legs[1])
        self.leg_completed(0, ms=w1_ms, skip_id=w1)
        # Normal H2, then an rtg_drop stall skip.
        self.transfer(self.tt, self.rtg, ms=w1_ms + 200_000, handoff_id=self.h2,
                      leg=self.legs[2])
        self.leg_completed(1, ms=w1_ms + 200_000)
        drop_skip = uuid.uuid4()
        drop_ms = w1_ms + 900_000
        self.step_skipped(
            ms=drop_ms, skip_id=drop_skip, wait='STALL', skipped_step='rtg_drop',
            leg=self.legs[2], che=self.rtg, giver=self.tt, receiver=self.rtg,
            handoff_id=self.h2, detail='no progress on RTG01 within 600 s',
            affected=[self.rtg.pk],
        )
        drop = self.drop(ms=drop_ms, skip_id=drop_skip)
        done = self.leg_completed(2, ms=drop_ms, skip_id=drop_skip)
        return w1_ms, drop_ms, drop, done

    def test_skipped_job_ends_in_planned_slot_at_yard_flagged_and_complete(self):
        w1_ms, drop_ms, _, _ = self.run_w1_then_rtg_drop_skip()
        self.visit.refresh_from_db()
        self.order.refresh_from_db()
        self.planned.refresh_from_db()
        self.unit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.AT_YARD)
        self.assertIsNone(self.visit.current_che)
        self.assertEqual(self.planned.container_visit, self.visit)
        self.assertTrue(self.planned.is_occupied)
        self.assertTrue(self.planned.is_reserved)  # D-063 / OT-5: not cleared at the drop
        self.assertEqual(self.planned.pile.storage_grid.name, 'BLOCK02')  # no BLOCK01 slot
        self.assertFalse(
            Position.objects.filter(
                pile__storage_grid=self.exception_block, container_visit__isnull=False,
            ).exists()
        )
        self.assertTrue(self.unit.is_in_terminal)
        self.assertEqual(self.visit.discharged_at, sim_time(w1_ms))
        self.assertEqual(self.visit.dwell_started_at, sim_time(drop_ms))
        self.assertEqual(self.visit.exception_reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(self.visit.exception_source, ContainerVisit.EXCEPTION_SOURCE_SKIP)
        self.assertEqual(
            self.visit.exception_detail, 'no TT within 300 s; no progress on RTG01 within 600 s',
        )
        # SME N4: the job counts as done, with a flag; not by exception.
        self.assertEqual(self.order.status, Order.COMPLETE)
        self.assertEqual(self.order.atc, sim_time(drop_ms))
        self.assertTrue(self.order.skipped_by_simulator)
        self.assertEqual(
            set(OrderLeg.objects.filter(order=self.order).values_list('status', flat=True)),
            {OrderLeg.COMPLETE},
        )
        self.assertEqual(ExecutionSkip.objects.filter(order=self.order).count(), 2)
        self.assertEqual(len(self.discharged_events()), 1)
        self.assertEqual(
            Order.objects.filter(
                work_queue=self.queue, status=Order.COMPLETE, skipped_by_simulator=True,
            ).count(), 1,
        )

    def test_replayed_batch_is_a_no_op(self):
        _, _, drop, done = self.run_w1_then_rtg_drop_skip()
        outbox = IntegrationOutbox.objects.count()
        skips = ExecutionSkip.objects.count()
        snapshot = ContainerVisit.objects.values().get(pk=self.visit.pk)
        snapshot.pop('last_updated')
        for payload in (drop, done):
            apply_execution_message(EXECUTION_TOPIC, json.dumps(payload))
        # A redelivery with fresh event ids is also a no-op.
        for payload in (drop, done):
            payload = {**payload, 'event_id': str(uuid.uuid4())}
            apply_execution_message(EXECUTION_TOPIC, json.dumps(payload))
        self.assertEqual(IntegrationOutbox.objects.count(), outbox)
        self.assertEqual(ExecutionSkip.objects.count(), skips)
        after = ContainerVisit.objects.values().get(pk=self.visit.pk)
        after.pop('last_updated')
        self.assertEqual(after, snapshot)

    def test_synthetic_drop_alone_flags_the_order(self):
        """A lost step_skipped still leaves the job flagged by its synthetic events."""
        self.pickup(SIM_EPOCH_MS)
        self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 1, handoff_id=self.h1)
        self.transfer(self.tt, self.rtg, ms=SIM_EPOCH_MS + 2, handoff_id=self.h2)
        self.drop(ms=SIM_EPOCH_MS + 3, skip_id=uuid.uuid4())
        self.order.refresh_from_db()
        self.visit.refresh_from_db()
        self.assertTrue(self.order.skipped_by_simulator)
        self.assertEqual(self.visit.exception_reason, ExceptionReason.SIMULATOR_FAILURE)
        self.assertEqual(self.visit.exception_detail, '')


class RelocationGuardTests(SkipFixture):
    """BE N13: a skip-flagged visit is not "already relocated"."""

    def test_relocation_of_a_skip_flagged_visit_in_the_yard_fails_loudly(self):
        self.pickup(SIM_EPOCH_MS)
        self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=uuid.uuid4())
        self.transfer(self.qc, self.tt, ms=SIM_EPOCH_MS + 400_000, handoff_id=self.h1)
        self.transfer(self.tt, self.rtg, ms=SIM_EPOCH_MS + 500_000, handoff_id=self.h2)
        self.drop(ms=SIM_EPOCH_MS + 600_000)
        with self.assertRaisesMessage(ValidationError, 'already in the yard'):
            relocate_container_after_exception(self.visit.pk, 'SIMULATOR_FAILURE')

    def test_relocated_visit_stays_idempotent(self):
        self.pickup(SIM_EPOCH_MS)
        first = relocate_container_after_exception(self.visit.pk, 'SIMULATOR_FAILURE', detail='a')
        again = relocate_container_after_exception(self.visit.pk, 'SIMULATOR_FAILURE', detail='b')
        self.assertEqual(first.pk, again.pk)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.exception_detail, 'a')
        self.assertEqual(self.visit.exception_source, ContainerVisit.EXCEPTION_SOURCE_RELOCATION)

    def test_relocation_after_a_skip_keeps_the_skip_detail(self):
        self.pickup(SIM_EPOCH_MS)
        self.step_skipped(ms=SIM_EPOCH_MS + 400_000, skip_id=uuid.uuid4())
        relocate_container_after_exception(
            self.visit.pk, 'SIMULATOR_FAILURE', detail='no RTG within 300 s',
        )
        self.visit.refresh_from_db()
        self.assertEqual(
            self.visit.exception_detail, 'no TT within 300 s; no RTG within 300 s',
        )


class GoldenSkipConsumerTests(SkipFixture):
    """CT-1 (#92) skip goldens fed into the consumer, ids rebound to this database."""

    def load(self, name):
        path = GOLDEN_SKIP_DIR / name
        self.assertTrue(
            path.exists(),
            f'{path} is required (CT-1 / #92 is on main)',
        )
        return json.loads(path.read_text())['payload']

    def rebind(self, payload, mapping):
        payload = json.loads(json.dumps(payload))
        payload['terminal']['id'] = self.location.pk
        payload['event_id'] = str(uuid.uuid4())
        data = payload['data']
        for key, value in mapping.items():
            if key in data:
                data[key] = value
        if 'affected_che_ids' in data:
            data['affected_che_ids'] = [mapping['che_by_golden'].get(i, i)
                                        for i in data['affected_che_ids']]
        payload.pop('reset_epoch', None)
        return payload

    def test_skip_goldens_apply(self):
        step = self.load('01_step_skipped_wait_w1.json')
        transfer = self.load('03_container_transferred_synthetic.json')
        drop = self.load('04_container_dropped_synthetic.json')
        self.pickup(SIM_EPOCH_MS)
        ches = {1: self.qc.pk, 12: self.tt.pk, 21: self.rtg.pk}
        common = {
            'order_id': self.order.pk, 'container_visit_id': self.visit.pk,
            'from_che_id': self.qc.pk, 'to_che_id': self.tt.pk, 'che_by_golden': ches,
        }
        step = self.rebind(step, {**common, 'che_id': ches[step['data']['che_id']],
                                  'leg_id': self.legs[1].pk})
        apply_execution_message(EXECUTION_TOPIC, json.dumps(step))
        transfer = self.rebind(transfer, {**common, 'che_id': self.tt.pk,
                                          'leg_id': self.legs[1].pk})
        apply_execution_message(EXECUTION_TOPIC, json.dumps(transfer))
        self.transfer(self.tt, self.rtg, ms=SIM_EPOCH_MS + 900_000, handoff_id=self.h2)
        drop = self.rebind(drop, {
            **common, 'che_id': self.rtg.pk, 'leg_id': self.legs[2].pk,
            'position_id': self.planned.pk,
        })
        apply_execution_message(EXECUTION_TOPIC, json.dumps(drop))
        skip = ExecutionSkip.objects.get()
        self.assertEqual(str(skip.skip_id), step['data']['skip_id'])
        self.assertEqual(skip.stuck_since_ms, step['data']['stuck_since_ms'])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, ContainerVisit.AT_YARD)
        events = self.discharged_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['data']['skip_id'], transfer['data']['skip_id'])


MIGRATION_NAME = 'd056_be2_skip_and_discharged'


PREVIOUS_MIGRATION = '0053_carriervisit_etd_is_manual'


def find_migration():
    """The BE-2 migration by name, so the test survives a further renumber."""
    loader = MigrationLoader(None, ignore_no_migrations=True)
    matches = [key for key in loader.disk_migrations
               if key[0] == 'minitos_core' and key[1].endswith(MIGRATION_NAME)]
    if len(matches) != 1:
        raise AssertionError(f'expected one *{MIGRATION_NAME} migration, found {matches}')
    migration = loader.disk_migrations[matches[0]]
    parents = [dep for dep in migration.dependencies if dep[0] == 'minitos_core']
    return matches[0], parents


class SkipMigrationReversalTests(TransactionTestCase):
    """The BE-2 migration reverses cleanly and forward again (SQLite and PostgreSQL)."""

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes('minitos_core'))
        super().tearDown()

    def columns(self, table):
        with connection.cursor() as cursor:
            return {
                column.name
                for column in connection.introspection.get_table_description(cursor, table)
            }

    def test_backward_then_forward(self):
        target, parents = find_migration()
        self.assertEqual(parents, [('minitos_core', PREVIOUS_MIGRATION)])
        executor = MigrationExecutor(connection)
        executor.migrate(parents)
        tables = connection.introspection.table_names()
        self.assertNotIn('minitos_core_executionskip', tables)
        self.assertNotIn('discharged_at', self.columns('minitos_core_containervisit'))
        self.assertNotIn('skipped_by_simulator', self.columns('minitos_core_order'))
        executor = MigrationExecutor(connection)
        executor.migrate([target])
        self.assertIn('minitos_core_executionskip', connection.introspection.table_names())
        visit_columns = self.columns('minitos_core_containervisit')
        for column in ('discharged_at', 'dwell_started_at', 'exception_source'):
            self.assertIn(column, visit_columns)
        self.assertIn('skipped_by_simulator', self.columns('minitos_core_order'))
