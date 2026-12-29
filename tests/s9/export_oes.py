"""Read-only S9 export, fed on stdin to the terminal-oes Django shell.

Calls the same read-only views as the OES analytics and spreader endpoints,
with an unsaved in-memory user, so no account or credential has to be created.
S9_EXPORT=spreader captures spreader payloads; S9_EXPORT=analytics exports KPIs.
"""
import json
import os

from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import resolve

from execution.models import EquipmentState
from execution.services.spreader_profile import spreader_kind

factory = RequestFactory()
user = get_user_model()(username="s9-export", is_active=True, is_staff=True, is_superuser=True)


def get(path, params=None):
    request = factory.get(path, data=params or {})
    request.user = user
    match = resolve(path)
    response = match.func(request, *match.args, **match.kwargs)
    if response.status_code != 200:
        body = response.content.decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"GET {path} returned {response.status_code}: {body}")
    return json.loads(response.content)


def spreader(full):
    since = json.loads(os.environ.get("S9_SINCE", "{}"))
    out = {}
    equipment = EquipmentState.objects.select_related("site", "simulation_session").order_by("name")
    for item in equipment:
        if spreader_kind(item) is None:
            continue
        params = {}
        last = since.get(str(item.pk))
        if not full and last is not None:
            params["since_sim_ms"] = str(last)
        out[item.name] = get(f"/equipment/{item.pk}/spreader.json", params)
    return out


def analytics():
    epoch = os.environ["S9_RESET_EPOCH"]
    visits = get("/analytics/api/visits.json", {"reset_epoch": epoch})
    actual = visits.get("reset_epoch")
    out = {"visits": visits, "kpis": {}, "timelines": {}}
    if actual and actual != epoch:
        raise RuntimeError(f"Historian epoch {actual} does not match run epoch {epoch}")
    for visit in visits.get("visits", []):
        vid = str(visit["carrier_visit_id"])
        out["kpis"][vid] = get("/analytics/api/kpis.json", {"carrier_visit": vid, "reset_epoch": epoch})
        out["timelines"][vid] = get(f"/analytics/api/visits/{vid}/timeline.json", {"reset_epoch": epoch})
    return out


action = os.environ.get("S9_EXPORT", "spreader")
if action == "spreader":
    result = spreader(False)
elif action == "spreader-full":
    result = spreader(True)
elif action == "analytics":
    result = analytics()
else:
    raise SystemExit(f"unknown S9_EXPORT: {action}")
print("S9_JSON " + json.dumps(result, default=str))
