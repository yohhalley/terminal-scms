"""POL-11 FE: ``{% crane_plan_section crane_plan location visit %}``.

Renders the "Crane plan & work queues" section of the vessel visit discharge
list from the ``crane_plan`` dict (``services/crane_plan.py``), complete and
server-rendered, so it reads the same with JavaScript off. With JavaScript,
``static/crane_plan_live.js`` polls ``crane-plan.json`` and redraws the same markup.
"""

from django import template
from django.urls import reverse

from .. import crane_plan_ui
from ..services import crane_plan as crane_plan_service

register = template.Library()


@register.inclusion_tag('_crane_plan_section.html')
def crane_plan_section(plan, location, visit):
    stamp_time, stamp_zone = crane_plan_ui.server_stamp(location)
    return {
        'plan': plan,
        'view': crane_plan_ui.build_view(plan, location),
        'ui_config': crane_plan_ui.ui_config(location),
        'crane_column_label': crane_plan_ui.CRANE_COLUMN_LABEL,
        'unassigned_crane_label': crane_plan_ui.UNASSIGNED_CRANE_LABEL,
        'json_url': reverse('vessel_visit_crane_plan_json', args=[location.pk, visit.pk]),
        'stamp_time': stamp_time,
        'stamp_zone': stamp_zone,
        'page_size': crane_plan_service.DEFAULT_PAGE_SIZE,
    }
