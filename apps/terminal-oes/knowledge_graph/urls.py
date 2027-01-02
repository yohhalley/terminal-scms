from django.urls import path

from . import views

urlpatterns = [
    path("summary.json", views.graph_summary, name="kg-summary"),
    path("subgraph.json", views.graph_subgraph, name="kg-subgraph"),
    path("search.json", views.graph_search, name="kg-search"),
    path("neighbourhood.json", views.graph_neighbourhood, name="kg-neighbourhood"),
    path(
        "containers/<int:container_visit_id>/delays.json",
        views.graph_container_delays,
        name="kg-container-delays",
    ),
    path(
        "containers/<int:container_visit_id>/custody.json",
        views.graph_container_custody,
        name="kg-container-custody",
    ),
]
