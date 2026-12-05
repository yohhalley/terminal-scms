"""
URL configuration for minitos_site project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from minitos_core.views_auto_run import vessel_visit_release_all_view
from rest_framework.urlpatterns import format_suffix_patterns
from minitos_core.views import (
    berth_plan_view, che_editor_view, landing_page, terminal_browser_view,
    terminal_editor_view, terminal_inventory_json, terminal_inventory_view,
    vessel_visit_crane_plan_json, vessel_visit_discharge_list_live_view,
    vessel_visit_discharge_list_view, vessel_visit_panel_live_view,
    vessel_visit_panel_view, vessel_visit_release_next_view,
    vessel_visit_transition_view,
)


urlpatterns = [
    path('', landing_page, name='landing'),
    path('terminal-browser/', terminal_browser_view, name='terminal_browser'),
    path('terminal-editor/', terminal_browser_view, name='location_select'),
    path('terminal-editor/new/', terminal_editor_view, name='terminal_editor_new'),
    path('terminal-editor/<int:location_id>/', terminal_editor_view, name='terminal_editor'),
    path('terminals/<int:location_id>/equipment/', che_editor_view, name='che_editor'),
    path('che-editor/<int:location_id>/', che_editor_view, name='che_editor_legacy'),
    path('terminals/<int:location_id>/berth-plan/', berth_plan_view, name='berth_plan'),
    path('terminal-editor/<int:location_id>/berth-plan/', berth_plan_view, name='berth_plan_legacy'),
    path('terminals/<int:location_id>/vessel-visits/', vessel_visit_panel_view, name='vessel_visit_panel'),
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/status/',
        vessel_visit_transition_view, name='vessel_visit_transition',
    ),
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/discharge-list/',
        vessel_visit_discharge_list_view, name='vessel_visit_discharge_list',
    ),
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/release-next.json',
        vessel_visit_release_next_view, name='vessel_visit_release_next',
    ),
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/crane-plan.json',
        vessel_visit_crane_plan_json, name='vessel_visit_crane_plan_json',
    ),
    # POL-4: live rows polled by the panel and the discharge list.
    path(
        'terminals/<int:location_id>/vessel-visits/live/',
        vessel_visit_panel_live_view, name='vessel_visit_panel_live',
    ),
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/discharge-list/live/',
        vessel_visit_discharge_list_live_view, name='vessel_visit_discharge_list_live',
    ),
    path('terminals/<int:location_id>/inventory.json', terminal_inventory_json, name='terminal_inventory_json'),
    path('terminals/<int:location_id>/inventory/', terminal_inventory_view, name='terminal_inventory'),
    path('api_auth/', include('rest_framework.urls')),
    path('minitos_core/', include('minitos_core.urls')),
    path('admin/', admin.site.urls),
    # POL-13 / D-101: "Run scenario" releases the whole discharge of a visit.
    path(
        'terminals/<int:location_id>/vessel-visits/<int:visit_id>/release-all.json',
        vessel_visit_release_all_view, name='vessel_visit_release_all',
    ),
]
