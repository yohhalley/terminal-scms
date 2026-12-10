"""POL-14 (e): read-only MiniTOS probe for the 10-box end-to-end run.

Runs INSIDE the minitos container, fed on stdin to the Django shell:

    docker compose exec -T -e POL14E_PROBE=state minitos python manage.py shell \
        < tests/e2e/pol14_10box/minitos_probe.py

Reads only (no save, no service call). Prints one line ``POL14E_JSON {...}``:
the visit, every container visit of it (status, vessel slot, Discharged milestone
time discharged_at, yard position), every
discharge order (priority, status, from vessel slot, planned yard slot, released
and completed times) and the BLOCK01 slot use and slot-fill metadata.
"""
import json
import os

from minitos_core.models import (
    CarrierVisit, ContainerVisit, OperationalPosition, Order, Position, StorageGrid,
)

VISIT_NAME = os.environ.get("POL14E_VISIT", "V001").strip()
BLOCK_NAME = os.environ.get("POL14E_BLOCK", "BLOCK01").strip()
LABEL = os.environ.get("POL14E_PROBE", "state").strip()


def _slot(position):
    if position is None:
        return None
    return {
        "grid": position.pile.storage_grid.name,
        "bay": str(position.pile.get_bay_name()),
        "row": str(position.pile.get_row_name()),
        "tier": position.tier,
        "reserved": bool(position.is_reserved),
        "occupied": bool(position.is_occupied),
    }


def _iso(value):
    return value.isoformat() if value else None


def main():
    visit = CarrierVisit.objects.filter(name=VISIT_NAME).first()
    if visit is None:
        return {"ok": False, "probe": LABEL, "error": f"no visit {VISIT_NAME!r}"}
    stow_by_cv = {}
    for op in OperationalPosition.objects.filter(position_kind=OperationalPosition.VESSEL_SLOT):
        address = op.logical_address or {}
        if address.get("carrier_visit") == VISIT_NAME and address.get("container_visit_id"):
            stow_by_cv[int(address["container_visit_id"])] = str(address.get("stow") or "")
    containers = []
    for cv in (ContainerVisit.objects.filter(ib_carrier=visit)
               .select_related("container_number").order_by("pk")):
        position = (Position.objects.filter(container_visit=cv)
                    .select_related("pile__storage_grid").first())
        containers.append({
            "id": cv.pk,
            "box": str(cv.container_number.container_number) if cv.container_number_id else None,
            "category": cv.category,
            "status": cv.status,
            "current_che": cv.current_che_id,
            "in_terminal": bool(cv.container_number.is_in_terminal) if cv.container_number_id else None,
            "stow": stow_by_cv.get(cv.pk),
            "discharged_at": _iso(cv.discharged_at),
            "position": _slot(position),
        })
    orders = []
    for order in (Order.objects.filter(container_number__ib_carrier=visit, order_type=Order.MOVE_IN)
                  .select_related("container_number__container_number", "from_position",
                                  "to_position__stack_position__pile__storage_grid")
                  .order_by("priority", "pk")):
        from_address = (order.from_position.logical_address or {}) if order.from_position_id else {}
        stack = getattr(order.to_position, "stack_position", None) if order.to_position_id else None
        orders.append({
            "id": order.pk,
            "priority": order.priority,
            "status": order.status,
            "container_visit_id": order.container_number_id,
            "box": (str(order.container_number.container_number.container_number)
                    if order.container_number_id and order.container_number.container_number_id else None),
            "from_stow": str(from_address.get("stow") or ""),
            "to": _slot(stack),
            "released_at": _iso(order.released_at),
            "completed_at": _iso(order.completed_at),
        })
    grid = StorageGrid.objects.filter(name=BLOCK_NAME).select_related("layout_asset").order_by("-pk").first()
    block = None
    if grid is not None:
        positions = Position.objects.filter(pile__storage_grid=grid)
        block = {
            "name": grid.name,
            "metadata": grid.layout_asset.metadata if grid.layout_asset_id else None,
            "positions": positions.count(),
            "reserved": positions.filter(is_reserved=True).count(),
            "occupied": positions.filter(is_occupied=True).count(),
        }
    return {
        "ok": True, "probe": LABEL,
        "visit": {"name": visit.name, "status": visit.status},
        "containers": containers, "orders": orders, "block": block,
    }


print("POL14E_JSON " + json.dumps(main(), sort_keys=True, default=str))
