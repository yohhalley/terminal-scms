from django.urls import include, path
from django.contrib.auth import views as auth_views
from rest_framework.routers import DefaultRouter

from .views import (
    EquipmentCommandViewSet,
    EquipmentStateViewSet,
    EnterpriseProjectionViewSet,
    ExecutionOrderViewSet,
    SimulationSessionViewSet,
    SiteProjectionViewSet,
    dispatch_next_step,
    equipment_console,
    equipment_live,
    equipment_live_detail,
    equipment_spreader_detail,
    health,
    simulation_console,
)

from .analytics_views import (
    analytics_kpis,
    analytics_page,
    analytics_visit_timeline,
    analytics_visits,
    kg_page,
)
from .auto_dispatch_views import equipment_auto_dispatch

router = DefaultRouter()
router.register("orders", ExecutionOrderViewSet, basename="execution-order")
router.register("equipment", EquipmentStateViewSet, basename="equipment-state")
router.register("commands", EquipmentCommandViewSet, basename="equipment-command")
router.register("enterprises", EnterpriseProjectionViewSet, basename="enterprise-projection")
router.register("sites", SiteProjectionViewSet, basename="site-projection")
router.register(
    "simulation-sessions", SimulationSessionViewSet, basename="simulation-session",
)

urlpatterns = [
    path("", equipment_console, name="equipment-console"),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("equipment/live.json", equipment_live, name="equipment-live"),
    path(
        "equipment/<int:equipment_id>/live.json",
        equipment_live_detail,
        name="equipment-live-detail",
    ),
    path(
        "equipment/<int:equipment_id>/spreader.json",
        equipment_spreader_detail,
        name="equipment-spreader-detail",
    ),
    path("equipment/", equipment_console, name="equipment-console-list"),
    path("equipment/dispatch-next.json", dispatch_next_step, name="equipment-dispatch-next"),
    path("simulations/", simulation_console, name="simulation-console"),
    path("health/", health, name="health"),
    path("api/", include(router.urls)),
    # POL-13 / D-101: auto-dispatch ("Run scenario") switch and status.
    path(
        "equipment/auto-dispatch.json", equipment_auto_dispatch,
        name="equipment-auto-dispatch",
    ),
    # D-134 Slice 4: read-only Analytics Ops KPI & Knowledge Graph UI pages.
    path("analytics/", analytics_page, name="analytics-console"),
    path("kg/", kg_page, name="kg-browser"),
    # D-134 Slice 2: read-only Analytics / Ops KPI JSON endpoints.
    path("analytics/api/visits.json", analytics_visits, name="analytics-visits"),
    path("analytics/api/kpis.json", analytics_kpis, name="analytics-kpis"),
    path(
        "analytics/api/visits/<int:carrier_visit_id>/timeline.json",
        analytics_visit_timeline,
        name="analytics-visit-timeline",
    ),
]
