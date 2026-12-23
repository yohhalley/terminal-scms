from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("uns/api/", include("uns_explorer.urls")),
    path("", include("execution.urls")),
    path("analytics/api/graph/", include("knowledge_graph.urls")),
]

