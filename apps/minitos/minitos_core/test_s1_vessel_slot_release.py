"""S1 (spreader side-view plan §3.1): vessel_slot on the QC leg of scms.order.released.v1.

Additive and optional. The QC leg (STS handle leg) carries the vessel end of the
move: its start position on discharge, its end position on load. Other legs are
unchanged. A QC leg whose vessel slot is not a real BBBRRTT slot (planning's
placeholder, stow None) carries no vessel_slot, so consumers keep today's
behaviour.
"""

import json

from django.test import TestCase

from minitos_core.models import (
    EquipmentType,
    IntegrationOutbox,
    OperationalPosition,
    Order,
    OrderLeg,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.scenarios.import_v1 import visit_in_operation
from minitos_core.services.order_execution import release_order

LEG_KEYS_BEFORE_S1 = {
    'id', 'sequence', 'leg_kind', 'status', 'equipment_type', 'movement_mode',
    'start_position', 'end_position', 'source_inventory_position_id',
    'destination_inventory_position_id', 'destination_position_code',
    'source_latitude', 'source_longitude', 'destination_latitude',
    'destination_longitude', 'planned_start', 'planned_end',
}
_MISSING = object()
VESSEL_SLOT_KEYS = {'bay', 'row', 'tier', 'stow', 'deck_or_hold'}


class VesselSlotReleaseTestBase(TestCase):
    scenario = 'import_v1'

    def setUp(self):
        reset_scenario(self.scenario)
        with self.captureOnCommitCallbacks(execute=True):
            visit_in_operation()

    def release_all(self):
        for order in Order.objects.filter(status=Order.PLANNED).order_by('pk'):
            release_order(order.pk)

    def released_events(self):
        return list(
            IntegrationOutbox.objects.filter(schema='scms.order.released.v1').order_by('pk')
        )

    def legs_by_id(self, event):
        ids = [leg['id'] for leg in event.payload['data']['legs']]
        return OrderLeg.objects.select_related(
            'equipment_type', 'start_position', 'end_position',
        ).in_bulk(ids)

    def is_qc(self, leg_model):
        return (
            leg_model.equipment_type_id is not None
            and leg_model.equipment_type.equipment_type == EquipmentType.STS
        )

    def assert_matches_slot(self, vessel_slot, position):
        address = position.logical_address
        self.assertEqual(position.position_kind, OperationalPosition.VESSEL_SLOT)
        self.assertEqual(set(vessel_slot), VESSEL_SLOT_KEYS)
        self.assertEqual(vessel_slot['bay'], address['bay'])
        self.assertEqual(vessel_slot['row'], address['row'])
        self.assertEqual(vessel_slot['tier'], address['tier'])
        self.assertEqual(vessel_slot['stow'], address['stow'])
        for key in ('bay', 'row', 'tier'):
            self.assertIsInstance(vessel_slot[key], int)
            self.assertNotIsInstance(vessel_slot[key], bool)
        self.assertEqual(
            vessel_slot['stow'],
            f"{address['bay']:03d}{address['row']:02d}{address['tier']:02d}",
        )
        self.assertEqual(
            vessel_slot['deck_or_hold'], 'deck' if address['tier'] >= 80 else 'hold',
        )


class ImportV1VesselSlotTests(VesselSlotReleaseTestBase):
    scenario = 'import_v1'

    def test_qc_discharge_leg_carries_the_vessel_slot(self):
        self.release_all()
        events = self.released_events()
        self.assertEqual(len(events), 1)
        models = self.legs_by_id(events[0])
        qc = [leg for leg in events[0].payload['data']['legs'] if self.is_qc(models[leg['id']])]
        self.assertEqual(len(qc), 1)
        self.assertIn('vessel_slot', qc[0])
        self.assert_matches_slot(qc[0]['vessel_slot'], models[qc[0]['id']].start_position)
        self.assertEqual(qc[0]['vessel_slot']['deck_or_hold'], 'deck')

    def test_other_legs_are_unchanged(self):
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        others = [leg for leg in event.payload['data']['legs'] if not self.is_qc(models[leg['id']])]
        self.assertEqual(len(others), 2)
        for leg in others:
            self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)

    def test_qc_leg_keeps_every_existing_key(self):
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        for leg in event.payload['data']['legs']:
            if self.is_qc(models[leg['id']]):
                self.assertEqual(set(leg) - {'vessel_slot'}, LEG_KEYS_BEFORE_S1)

    def test_placeholder_vessel_slot_is_omitted(self):
        order = Order.objects.get(status=Order.PLANNED)
        slot = order.from_position
        slot.logical_address = {**slot.logical_address, 'stow': None}
        for key in ('bay', 'row', 'tier'):
            slot.logical_address.pop(key, None)
        slot.save(update_fields=['logical_address'])
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        for leg in event.payload['data']['legs']:
            self.assertNotIn('vessel_slot', leg)
            self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)
        self.assertTrue(any(self.is_qc(m) for m in models.values()))

    def test_hold_tier_is_reported_as_hold(self):
        order = Order.objects.get(status=Order.PLANNED)
        slot = order.from_position
        address = dict(slot.logical_address)
        address.update(tier=6, stow=f"{address['bay']:03d}{address['row']:02d}06")
        slot.logical_address = address
        slot.save(update_fields=['logical_address'])
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        qc = [leg for leg in event.payload['data']['legs'] if self.is_qc(models[leg['id']])]
        self.assertEqual(qc[0]['vessel_slot']['tier'], 6)
        self.assertEqual(qc[0]['vessel_slot']['deck_or_hold'], 'hold')

    def test_load_qc_leg_uses_its_vessel_end_position(self):
        # Loading is later (S10), but §3.1 fixes the shape now: the vessel end
        # of a load QC leg is its end position.
        order = Order.objects.get(status=Order.PLANNED)
        legs = list(order.order_legs.order_by('sequence'))
        qc_leg, rtg_leg = legs[0], legs[-1]
        vessel_slot = qc_leg.start_position
        yard_slot = rtg_leg.end_position
        qc_leg.start_position = qc_leg.end_position
        qc_leg.end_position = vessel_slot
        qc_leg.save(update_fields=['start_position', 'end_position'])
        self.assertNotEqual(yard_slot.pk, vessel_slot.pk)
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        qc = [leg for leg in event.payload['data']['legs'] if self.is_qc(models[leg['id']])]
        self.assertIn('vessel_slot', qc[0])
        self.assert_matches_slot(qc[0]['vessel_slot'], models[qc[0]['id']].end_position)

    def test_payload_is_json_serialisable(self):
        self.release_all()
        json.dumps(self.released_events()[0].payload)


    def set_slot(self, **changes):
        order = Order.objects.get(status=Order.PLANNED)
        slot = order.from_position
        address = dict(slot.logical_address)
        for key, value in changes.items():
            if value is _MISSING:
                address.pop(key, None)
            else:
                address[key] = value
        slot.logical_address = address
        slot.save(update_fields=['logical_address'])

    def qc_legs(self):
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        return event, models, [
            leg for leg in event.payload['data']['legs'] if self.is_qc(models[leg['id']])
        ]

    def test_tier_80_is_the_first_deck_tier(self):
        self.set_slot(tier=80, stow='0330680')
        self.release_all()
        _, _, qc = self.qc_legs()
        self.assertEqual(qc[0]['vessel_slot']['tier'], 80)
        self.assertEqual(qc[0]['vessel_slot']['deck_or_hold'], 'deck')

    def test_tier_78_is_in_the_hold(self):
        self.set_slot(tier=78, stow='0330678')
        self.release_all()
        _, _, qc = self.qc_legs()
        self.assertEqual(qc[0]['vessel_slot']['deck_or_hold'], 'hold')

    def test_numeric_strings_are_published_as_integers(self):
        self.set_slot(bay='33', row='06', tier='82')
        self.release_all()
        _, models, qc = self.qc_legs()
        slot = qc[0]['vessel_slot']
        self.assertEqual((slot['bay'], slot['row'], slot['tier']), (33, 6, 82))
        for key in ('bay', 'row', 'tier'):
            self.assertIsInstance(slot[key], int)

    def test_missing_bay_with_a_stow_code_is_omitted(self):
        self.set_slot(bay=_MISSING)
        self.release_all()
        event, _, _ = self.qc_legs()
        for leg in event.payload['data']['legs']:
            self.assertNotIn('vessel_slot', leg)

    def test_placeholder_stow_with_bay_row_tier_is_omitted(self):
        self.set_slot(stow=None)
        self.release_all()
        event, _, _ = self.qc_legs()
        for leg in event.payload['data']['legs']:
            self.assertNotIn('vessel_slot', leg)

    def test_malformed_stow_is_omitted(self):
        self.set_slot(stow='033068')
        self.release_all()
        event, _, _ = self.qc_legs()
        for leg in event.payload['data']['legs']:
            self.assertNotIn('vessel_slot', leg)

    def test_non_qc_leg_touching_a_vessel_slot_gets_no_vessel_slot(self):
        order = Order.objects.get(status=Order.PLANNED)
        legs = list(order.order_legs.order_by('sequence'))
        vessel_slot = legs[0].start_position
        rtg_leg = legs[-1]
        self.assertNotEqual(rtg_leg.equipment_type.equipment_type, EquipmentType.STS)
        rtg_leg.start_position = vessel_slot
        rtg_leg.save(update_fields=['start_position'])
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        for leg in event.payload['data']['legs']:
            if self.is_qc(models[leg['id']]):
                self.assertIn('vessel_slot', leg)
            else:
                self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)

    def test_qc_leg_later_in_the_sequence_gets_its_own_vessel_slot(self):
        order = Order.objects.get(status=Order.PLANNED)
        legs = list(order.order_legs.order_by('sequence'))
        qc_leg = legs[0]
        OrderLeg.objects.filter(pk=legs[1].pk).update(sequence=11)
        OrderLeg.objects.filter(pk=legs[2].pk).update(sequence=12)
        OrderLeg.objects.filter(pk=qc_leg.pk).update(sequence=13)
        self.release_all()
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        published = event.payload['data']['legs']
        self.assertEqual(published[-1]['id'], qc_leg.pk)
        self.assertNotEqual(published[0]['id'], qc_leg.pk)
        for leg in published:
            if leg['id'] == qc_leg.pk:
                self.assert_matches_slot(leg['vessel_slot'], models[leg['id']].start_position)
            else:
                self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)


class Import100VesselSlotTests(VesselSlotReleaseTestBase):
    scenario = 'import_100_v1'

    def test_every_qc_discharge_leg_carries_its_vessel_slot(self):
        self.release_all()
        events = self.released_events()
        self.assertEqual(len(events), 100)
        seen = set()
        qc_count = 0
        for event in events:
            models = self.legs_by_id(event)
            for leg in event.payload['data']['legs']:
                model = models[leg['id']]
                if self.is_qc(model):
                    qc_count += 1
                    self.assertIn('vessel_slot', leg)
                    self.assert_matches_slot(leg['vessel_slot'], model.start_position)
                    seen.add(leg['vessel_slot']['stow'])
                else:
                    self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)
        self.assertEqual(qc_count, 100)
        self.assertEqual(len(seen), 100)
        self.assertEqual({s[3:5] for s in seen}, {'02', '04', '06', '08'})
        self.assertEqual({s[5:7] for s in seen}, {'82', '84', '86', '88', '90'})


class UnreadableVesselSlotTests(VesselSlotReleaseTestBase):
    """QA PR #214 m-1 and nits n-1, n-2, n-3, n-4: unreadable slot data omits vessel_slot
    and never makes release fail."""

    scenario = 'import_v1'

    def set_address(self, address):
        order = Order.objects.get(status=Order.PLANNED)
        slot = order.from_position
        slot.logical_address = address
        slot.save(update_fields=['logical_address'])
        return order

    def set_slot(self, **changes):
        order = Order.objects.get(status=Order.PLANNED)
        slot = order.from_position
        address = dict(slot.logical_address)
        for key, value in changes.items():
            if value is _MISSING:
                address.pop(key, None)
            else:
                address[key] = value
        slot.logical_address = address
        slot.save(update_fields=['logical_address'])

    def qc_legs(self):
        event = self.released_events()[0]
        models = self.legs_by_id(event)
        return event, models, [
            leg for leg in event.payload['data']['legs'] if self.is_qc(models[leg['id']])
        ]

    def assert_released_without_vessel_slot(self, order):
        release_order(order.pk)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RELEASED)
        events = self.released_events()
        self.assertEqual(len(events), 1)
        event, models, qc = self.qc_legs()
        self.assertEqual(len(qc), 1)
        for leg in event.payload['data']['legs']:
            self.assertNotIn('vessel_slot', leg)
            self.assertEqual(set(leg), LEG_KEYS_BEFORE_S1)

    def test_non_dict_logical_address_releases_without_vessel_slot(self):
        for address in (['0330682'], '0330682', 330682):
            with self.subTest(address=address):
                reset_scenario(self.scenario)
                with self.captureOnCommitCallbacks(execute=True):
                    visit_in_operation()
                order = self.set_address(address)
                self.assert_released_without_vessel_slot(order)

    def test_superscript_digit_bay_releases_without_vessel_slot(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(bay='²')
        self.assert_released_without_vessel_slot(order)

    def test_superscript_digit_tier_releases_without_vessel_slot(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(tier='²')
        self.assert_released_without_vessel_slot(order)

    def test_unicode_decimal_digit_row_is_omitted(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(row='０６')
        self.assert_released_without_vessel_slot(order)

    def test_superscript_digit_stow_is_omitted(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(stow='033068²')
        self.assert_released_without_vessel_slot(order)

    def test_negative_values_are_omitted(self):
        for changes in ({'bay': -33}, {'row': -6}, {'tier': -82}, {'bay': '-33'}):
            with self.subTest(changes=changes):
                reset_scenario(self.scenario)
                with self.captureOnCommitCallbacks(execute=True):
                    visit_in_operation()
                order = Order.objects.get(status=Order.PLANNED)
                self.set_slot(**changes)
                self.assert_released_without_vessel_slot(order)

    def test_bool_values_are_omitted(self):
        for changes in ({'bay': True}, {'row': False}, {'tier': True}):
            with self.subTest(changes=changes):
                reset_scenario(self.scenario)
                with self.captureOnCommitCallbacks(execute=True):
                    visit_in_operation()
                order = Order.objects.get(status=Order.PLANNED)
                self.set_slot(**changes)
                self.assert_released_without_vessel_slot(order)

    def test_stow_longer_than_seven_digits_is_omitted(self):
        # QA re-check PR #214 a1bcf0b n-1: only exactly 7 ASCII digits are published.
        self.set_slot(stow='03306820')
        order = Order.objects.get(status=Order.PLANNED)
        self.assert_released_without_vessel_slot(order)

    def test_seven_character_non_digit_stow_is_omitted(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(stow='033068A')
        self.assert_released_without_vessel_slot(order)

    def test_large_numeric_strings_are_published_as_integers(self):
        self.set_slot(bay='100', stow='1000682')
        self.release_all()
        _, _, qc = self.qc_legs()
        self.assertEqual(qc[0]['vessel_slot']['bay'], 100)
        self.assertIsInstance(qc[0]['vessel_slot']['bay'], int)

    def test_numeric_string_beyond_the_int_conversion_limit_releases_without_vessel_slot(self):
        order = Order.objects.get(status=Order.PLANNED)
        self.set_slot(bay='1' * 4301)
        self.assert_released_without_vessel_slot(order)

    def test_release_all_succeeds_when_one_slot_is_unreadable(self):
        orders = list(Order.objects.filter(status=Order.PLANNED).order_by('pk'))
        self.assertTrue(orders)
        self.set_slot(bay='²')
        self.release_all()
        self.assertFalse(Order.objects.filter(status=Order.PLANNED).exists())
        self.assertEqual(len(self.released_events()), len(orders))
        for event in self.released_events():
            for leg in event.payload['data']['legs']:
                self.assertNotIn('vessel_slot', leg)
