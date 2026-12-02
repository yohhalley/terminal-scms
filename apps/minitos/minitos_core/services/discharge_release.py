"""Release the next planned discharge order (import_v1 step and POL-12).

``release-discharge`` and the session ``release-next.json`` endpoint share this
helper so the CLI and the browser button apply the same selection and call
``release_order`` (outbox, route checks, idempotent re-release).
"""

from dataclasses import dataclass

from django.db import transaction

from minitos_core.models import Order
from minitos_core.services.order_execution import release_order


NO_PLANNED_ORDERS = 'no_planned_orders'
ORDER_NOT_FOUND = 'order_not_found'


@dataclass
class ReleaseNextResult:
    released: bool
    order: Order | None = None
    reason: str | None = None
    remaining_planned: int = 0
    detail: str | None = None


def discharge_orders(*, visit=None, work_queue_name=None, work_queue_id=None):
    """MOVE_IN orders for a visit and/or work queue, in dispatch order."""
    orders = Order.objects.filter(order_type=Order.MOVE_IN)
    if visit is not None:
        orders = orders.filter(container_number__ib_carrier=visit)
    if work_queue_name is not None:
        orders = orders.filter(work_queue__name=work_queue_name)
    if work_queue_id is not None:
        orders = orders.filter(work_queue_id=work_queue_id)
    return orders


def container_number_for(order):
    visit = order.container_number
    if visit is None:
        return None
    unit = getattr(visit, 'container_number', None)
    if unit is not None and getattr(unit, 'container_number', None):
        return unit.container_number
    return visit.container_number_id


def _planned_count(orders):
    return orders.filter(status=Order.PLANNED).count()


def _lock_orders(orders):
    # of=('self',) so PostgreSQL does not refuse FOR UPDATE on the nullable
    # side of an outer join (work_queue / container_number). SQLite ignores
    # select_for_update, so this stays a no-op in settings_test.
    return orders.select_for_update(of=('self',))


def _reload(order):
    return Order.objects.select_related(
        'work_queue', 'container_number__container_number',
    ).get(pk=order.pk)


@transaction.atomic
def release_next_planned_discharge(
    *, visit=None, work_queue_name=None, work_queue_id=None, order_id=None,
):
    """Release the next (or explicit) planned discharge order.

    Selection matches ``import_v1.release_discharge``: lowest ``priority``,
    then ``pk``. ``release_order`` is idempotent when the explicit order is
    already released. Returns ``released=False`` with ``no_planned_orders`` or
    ``order_not_found`` instead of raising, so the HTTP endpoint can answer
    200/404 without inventing a second selection path.
    """
    orders = discharge_orders(
        visit=visit, work_queue_name=work_queue_name, work_queue_id=work_queue_id,
    )
    if order_id is not None:
        order = _lock_orders(orders).filter(pk=order_id).first()
        if order is None:
            return ReleaseNextResult(
                released=False,
                reason=ORDER_NOT_FOUND,
                remaining_planned=_planned_count(orders),
                detail=f'Order {order_id} is not a discharge order of this visit.',
            )
        released = _reload(release_order(order.pk))
        return ReleaseNextResult(
            released=True,
            order=released,
            remaining_planned=_planned_count(orders),
        )

    order = (
        _lock_orders(orders)
        .filter(status=Order.PLANNED)
        .order_by('priority', 'pk')
        .first()
    )
    if order is None:
        return ReleaseNextResult(
            released=False,
            reason=NO_PLANNED_ORDERS,
            remaining_planned=0,
            detail='No planned discharge order is left to release on this visit.',
        )
    released = _reload(release_order(order.pk))
    return ReleaseNextResult(
        released=True,
        order=released,
        remaining_planned=_planned_count(orders),
    )
