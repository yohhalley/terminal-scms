"""Berthing side passed to QC discharge planning and priority recalculation.

SME pre-merge review of PR #232 (point 13) and post-merge review (point 4):
the discharge sort supports the berthing side, but planning and the priority
recalculation called it without the visit's side, so every vessel was ordered
as port alongside.

Row convention (ISO 9711, D-079, BL-34a): even rows are on the port side, odd
rows on the starboard side. Within a tier the row nearest the quay goes first.
Port alongside: outermost even row first, outermost odd row last. Starboard
alongside is the mirror. An unknown side (null or empty) keeps today's port
order.
"""

from minitos_core.models import CarrierVisit, ContainerUnit, ContainerVisit, OperationalPosition, Order
from minitos_core.scenarios import run_step
from minitos_core.services.discharge_planning import discharge_container_visits, plan_visit_discharge
from minitos_core.scenarios.base import container_number
from minitos_core.scenarios.import_v1 import OWNER_CODE
from minitos_core.test_discharge_sequence import DischargeSequenceTestBase


STARBOARD_EXPECTED = (
    '0330184', '0330284', '0330484',  # deck, top tier: starboard-most row first
    '0330382', '0330082', '0330682',  # deck, tier below
    '0330506',                        # hold, top hold tier
    '0330104', '0330204',             # hold, tier below
)


class BerthingSideTestBase(DischargeSequenceTestBase):
    """Nine boxes over several rows, two deck tiers and two hold tiers, stowed
    in a shuffled container-visit (pk) order (same stowage as the BL-34a
    MultiRowDischargeTests)."""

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

    def set_side(self, side):
        # Direct fixture write. After planning, CarrierVisit.save() refuses a
        # side change; the re-plan tests use this to represent legacy data and
        # check that recalculation itself reads the side.
        CarrierVisit.objects.filter(pk=self.visit.pk).update(side_alongside=side)
        self.visit.refresh_from_db()

    def sequence_stows(self):
        return [
            self.vessel_slot(cv).logical_address['stow']
            for cv in discharge_container_visits(self.visit)
        ]

    def planned_stows(self):
        return [self.stow_of(order) for order in self.planned_orders()]

    def replan_after_cancelling_one(self):
        """Cancel one PLANNED order and plan again, so the re-plan creates a
        replacement and recalculates the priorities of the live orders."""
        victim = self.planned_orders()[-1]
        victim.status = Order.CANCELLED
        victim.save(update_fields=['status'])
        plan_visit_discharge(CarrierVisit.objects.get(pk=self.visit.pk))

    def live_stows(self):
        return [
            self.stow_of(order) for order in self.planned_orders()
            if order.status != Order.CANCELLED
        ]

    def plan(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()


class StarboardAlongsideTests(BerthingSideTestBase):
    def setUp(self):
        super().setUp()
        self.set_side(CarrierVisit.SIDE_STARBOARD)

    def test_sequence_before_planning_starts_at_the_starboard_row(self):
        self.assertEqual(self.sequence_stows(), list(STARBOARD_EXPECTED))

    def test_planning_priorities_follow_the_starboard_row_order(self):
        self.plan()
        orders = self.planned_orders()
        self.assertEqual([self.stow_of(order) for order in orders], list(STARBOARD_EXPECTED))
        self.assertEqual(
            [order.priority for order in orders],
            list(range(orders[0].priority, orders[0].priority + len(orders))),
        )

    def test_release_order_follows_the_starboard_row_order(self):
        run_step('import_v1', 'visit-in-operation')
        released = [run_step('import_v1', 'release-discharge') for _ in STARBOARD_EXPECTED]
        self.assertEqual([self.stow_of(order) for order in released], list(STARBOARD_EXPECTED))

    def test_replan_recalculates_priorities_with_the_starboard_side(self):
        # Planned while the side was unknown (port order), then the side is set
        # to starboard and the visit is planned again: still-PLANNED priorities
        # are recalculated in the starboard row order.
        self.set_side(None)
        self.plan()
        self.assertEqual(self.planned_stows(), list(self.EXPECTED))
        self.set_side(CarrierVisit.SIDE_STARBOARD)
        self.replan_after_cancelling_one()
        self.assertEqual(self.live_stows(), list(STARBOARD_EXPECTED))


class PortAndUnknownSideUnchangedTests(BerthingSideTestBase):
    def test_seeded_port_side_keeps_the_port_order(self):
        self.assertEqual(self.visit.side_alongside, CarrierVisit.SIDE_PORT)
        self.plan()
        self.assertEqual(self.planned_stows(), list(self.EXPECTED))

    def test_unknown_side_keeps_the_port_order(self):
        for side in (None, ''):
            with self.subTest(side=side):
                self.set_side(side)
                self.assertEqual(self.sequence_stows(), list(self.EXPECTED))
        self.plan()
        self.assertEqual(self.planned_stows(), list(self.EXPECTED))

    def test_replan_with_unknown_side_keeps_the_port_order(self):
        self.plan()
        self.set_side(None)
        self.replan_after_cancelling_one()
        self.assertEqual(self.live_stows(), list(self.EXPECTED))
        self.assertEqual(len(self.live_stows()), len(self.EXPECTED))


import importlib.util
from pathlib import Path



def move_to_bay(test, position, bay):
    address = dict(position.logical_address)
    address.update(bay=bay, stow=f"{bay:03d}{int(address['row']):02d}{int(address['tier']):02d}")
    position.logical_address = address
    position.save(update_fields=['logical_address'])


class DischargeListBerthingSideTests(BerthingSideTestBase):
    def setUp(self):
        super().setUp()
        # The first container (hold, row 01) moves to bay 031, which is listed first.
        cv = ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('pk').first()
        move_to_bay(self, self.vessel_slot(cv), 31)

    def rows(self):
        from minitos_core.views import _discharge_list_rows
        return [
            self.vessel_slot(row['container_visit']).logical_address['stow']
            for row in _discharge_list_rows(CarrierVisit.objects.get(pk=self.visit.pk))
        ]

    def test_read_only_discharge_list_follows_the_visit_side_and_stays_bay_first(self):
        port = [
            '0310104',
            '0330484', '0330284', '0330184',
            '0330682', '0330082', '0330382',
            '0330506', '0330204',
        ]
        starboard = [
            '0310104',
            '0330184', '0330284', '0330484',
            '0330382', '0330082', '0330682',
            '0330506', '0330204',
        ]
        for side, expected in (
            ('starboard', starboard), ('port', port), (None, port), ('', port), ('bogus', port),
        ):
            with self.subTest(side=side):
                self.set_side(side)
                self.assertEqual(self.rows(), expected)
        self.assertFalse(Order.objects.filter(container_number__ib_carrier=self.visit).exists())


class StarboardStacksBaysAndGeometryTests(BerthingSideTestBase):
    # Stacked pairs on deck (row 02) and in the hold (row 03); two containers
    # with the same row and tier in different bays.
    STOWAGE = ((2, 82), (3, 84), (2, 84), (3, 84), (1, 4), (3, 2), (3, 4), (4, 84), (1, 82))

    def setUp(self):
        super().setUp()
        self.set_side(CarrierVisit.SIDE_STARBOARD)
        visits = list(ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('pk'))
        # Created later, but bay 031 comes before bay 033 for the same row and tier.
        move_to_bay(self, self.vessel_slot(visits[3]), 31)
        move_to_bay(self, self.vessel_slot(visits[7]), 35)

    def test_stacked_boxes_and_other_bays_follow_oes_trolley_offsets(self):
        from minitos_core.models import Site
        from minitos_core.services.vessel_profiles import vessel_profiles_section

        self.plan()
        self.assertEqual(self.planned_stows(), [
            '0310384', '0330384', '0330284', '0350484',
            '0330182', '0330282',
            '0330304', '0330104',
            '0330302',
        ])

        # The pure OES slot conversion, loaded without importing the OES app.
        path = (
            Path(__file__).resolve().parents[2]
            / 'terminal-oes' / 'execution' / 'services' / 'qc_slot_geometry.py'
        )
        spec = importlib.util.spec_from_file_location('oes_qc_slot_geometry_for_minitos', path)
        geometry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(geometry)
        profiles = vessel_profiles_section(Site.objects.get(location=self.visit.location))
        groups = {}
        orders = self.planned_orders()
        for order in orders:
            stow = self.stow_of(order)
            bay, row, tier = int(stow[:3]), int(stow[3:5]), int(stow[5:])
            result = geometry.convert_vessel_slot(
                {'bay': bay, 'row': row, 'tier': tier, 'stow': stow,
                 'deck_or_hold': 'deck' if tier >= 50 else 'hold'},
                [self.visit.pk], profiles,
            )
            self.assertIsNotNone(result['trolley_offset_m'], result)
            groups.setdefault(tier, []).append(result['trolley_offset_m'])
        for tier, offsets in groups.items():
            with self.subTest(tier=tier):
                self.assertEqual(offsets, sorted(offsets))
        order_of = {self.stow_of(order): index for index, order in enumerate(orders)}
        for top, bottom in (('0330284', '0330282'), ('0330304', '0330302')):
            self.assertLess(order_of[top], order_of[bottom])
