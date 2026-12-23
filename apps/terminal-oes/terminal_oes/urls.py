from django.contrib import admin
from django.urls import include, path

from uns_explorer import views as uns_explorer_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("uns/", uns_explorer_views.explorer_page, name="uns-explorer"),
    path("uns/api/", include("uns_explorer.urls")),
    path("", include("execution.urls")),
    path("analytics/api/graph/", include("knowledge_graph.urls")),
]
