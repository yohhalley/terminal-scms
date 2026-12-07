"""POL-14 (b): "Run scenario (Release all)" for the live 10-box harness.

Runs INSIDE the minitos container, fed on stdin to the Django shell:

    docker compose exec -T minitos python manage.py shell < tests/live/minitos_release_all.py

Calls the same service as the discharge-list button
(``release_all_planned_discharge``, POST .../release-all.json) for visit
POL14_VISIT (default V001), without the console login. Prints one line
``POL14_JSON {...}``: visit status, how many orders were released, how many
are still planned, and how many discharge orders the visit has.
"""
import json
import os

from django.core.exceptions import ValidationError

from minitos_core.models import CarrierVisit
from minitos_core.services.discharge_release_all import (
    release_all_planned_discharge, visit_discharge_orders,
)

VISIT_NAME = os.environ.get("POL14_VISIT", "V001").strip()


def main():
    visit = CarrierVisit.objects.filter(name=VISIT_NAME).first()
    if visit is None:
        return {"ok": False, "error": f"no visit {VISIT_NAME!r}; run scenario-reset"}
    out = {"ok": True, "visit": visit.name, "visit_status": visit.status}
    if visit.status != CarrierVisit.IN_OPERATION:
        out.update(ok=False, error=f"visit {visit.name} is {visit.status}, not InOperation")
        return out
    try:
        result = release_all_planned_discharge(visit)
    except ValidationError as error:
        out.update(ok=False, error="; ".join(error.messages))
        return out
    out.update(
        released_count=result.released_count,
        order_ids=result.order_ids,
        remaining_planned=result.remaining_planned,
        discharge_orders=visit_discharge_orders(visit).count(),
    )
    return out


print("POL14_JSON " + json.dumps(main(), sort_keys=True, default=str))
