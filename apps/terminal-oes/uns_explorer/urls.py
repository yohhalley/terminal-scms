from django.urls import path

from . import views

app_name = "uns_explorer"

urlpatterns = [
    path("snapshot.json", views.snapshot, name="snapshot"),
    path("topics/messages.json", views.messages, name="topic-messages"),
]
