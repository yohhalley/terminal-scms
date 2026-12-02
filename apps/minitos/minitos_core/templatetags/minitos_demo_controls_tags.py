"""POL-12 / POL-13 UI (D-101): the "Scenario & release controls" bar.

``{% discharge_demo_controls user location visit as dc %}`` returns what the
``_demo_controls.html`` partial needs: whether the user may release (the same
``can_manage_berth_plan`` check the POST endpoints use), the two endpoint URLs,
the visit status and the planned discharge count. Kept in its own module and
partial so the discharge list template only gains one ``{% include %}`` line.
"""

from django import template
from django.urls import reverse

from ..models import CarrierVisit
from ..services import terminal_capabilities
from ..services.discharge_release_all import planned_discharge_count

register = template.Library()


@register.simple_tag
def discharge_demo_controls(user, location, visit):
    can_manage = bool(
        user is not None
        and getattr(user, 'is_authenticated', False)
        and terminal_capabilities(user, location).get('can_manage_berth_plan')
    )
    config = {
        'can_manage': can_manage,
        'visit_status': visit.status,
        'visit_status_display': visit.get_status_display(),
        'in_operation': visit.status == CarrierVisit.IN_OPERATION,
    }
    if can_manage:
        config.update({
            'release_next_url': reverse('vessel_visit_release_next', args=[location.pk, visit.pk]),
            'release_all_url': reverse('vessel_visit_release_all', args=[location.pk, visit.pk]),
            'remaining_planned': planned_discharge_count(visit),
        })
    return config
