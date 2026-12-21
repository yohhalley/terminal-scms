"""POL-13 / D-101: session endpoint behind the "Run scenario" button (MiniTOS side).

Kept in its own module so it does not overlap the POL-12 step-button views.
"""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from .models import CarrierVisit
from .services import visit_completion
from .services.discharge_release_all import (
    RELEASE_REFUSED, VISIT_NOT_IN_OPERATION, ReleaseAllRefused, planned_discharge_count,
    release_all_planned_discharge,
)
from .views import VESSEL_VISIT_PANEL_TYPES, _panel_location


@login_required(login_url='admin:login')
@require_POST
def vessel_visit_release_all_view(request, location_id, visit_id):
    """Release every remaining planned discharge order of one vessel visit.

    CSRF-protected session POST, gated by ``can_manage_berth_plan`` like the
    visit-status POST. The body is ignored (an empty body is fine).

    - 200 ``{released_count, order_ids, remaining_planned}``; idempotent, so a
      repeat answers ``released_count: 0`` and ``order_ids: []``.
    - 409 ``{reason: "visit_not_in_operation", visit_status, detail,
      released_count: 0, order_ids: [], remaining_planned}``: the visit is not
      closed (Work complete or Departed; D-131 allows release before In
      Operation); nothing was released.
    - 409 ``{reason: "release_refused", order_id, container_number, detail,
      released_count: 0, order_ids: [], remaining_planned}``: ``release_order``
      refused one order (for example no active route); nothing was released.
      ``detail`` names the container ("Container <number> (order <id>): ...").
    - 403: authenticated without ``can_manage_berth_plan``.
    - 404: unknown terminal, unknown visit, another terminal's visit, or not a
      vessel visit.
    - 405: not POST. 302: anonymous (login redirect).
    """
    location = _panel_location(request, location_id)
    visit = get_object_or_404(
        CarrierVisit, pk=visit_id, location=location, visit_type__in=VESSEL_VISIT_PANEL_TYPES,
    )
    if visit.status in visit_completion.CLOSED_VISIT_STATUSES:
        return JsonResponse(
            {
                'released_count': 0,
                'order_ids': [],
                'reason': VISIT_NOT_IN_OPERATION,
                'visit_status': visit.status,
                'detail': (
                    f'Visit {visit.name} is {visit.get_status_display()}; work instructions '
                    'cannot be released once the visit is Work complete or Departed.'
                ),
                'remaining_planned': planned_discharge_count(visit),
            },
            status=409,
        )
    try:
        result = release_all_planned_discharge(visit)
    except ReleaseAllRefused as error:
        return JsonResponse(
            {
                'released_count': 0,
                'order_ids': [],
                'reason': RELEASE_REFUSED,
                'order_id': error.order_id,
                'container_number': error.container_number,
                'detail': '; '.join(error.messages),
                'remaining_planned': planned_discharge_count(visit),
            },
            status=409,
        )
    return JsonResponse({
        'released_count': result.released_count,
        'order_ids': result.order_ids,
        'remaining_planned': result.remaining_planned,
    })
