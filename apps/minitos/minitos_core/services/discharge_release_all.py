"""POL-13 / D-101: release every remaining planned discharge order of a visit.

The "Run scenario" button (D-101 option B) starts the whole discharge, so the
MiniTOS side releases all planned ``MOVE_IN`` orders of the vessel visit at
once (one ``release_order`` call each, in ``priority`` then ``pk`` order, so
every order gets its own ``scms.order.released.v1`` outbox event in that
order). OES auto-dispatch then decides *when* each released order reaches a
CHE, so releasing early never dispatches early.

All or nothing: if ``release_order`` refuses one order (for example no active
route plan), nothing is released and ``ReleaseAllRefused`` names that order.
"""

from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction

from minitos_core.models import Order
from minitos_core.services.order_execution import release_order


RELEASE_REFUSED = 'release_refused'
VISIT_NOT_IN_OPERATION = 'visit_not_in_operation'


class ReleaseAllRefused(ValidationError):
    """``release_order`` refused one order; the whole release-all rolled back."""

    def __init__(self, message, *, order_id, container_number=None):
        super().__init__(message, code=RELEASE_REFUSED)
        self.order_id = order_id
        self.container_number = container_number


@dataclass
class ReleaseAllResult:
    order_ids: list = field(default_factory=list)
    remaining_planned: int = 0

    @property
    def released_count(self):
        return len(self.order_ids)


def visit_discharge_orders(visit):
    """MOVE_IN orders whose container visit arrives on ``visit``."""
    return Order.objects.filter(order_type=Order.MOVE_IN, container_number__ib_carrier=visit)


def planned_discharge_count(visit):
    return visit_discharge_orders(visit).filter(status=Order.PLANNED).count()


def _container_number(order_id):
    """ISO container number of a discharge order (``None`` if it has none)."""
    order = Order.objects.select_related('container_number').filter(pk=order_id).first()
    if order is None or order.container_number is None:
        return None
    return order.container_number.container_number_id or None


@transaction.atomic
def release_all_planned_discharge(visit):
    """Release every PLANNED discharge order of ``visit`` (priority, then pk).

    Idempotent: with nothing left to release it returns ``order_ids == []``.
    The order rows are locked with ``of=('self',)`` so PostgreSQL never tries
    ``FOR UPDATE`` on the nullable side of the joined container visit.
    """
    planned = list(
        visit_discharge_orders(visit)
        .filter(status=Order.PLANNED)
        .select_for_update(of=('self',))
        .order_by('priority', 'pk')
        .values_list('pk', flat=True)
    )
    released = []
    for order_id in planned:
        try:
            release_order(order_id)
        except ValidationError as error:
            number = _container_number(order_id)
            who = f'Container {number} (order {order_id})' if number else f'Order {order_id}'
            raise ReleaseAllRefused(
                f'{who}: ' + '; '.join(error.messages),
                order_id=order_id, container_number=number,
            ) from error
        released.append(order_id)
    return ReleaseAllResult(
        order_ids=released,
        remaining_planned=planned_discharge_count(visit),
    )
