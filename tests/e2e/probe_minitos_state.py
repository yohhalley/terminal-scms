"""UNS current-state suite (Plan 1 QA): read-only MiniTOS state probe.

Runs INSIDE the minitos container, fed on stdin to the Django shell:

    docker compose exec -T -e UNS_SITE_CODE=test-terminal minitos \
        python manage.py shell < tests/e2e/probe_minitos_state.py

Reads only (no save, no service call). Prints one line
``UNS_MINITOS_JSON {...}`` with the current reset epoch (QA M2
ScenarioResetEpoch), the Site, every carrier visit and container visit of the
Site's location, and every order of the location's work queues (plus orders
without a work queue whose container visit belongs to the location).
"""
import json
import os

from django.db.models import Q

from minitos_core.models import CarrierVisit, ContainerVisit, Order, ScenarioResetEpoch, Site

SITE_CODE = os.environ.get("UNS_SITE_CODE", "test-terminal").strip()


def main():
    epoch_row = ScenarioResetEpoch.objects.order_by("-pk").first()
    reset_epoch = epoch_row.epoch if epoch_row else None
    site = Site.objects.select_related("enterprise", "location").filter(code=SITE_CODE).first()
    if site is None:
        return {"ok": False, "error": f"no Site with code {SITE_CODE!r}", "reset_epoch": reset_epoch}
    location_id = site.location_id
    carrier_visits = [
        {"id": v.pk, "name": v.name, "status": v.status, "visit_type": v.visit_type}
        for v in CarrierVisit.objects.filter(location_id=location_id).order_by("pk")
    ]
    container_visits = [
        {"id": cv.pk, "status": cv.status, "category": cv.category}
        for cv in ContainerVisit.objects.filter(location_id=location_id).order_by("pk")
    ]
    orders = [
        {"id": o.pk, "status": o.status, "order_type": o.order_type}
        for o in Order.objects.filter(
            Q(work_queue__location_id=location_id)
            | Q(work_queue__isnull=True, container_number__location_id=location_id)
        ).order_by("pk")
    ]
    return {
        "ok": True,
        "reset_epoch": reset_epoch,
        "reset_epoch_scenario": epoch_row.scenario if epoch_row else None,
        "site": {
            "id": str(site.pk),
            "code": site.code,
            "enterprise_code": site.enterprise.code,
            "location_id": location_id,
            "lifecycle_status": site.lifecycle_status,
        },
        "carrier_visits": carrier_visits,
        "container_visits": container_visits,
        "orders": orders,
    }


print("UNS_MINITOS_JSON " + json.dumps(main(), sort_keys=True, default=str))
