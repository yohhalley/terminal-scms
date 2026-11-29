"""BL-34a (D-079): discharge sequence by vessel slot.

Deck before hold; top tier first; within a tier the row nearest the quay
first, then the next row out, until the tier is cleared; then the tier below.
Planning order and order priority both follow it, so the release step (and
OES dispatch, which sorts by priority) do too.
"""

from django.test import SimpleTestCase, TestCase

from minitos_core.models import (
    CarrierVisit,
    ContainerUnit,
    ContainerVisit,
    IntegrationOutbox,
    OperationalPosition,
    Order,
    Position,
)
from minitos_core.scenarios import reset_scenario, run_step
from minitos_core.scenarios.base import container_number
from minitos_core.scenarios.import_v1 import OWNER_CODE
from minitos_core.services.discharge_planning import (
    SIDE_PORT,
    SIDE_STARBOARD,
    _vessel_slots_by_container,
    discharge_container_visits,
    free_yard_slots,
    is_deck_tier,
    plan_visit_discharge,
    row_distance_from_quay,
    vessel_slot_discharge_key,
)


def slot(bay, row, tier):
    stow = f'{bay:03d}{row:02d}{tier:02d}'
    return OperationalPosition(logical_address={'bay': bay, 'row': row, 'tier': tier, 'stow': stow})


class RowDistanceFromQuayTests(SimpleTestCase):
    def test_port_side_alongside_outermost_port_row_is_nearest(self):
        rows = [1, 2, 3, 4, 0, 6, 5]
        self.assertEqual(sorted(rows, key=row_distance_from_quay), [6, 4, 2, 0, 1, 3, 5])
        self.assertEqual(
            sorted(rows, key=lambda row: row_distance_from_quay(row, SIDE_PORT)), [6, 4, 2, 0, 1, 3, 5],
        )

    def test_starboard_side_alongside_is_the_mirror(self):
        rows = [1, 2, 3, 4, 0, 6, 5]
        self.assertEqual(
            sorted(rows, key=lambda row: row_distance_from_quay(row, SIDE_STARBOARD)), [5, 3, 1, 0, 2, 4, 6],
        )

    def test_deck_and_hold_tiers(self):
        self.assertTrue(is_deck_tier(82))
        self.assertTrue(is_deck_tier(72))
        self.assertFalse(is_deck_tier(2))
        self.assertFalse(is_deck_tier(18))


class VesselSlotDischargeKeyTests(SimpleTestCase):
    def test_deck_before_hold_top_tier_first_nearest_row_first(self):
        slots = [slot(33, 1, 4), slot(33, 2, 82), slot(33, 1, 84), slot(33, 4, 84), slot(33, 2, 6), slot(33, 6, 82)]
        ordered = [slot.logical_address['stow'] for slot in sorted(slots, key=vessel_slot_discharge_key)]
        self.assertEqual(ordered, ['0330484', '0330184', '0330682', '0330282', '0330206', '0330104'])

    def test_stow_string_alone_is_enough(self):
        bare = OperationalPosition(logical_address={'stow': '0330486'})
        self.assertEqual(vessel_slot_discharge_key(bare), vessel_slot_discharge_key(slot(33, 4, 86)))

    def test_placeholder_slot_sorts_after_every_real_slot(self):
        placeholder = OperationalPosition(logical_address={'stow': None})
        self.assertGreater(vessel_slot_discharge_key(placeholder), vessel_slot_discharge_key(slot(1, 1, 2)))
        self.assertGreater(vessel_slot_discharge_key(None), vessel_slot_discharge_key(slot(1, 1, 2)))

    def test_starboard_side_alongside_reverses_the_row_rank_in_the_key(self):
        slots = [slot(33, 1, 4), slot(33, 2, 82), slot(33, 1, 84), slot(33, 4, 84), slot(33, 2, 6), slot(33, 6, 82)]
        ordered = [
            item.logical_address['stow']
            for item in sorted(slots, key=lambda item: vessel_slot_discharge_key(item, SIDE_STARBOARD))
        ]
        self.assertEqual(ordered, ['0330184', '0330484', '0330282', '0330682', '0330206', '0330104'])

    def test_six_digit_stow_matches_the_seven_digit_form(self):
        six = OperationalPosition(logical_address={'stow': '330686'})
        seven = OperationalPosition(logical_address={'stow': '0330686'})
        self.assertEqual(vessel_slot_discharge_key(six), vessel_slot_discharge_key(seven))
        self.assertEqual(vessel_slot_discharge_key(six), vessel_slot_discharge_key(slot(33, 6, 86)))

    def test_malformed_stow_and_tier_sort_as_placeholders(self):
        bad_stow = OperationalPosition(code='bad-stow', logical_address={'stow': '03306AB'})
        bad_tier = OperationalPosition(code='bad-tier', logical_address={'bay': 33, 'row': 6, 'tier': '8x'})
        placeholder = OperationalPosition(logical_address={'stow': None})
        real = slot(33, 6, 86)
        with self.assertLogs('minitos_core.services.discharge_planning', level='WARNING') as logs:
            self.assertEqual(vessel_slot_discharge_key(bad_stow), vessel_slot_discharge_key(placeholder))
            self.assertEqual(vessel_slot_discharge_key(bad_tier), vessel_slot_discharge_key(placeholder))
            self.assertGreater(vessel_slot_discharge_key(bad_stow), vessel_slot_discharge_key(real))
        self.assertEqual(len(logs.output), 3)
        # A non-dict address is treated as a placeholder, not an error.
        listed = OperationalPosition(logical_address=['0330686'])
        self.assertEqual(vessel_slot_discharge_key(listed), vessel_slot_discharge_key(placeholder))

    def test_equal_keys_for_the_same_stowage(self):
        self.assertEqual(vessel_slot_discharge_key(slot(33, 6, 86)), vessel_slot_discharge_key(slot(33, 6, 86)))

    def test_multi_bay_clears_a_tier_across_bays_before_the_tier_below(self):
        # Current BL-34a key: bay is a tie-break only (not BL-66a, bay first).
        # TODO(BL-66a): a bay-first key (Yael, GD Q1) would give
        # ['0010686', '0010284', '0030686', '0030284', '0050686'].
        slots = [slot(1, 6, 86), slot(3, 6, 86), slot(5, 6, 86), slot(1, 2, 84), slot(3, 2, 84)]
        ordered = [item.logical_address['stow'] for item in sorted(slots, key=vessel_slot_discharge_key)]
        self.assertEqual(ordered, ['0010686', '0030686', '0050686', '0010284', '0030284'])


class DischargeSequenceTestBase(TestCase):
    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        self.visit = CarrierVisit.objects.get()

    def vessel_slot(self, container_visit):
        return OperationalPosition.objects.get(
            position_kind=OperationalPosition.VESSEL_SLOT,
            logical_address__container_visit_id=container_visit.pk,
        )

    def stow_of(self, order):
        return order.from_position.logical_address['stow']

    def _add_slot(self, template, code, **address):
        position = OperationalPosition.objects.get(pk=template.pk)
        position.pk = None
        position.code = code
        position.logical_address = dict(template.logical_address, **address)
        position.save()
        return position

    def planned_orders(self):
        return list(Order.objects.filter(
            container_number__ib_carrier=self.visit, order_type=Order.MOVE_IN,
        ).select_related('from_position').order_by('priority', 'pk'))


class ThreeBoxDischargeTests(DischargeSequenceTestBase):
    """The seeded three boxes sit in one stack (bay 033, row 06, tiers 82, 84,
    86): the top box goes first, the bottom box last."""

    def test_plan_and_priority_go_top_tier_first(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()

        orders = self.planned_orders()
        self.assertEqual([self.stow_of(order) for order in orders], ['0330686', '0330684', '0330682'])
        priorities = [order.priority for order in orders]
        self.assertEqual(len(set(priorities)), 3)
        # Planning order (pk) matches the priority order.
        self.assertEqual([order.pk for order in orders], sorted(order.pk for order in orders))

    def test_plan_result_is_in_discharge_sequence(self):
        planned = plan_visit_discharge(self.visit)
        self.assertEqual(
            [item.order.from_position.logical_address['tier'] for item in planned], [86, 84, 82],
        )

    def test_release_step_releases_the_top_box_first(self):
        run_step('import_v1', 'visit-in-operation')
        released = [run_step('import_v1', 'release-discharge') for _ in range(3)]
        self.assertEqual([self.stow_of(order) for order in released], ['0330686', '0330684', '0330682'])

    def test_release_payload_carries_the_planned_priority(self):
        """BL-66c item 3 (GD S3, MiniTOS hop): scms.order.released.v1 carries
        data.order.priority, so OES gets the stowage sequence."""
        run_step('import_v1', 'visit-in-operation')
        released = [run_step('import_v1', 'release-discharge') for _ in range(3)]
        payloads = {}
        for event in IntegrationOutbox.objects.filter(schema='scms.order.released.v1'):
            payloads[event.payload['data']['order']['id']] = event.payload['data']['order']
        self.assertEqual(set(payloads), {order.pk for order in released})
        sent = [payloads[order.pk]['priority'] for order in released]
        self.assertEqual(sent, [order.priority for order in released])
        self.assertEqual(sent, sorted(sent))
        self.assertEqual(len(set(sent)), 3)

    def test_replan_after_cancelling_the_top_box_keeps_it_first(self):
        """BL-66b S1: a re-plan used to append the new order, so the boxes
        under the cancelled top box would be released first."""
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()
        top, middle, bottom = self.planned_orders()
        self.assertEqual([self.stow_of(order) for order in (top, middle, bottom)],
                         ['0330686', '0330684', '0330682'])
        original_priorities = (top.priority, middle.priority, bottom.priority)

        top.status = Order.CANCELLED
        top.save(update_fields=['status'])

        planned = plan_visit_discharge(self.visit)
        self.assertEqual([item.created for item in planned], [True, False, False])
        orders = self.planned_orders()
        live = [order for order in orders if order.status != Order.CANCELLED]
        self.assertEqual([self.stow_of(order) for order in live], ['0330686', '0330684', '0330682'])
        self.assertEqual(live[0].status, Order.PLANNED)
        self.assertNotEqual(live[0].pk, top.pk)
        self.assertEqual([order.priority for order in live], list(original_priorities))
        self.assertEqual([self.stow_of(order) for order in Order.objects.filter(
            container_number__ib_carrier=self.visit, order_type=Order.MOVE_IN, status=Order.PLANNED,
        ).order_by('priority', 'pk')], ['0330686', '0330684', '0330682'])


class ReplanAfterCancelTests(DischargeSequenceTestBase):
    """BL-66c item 1 (GD S1): re-planning after a cancelled discharge order
    renumbers around released orders and never double-books a yard slot.

    The cancel is a plain status change, as in the BL-66b test; the yard-slot
    release on cancel (D-047) is PR #39, not merged yet, so
    ``test_cancelled_slot_stays_held_until_released`` pins today's behaviour
    and ``test_released_slot_can_be_planned_again`` the behaviour after #39.
    """

    def setUp(self):
        super().setUp()
        run_step('import_v1', 'visit-in-operation')

    def live_orders(self):
        return [order for order in self.planned_orders() if order.status != Order.CANCELLED]

    def cancel(self, order):
        order.status = Order.CANCELLED
        order.save(update_fields=['status'])

    def assert_no_double_booking(self):
        targets = [order.to_position_id for order in self.live_orders()]
        self.assertEqual(len(targets), len(set(targets)))

    def test_cancel_middle_with_top_released_keeps_the_sequence(self):
        top = run_step('import_v1', 'release-discharge')
        self.assertEqual(self.stow_of(top), '0330686')
        _top, middle, _bottom = self.planned_orders()
        released_priority = top.priority
        self.cancel(middle)

        planned = plan_visit_discharge(self.visit)
        self.assertEqual([item.created for item in planned], [False, True, False])
        live = self.live_orders()
        self.assertEqual([self.stow_of(order) for order in live], ['0330686', '0330684', '0330682'])
        self.assertEqual([order.status for order in live], [Order.RELEASED, Order.PLANNED, Order.PLANNED])
        top.refresh_from_db()
        self.assertEqual(top.priority, released_priority)
        self.assertEqual(len({order.priority for order in live}), 3)
        # The release step goes on with the re-planned middle box, then the bottom.
        released = [run_step('import_v1', 'release-discharge') for _ in range(2)]
        self.assertEqual([self.stow_of(order) for order in released], ['0330684', '0330682'])
        self.assertNotEqual(released[0].pk, middle.pk)
        self.assert_no_double_booking()

    def test_cancelled_slot_stays_held_until_released(self):
        top, _middle, _bottom = self.planned_orders()
        freed = top.to_position
        self.cancel(top)

        planned = plan_visit_discharge(self.visit)
        new_top = planned[0].order
        self.assertTrue(planned[0].created)
        # Today nothing clears is_reserved on cancel (D-047 / PR #39), so the
        # slot stays held and the new order gets another one.
        reserved = Position.objects.get(operational_position=freed)
        self.assertTrue(reserved.is_reserved)
        self.assertNotEqual(new_top.to_position_id, freed.pk)
        self.assert_no_double_booking()

    def test_released_slot_can_be_planned_again(self):
        top, _middle, _bottom = self.planned_orders()
        freed = Position.objects.get(operational_position=top.to_position)
        self.cancel(top)
        # What D-047's release_reserved_slot (PR #39) does on cancel.
        freed.is_reserved = False
        freed.save(update_fields=['is_reserved'])
        # A closed order's destination no longer holds the slot.
        self.assertIn(freed.pk, set(free_yard_slots(freed.pile.storage_grid).values_list('pk', flat=True)))

        planned = plan_visit_discharge(self.visit)
        new_top = planned[0].order
        self.assertEqual(self.stow_of(new_top), '0330686')
        self.assertEqual(new_top.priority, top.priority)
        new_slot = Position.objects.get(operational_position=new_top.to_position)
        self.assertTrue(new_slot.is_reserved)
        self.assert_no_double_booking()


class MultiRowDischargeTests(DischargeSequenceTestBase):
    """Nine boxes over several rows, two deck tiers and two hold tiers, stowed
    in a shuffled container-visit (pk) order."""

    containers = 1
    # (row, tier) per extra container visit, in creation (pk) order.
    STOWAGE = ((1, 4), (2, 84), (0, 82), (5, 6), (4, 84), (3, 82), (2, 4), (1, 84), (6, 82))
    EXPECTED = (
        '0330484', '0330284', '0330184',  # deck, top tier: port-most row first
        '0330682', '0330082', '0330382',  # deck, tier below
        '0330506',                        # hold, top hold tier
        '0330204', '0330104',             # hold, tier below
    )

    def setUp(self):
        super().setUp()
        seeded = ContainerVisit.objects.get(ib_carrier=self.visit)
        template = self.vessel_slot(seeded)
        rows_tiers = list(self.STOWAGE)
        # Reuse the seeded box for the first stowage entry.
        self._restow(template, *rows_tiers.pop(0))
        for index, stowage in enumerate(rows_tiers, start=1):
            unit = ContainerUnit.objects.create(
                container_number=container_number(OWNER_CODE, 700000 + index),
                iso_type=seeded.container_number.iso_type, owner=seeded.container_number.owner,
                is_in_terminal=False,
            )
            container_visit = ContainerVisit.objects.create(
                category=ContainerVisit.IMPORT, container_number=unit, ib_carrier=self.visit,
                location=seeded.location, eta=seeded.eta, weight=seeded.weight,
                status=ContainerVisit.PREADVISED, bill_of_lading=f'TVLBL34A{index:03d}',
            )
            position = OperationalPosition.objects.get(pk=template.pk)
            position.pk = None
            position.code = f'{self.visit.name}.BL34A.{index}'
            position.logical_address = dict(template.logical_address, container_visit_id=container_visit.pk)
            position.save()
            self._restow(position, *stowage)

    def _restow(self, position, row, tier):
        stow = f'033{row:02d}{tier:02d}'
        position.logical_address = dict(position.logical_address, row=row, tier=tier, stow=stow)
        position.save(update_fields=['logical_address'])

    def test_sequence_before_planning(self):
        sequence = discharge_container_visits(self.visit)
        stows = [self.vessel_slot(cv).logical_address['stow'] for cv in sequence]
        self.assertEqual(stows, list(self.EXPECTED))

    def test_plan_and_priority_follow_deck_tier_row_order(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()

        orders = self.planned_orders()
        self.assertEqual([self.stow_of(order) for order in orders], list(self.EXPECTED))
        self.assertEqual(len({order.priority for order in orders}), len(self.EXPECTED))
        self.assertEqual([order.pk for order in orders], sorted(order.pk for order in orders))

    def test_release_order_follows_the_sequence(self):
        run_step('import_v1', 'visit-in-operation')
        released = [run_step('import_v1', 'release-discharge') for _ in self.EXPECTED]
        self.assertEqual([self.stow_of(order) for order in released], list(self.EXPECTED))


class EqualKeyTieBreakTests(DischargeSequenceTestBase):
    containers = 2

    def test_same_stowage_breaks_ties_by_container_visit_pk(self):
        visits = list(ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('pk'))
        for container_visit in visits:
            position = self.vessel_slot(container_visit)
            position.logical_address = dict(
                position.logical_address, bay=33, row=6, tier=86, stow='0330686',
            )
            position.save(update_fields=['logical_address'])
        self.assertEqual([cv.pk for cv in discharge_container_visits(self.visit)], [cv.pk for cv in visits])
        planned = plan_visit_discharge(self.visit)
        self.assertEqual([item.container_visit.pk for item in planned], [cv.pk for cv in visits])
        self.assertLess(planned[0].order.priority, planned[1].order.priority)


class SharedVesselSlotLookupTests(DischargeSequenceTestBase):
    """BL-66b S2: the sort and the order origin use the same slot, and prefer
    a row with real stowage over a leftover placeholder."""

    def _plant_placeholder_ahead_of_the_real_slot(self, container_visit):
        """A leftover placeholder (lower pk, stow None, code V001.CV<id>) plus
        a later real BBBRRTT slot. By pk the placeholder comes first; by code
        the real slot does (``V001.0330686`` < ``V001.CV…``)."""
        real = self.vessel_slot(container_visit)
        stowage = dict(real.logical_address)
        code, name = real.code, real.name
        layout, asset, axis = real.layout_version, real.asset, real.axis
        latitude, longitude = real.latitude, real.longitude
        real.delete()
        OperationalPosition.objects.create(
            layout_version=layout, code=f'{self.visit.name}.CV{container_visit.pk}',
            name=f'{self.visit.name} slot for {container_visit.container_number_id}',
            position_kind=OperationalPosition.VESSEL_SLOT, asset=asset, axis=axis,
            latitude=latitude, longitude=longitude,
            logical_address={
                'carrier_visit': self.visit.name, 'container_visit_id': container_visit.pk,
                'stow': None,
            },
        )
        real_slot = OperationalPosition.objects.create(
            layout_version=layout, code=code, name=name,
            position_kind=OperationalPosition.VESSEL_SLOT, asset=asset, axis=axis,
            latitude=latitude, longitude=longitude, logical_address=stowage,
        )
        placeholder = OperationalPosition.objects.get(code=f'{self.visit.name}.CV{container_visit.pk}')
        self.assertLess(placeholder.pk, real_slot.pk)
        self.assertLess(real_slot.code, placeholder.code)
        return placeholder, real_slot

    def test_sort_and_order_origin_prefer_the_real_slot(self):
        # The top box of the 3-box stack (tier 86) is the one that would sort
        # last if the leftover placeholder were used.
        top = ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('pk').last()
        _placeholder, real_slot = self._plant_placeholder_ahead_of_the_real_slot(top)

        sequence = discharge_container_visits(self.visit)
        self.assertEqual(sequence[0].pk, top.pk)

        planned = plan_visit_discharge(self.visit)
        top_plan = next(item for item in planned if item.container_visit.pk == top.pk)
        self.assertEqual(top_plan.order.from_position_id, real_slot.pk)
        self.assertEqual(top_plan.order.from_position.logical_address['stow'], '0330686')
        self.assertEqual(planned[0].container_visit.pk, top.pk)


class SlotPickByCodeTests(DischargeSequenceTestBase):
    """BL-66c (GD S2 follow-up): when a container has several vessel-slot rows
    of the same kind (all real, or all placeholders), the pick is the lowest
    slot ``code``, not the lowest pk and not the unordered ``.first()``."""

    containers = 1

    def test_two_real_slots_pick_the_lowest_code_even_with_the_higher_pk(self):
        container_visit = ContainerVisit.objects.get(ib_carrier=self.visit)
        seeded = self.vessel_slot(container_visit)
        # A later row (higher pk) whose code sorts first.
        earlier_code = self._add_slot(seeded, f'{self.visit.name}.0000001', stow='0330686')
        self.assertGreater(earlier_code.pk, seeded.pk)
        self.assertLess(earlier_code.code, seeded.code)

        slots = _vessel_slots_by_container(self.visit, [container_visit])
        self.assertEqual(slots[container_visit.pk].pk, earlier_code.pk)
        planned = plan_visit_discharge(self.visit)
        self.assertEqual(planned[0].order.from_position_id, earlier_code.pk)

    def test_two_placeholders_pick_the_lowest_code(self):
        container_visit = ContainerVisit.objects.get(ib_carrier=self.visit)
        seeded = self.vessel_slot(container_visit)
        placeholder_address = {
            'carrier_visit': self.visit.name, 'container_visit_id': container_visit.pk, 'stow': None,
        }
        seeded.logical_address = placeholder_address
        seeded.save(update_fields=['logical_address'])
        later = self._add_slot(seeded, f'{self.visit.name}.0')
        self.assertIsNone(later.logical_address['stow'])
        # The later row (higher pk) has the lower code, so pk and code disagree.
        self.assertGreater(later.pk, seeded.pk)
        self.assertLess(later.code, seeded.code)
        expected = later

        slots = _vessel_slots_by_container(self.visit, [container_visit])
        self.assertEqual(slots[container_visit.pk].pk, expected.pk)
        planned = plan_visit_discharge(self.visit)
        self.assertEqual(planned[0].order.from_position_id, expected.pk)


class SortSlotMatchesOrderOriginTests(DischargeSequenceTestBase):
    """BL-66c item 2 (GD S2): for every container, the slot the discharge sort
    used is the slot the order starts from, whatever extra vessel-slot rows the
    layout has for it."""

    containers = 3

    def test_sort_slot_is_the_order_origin_for_every_container(self):
        top, middle, bottom = sorted(
            ContainerVisit.objects.filter(ib_carrier=self.visit),
            key=lambda cv: -self.vessel_slot(cv).logical_address['tier'],
        )
        # top: an extra real row with a lower code; middle: a leftover
        # placeholder with a lower code; bottom: one slot only.
        self._add_slot(self.vessel_slot(top), f'{self.visit.name}.0000001', stow='0330686')
        leftover = self._add_slot(self.vessel_slot(middle), f'{self.visit.name}.0000002')
        leftover.logical_address = {
            'carrier_visit': self.visit.name, 'container_visit_id': middle.pk, 'stow': None,
        }
        leftover.save(update_fields=['logical_address'])
        visits = [top, middle, bottom]
        sort_slots = _vessel_slots_by_container(self.visit, visits)

        planned = plan_visit_discharge(self.visit)
        self.assertEqual([item.container_visit.pk for item in planned], [cv.pk for cv in visits])
        for item in planned:
            self.assertEqual(item.order.from_position_id, sort_slots[item.container_visit.pk].pk)
        # The placeholder row did not win for the middle box.
        self.assertEqual(sort_slots[middle.pk].logical_address['stow'], '0330684')


class MultiBayDischargeTests(MultiRowDischargeTests):
    """BL-66c item 6 (GD S4): boxes in three bays, planned through the DB.
    Pins today's BL-34a order: a whole tier is cleared across every bay
    before the tier below; bay ascending only breaks a tie (same deck/hold,
    tier and row).

    TODO(BL-66a): bay-first (one hatch at a time) is waiting on Yael (GD Q1).
    If it is chosen, only EXPECTED changes: the BAY_FIRST order below.
    """

    # (bay, row, tier) per container visit, in creation (pk) order: shuffled.
    STOWAGE = (
        (5, 6, 84), (1, 2, 84), (3, 6, 86), (1, 6, 86), (5, 6, 86),
        (3, 2, 84), (1, 1, 6), (3, 6, 84), (1, 6, 84),
    )
    EXPECTED = (
        '0010686', '0030686', '0050686',             # deck tier 86, bays 1, 3, 5
        '0010684', '0030684', '0050684',             # deck tier 84, row 06 nearest
        '0010284', '0030284',                        # deck tier 84, row 02
        '0010106',                                   # hold
    )
    # TODO(BL-66a): expected order under a bay-first key, kept for reference
    # and not asserted while the D-079 / BL-34a key is in force.
    BAY_FIRST = (
        '0010686', '0010684', '0010284', '0010106',
        '0030686', '0030684', '0030284',
        '0050686', '0050684',
    )

    def _restow(self, position, bay, row, tier):
        stow = f'{bay:03d}{row:02d}{tier:02d}'
        position.logical_address = dict(position.logical_address, bay=bay, row=row, tier=tier, stow=stow)
        position.save(update_fields=['logical_address'])

    def test_bay_first_reference_is_a_permutation_of_today(self):
        # Keeps BAY_FIRST honest without asserting it as the order.
        self.assertEqual(sorted(self.BAY_FIRST), sorted(self.EXPECTED))
        self.assertNotEqual(self.BAY_FIRST, self.EXPECTED)
