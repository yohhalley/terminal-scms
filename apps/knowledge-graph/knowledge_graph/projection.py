"""Pure, deterministic D-133 graph projection from TimescaleDB Historian rows.

Builds the current-state + custody-chain snapshot for a single reset_epoch:
- Core D-075 labels: Vessel, Visit, Container, CHE, Move, Delay, Process.
- SME #63 step node: Move -[:PART_OF]-> ProcessStep -[:OF]-> Process.
- Cross-machine wait attribution (D-140 1B, SME plan §5):
  * TT at_source_waiting (B5)      -> owned by TT, caused by QC on the order
  * TT at_destination_waiting (B7) -> owned by TT, caused by RTG on the order
  * QC waiting_for_tt (QC_WAIT_TT) -> owned by QC, caused by TT on the order
  * RTG waiting_for_tt (RTG_WAIT_TT) -> owned by RTG, caused by TT on the order
- Simulator failures & synthetic skips (D-061/D-062, #63):
  * step_skipped -> category="synthetic_skip", is_simulator_failure=True, synthetic=True, excluded=True
  * leg_failed / order_failed / handoff_exception / leg_exception ->
    category="simulator_failure", is_simulator_failure=True, synthetic=False, excluded=True
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .cypher import normalize_container_number, validate_reset_epoch
from .schema import D133_NODE_LABELS, EDGE_TYPES

SIM_FAILURE_EVENTS: frozenset[str] = frozenset({
    "leg_failed",
    "order_failed",
    "handoff_exception",
    "leg_exception",
})

TT_WAIT_BUCKETS: dict[str, tuple[str, str, str]] = {
    "at_source_waiting": ("B5", "wait_at_qc", "qc"),
    "at_destination_waiting": ("B7", "wait_at_rtg", "rtg"),
}


def _clean_str(value: Any, max_len: int = 128) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    return text[:max_len]


def _normalize_projected_container(value: Any) -> str:
    if value is None:
        return ""
    return normalize_container_number(str(value).replace("\x00", ""))[:64]


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_bool(value: Any) -> bool:
    return bool(value)


def _node_key(reset_epoch: str, kind: str, entity_id: str | int) -> str:
    return f"{reset_epoch}:{kind}:{entity_id}"


def _infer_che_role(che_name: str, step_kind: str = "") -> str:
    upper = che_name.upper()
    if upper.startswith(("QC", "STS")):
        return "qc"
    if upper.startswith(("RTG", "ASC", "RMG")):
        return "rtg"
    if upper.startswith(("TT", "YT", "AGV")):
        return "tt"
    if upper.startswith(("SC", "SHC")):
        return "sc"
    if step_kind.startswith("qc"):
        return "qc"
    if step_kind.startswith("rtg"):
        return "rtg"
    if step_kind.startswith("tt"):
        return "tt"
    return "unknown"


def _normalize_step_kind(raw: str | None, *, che_name: str = "", sequence: int | None = None) -> str:
    upper = (raw or "").upper()
    if "QC" in upper or "STS" in upper:
        return "qc_discharge"
    if "RTG" in upper or "GROUND" in upper or "YARD" in upper:
        return "rtg_ground"
    if "TT" in upper or "TRANSPORT" in upper or "TRUCK" in upper:
        return "tt_transport"
    role = _infer_che_role(che_name)
    if role == "qc":
        return "qc_discharge"
    if role == "rtg":
        return "rtg_ground"
    if role == "tt":
        return "tt_transport"
    if sequence == 1:
        return "qc_discharge"
    if sequence == 3:
        return "rtg_ground"
    return "tt_transport"


@dataclass(frozen=True)
class GraphSnapshot:
    reset_epoch: str
    nodes: tuple[dict[str, Any], ...]
    edges: tuple[dict[str, str], ...]
    digest: str

    def nodes_by_label(self, label: str) -> list[dict[str, Any]]:
        return [n for n in self.nodes if n["label"] == label]

    def to_dict(self) -> dict[str, Any]:
        return {
            "reset_epoch": self.reset_epoch,
            "digest": self.digest,
            "nodes": list(self.nodes),
            "edges": list(self.edges),
        }


def _parse_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (str, bytes)):
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _iso_str(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return _clean_str(value, 64)


def project_epoch_snapshot(
    reset_epoch: str,
    uns_events: list[dict[str, Any]],
    che_transitions: list[dict[str, Any]],
) -> GraphSnapshot:
    """Project Historian events & CHE transitions into a deterministic D-133 GraphSnapshot."""
    epoch = validate_reset_epoch(reset_epoch)

    # Strictly filter to the target reset_epoch (scenario-reset isolation).
    epoch_events = [row for row in uns_events if row.get("reset_epoch") == epoch]
    epoch_transitions = [row for row in che_transitions if row.get("reset_epoch") == epoch]

    # Deterministic processing order regardless of input arrival order.
    epoch_events.sort(
        key=lambda r: (
            _safe_int(r.get("sim_time_ms")) if _safe_int(r.get("sim_time_ms")) is not None else -1,
            _iso_str(r.get("occurred_at")),
            _clean_str(r.get("event_id"), 64),
        )
    )
    epoch_transitions.sort(
        key=lambda r: (
            _safe_int(r.get("che_id")) or 0,
            _safe_int(r.get("sim_time_ms")) if _safe_int(r.get("sim_time_ms")) is not None else -1,
            _safe_int(r.get("sim_event_seq")) if _safe_int(r.get("sim_event_seq")) is not None else -1,
            _iso_str(r.get("occurred_at")),
            _clean_str(r.get("event_id"), 64),
        )
    )

    vessels: dict[str, dict[str, Any]] = {}
    visits: dict[str, dict[str, Any]] = {}
    containers: dict[str, dict[str, Any]] = {}
    ches: dict[str, dict[str, Any]] = {}
    processes: dict[str, dict[str, Any]] = {}
    process_steps: dict[str, dict[str, Any]] = {}
    moves: dict[str, dict[str, Any]] = {}
    delays: dict[str, dict[str, Any]] = {}
    edges: set[tuple[str, str, str]] = set()

    # Lookup tables derived across events.
    order_to_container: dict[int, int] = {}
    order_to_visit: dict[int, int] = {}
    leg_to_step_kind: dict[int, str] = {}
    order_role_to_che: dict[tuple[int, str], tuple[int, str]] = {}
    container_to_visit: dict[int, int] = {}

    def ensure_che(che_id: int | None, che_name: str = "", role_hint: str = "") -> str | None:
        if che_id is None:
            return None
        key = _node_key(epoch, "che", che_id)
        cleaned_name = _clean_str(che_name, 64)
        node = ches.get(key)
        if node is None:
            role = role_hint or _infer_che_role(cleaned_name)
            node = {
                "key": key,
                "label": "CHE",
                "reset_epoch": epoch,
                "che_id": che_id,
                "che_name": cleaned_name or f"CHE-{che_id}",
                "role": role,
                "current_state": "",
                "last_sim_time_ms": None,
            }
            ches[key] = node
        else:
            if cleaned_name and node["che_name"].startswith("CHE-"):
                node["che_name"] = cleaned_name
            if node["role"] == "unknown":
                inferred = role_hint or _infer_che_role(node["che_name"])
                if inferred != "unknown":
                    node["role"] = inferred
        return key

    def ensure_visit_and_vessel(
        carrier_visit_id: int | None,
        *,
        vessel_code: str = "",
        vessel_name: str = "",
        status: str = "",
        revision: int | None = None,
        sim_time_ms: int | None = None,
    ) -> tuple[str | None, str | None]:
        if carrier_visit_id is None:
            return None, None
        v_key = _node_key(epoch, "visit", carrier_visit_id)
        v_node = visits.get(v_key)
        if v_node is None:
            v_node = {
                "key": v_key,
                "label": "Visit",
                "reset_epoch": epoch,
                "carrier_visit_id": carrier_visit_id,
                "visit_code": _clean_str(vessel_code, 64) or f"V{carrier_visit_id:03d}",
                "status": _clean_str(status, 40),
                "revision": revision if revision is not None else -1,
                "last_sim_time_ms": sim_time_ms,
            }
            visits[v_key] = v_node
        else:
            if vessel_code:
                v_node["visit_code"] = _clean_str(vessel_code, 64)
            rev = revision if revision is not None else -1
            if rev >= v_node["revision"] and status:
                v_node["status"] = _clean_str(status, 40)
                v_node["revision"] = rev
            if sim_time_ms is not None and (
                v_node["last_sim_time_ms"] is None or sim_time_ms >= v_node["last_sim_time_ms"]
            ):
                v_node["last_sim_time_ms"] = sim_time_ms

        vs_code = _clean_str(vessel_code or v_node["visit_code"], 64)
        vs_name = _clean_str(vessel_name or vs_code, 128)
        vs_key = _node_key(epoch, "vessel", carrier_visit_id)
        vs_node = vessels.get(vs_key)
        if vs_node is None:
            vs_node = {
                "key": vs_key,
                "label": "Vessel",
                "reset_epoch": epoch,
                "carrier_visit_id": carrier_visit_id,
                "code": vs_code,
                "name": vs_name,
            }
            vessels[vs_key] = vs_node
        else:
            if vessel_name:
                vs_node["name"] = vs_name
            if vessel_code:
                vs_node["code"] = vs_code
        edges.add((v_key, "OF_VESSEL", vs_key))
        return v_key, vs_key

    def ensure_process_and_step(carrier_visit_id: int | None, step_kind: str) -> tuple[str, str]:
        visit_token = str(carrier_visit_id) if carrier_visit_id is not None else "unknown"
        p_key = _node_key(epoch, "process", f"vessel_discharge:{visit_token}")
        if p_key not in processes:
            processes[p_key] = {
                "key": p_key,
                "label": "Process",
                "reset_epoch": epoch,
                "process_type": "vessel_discharge",
                "carrier_visit_id": carrier_visit_id,
            }
        if carrier_visit_id is not None:
            v_key, _ = ensure_visit_and_vessel(carrier_visit_id)
            if v_key:
                edges.add((p_key, "FOR_VISIT", v_key))
        ps_key = _node_key(epoch, "process_step", f"{visit_token}:{step_kind}")
        if ps_key not in process_steps:
            process_steps[ps_key] = {
                "key": ps_key,
                "label": "ProcessStep",
                "reset_epoch": epoch,
                "step_kind": step_kind,
                "process_type": "vessel_discharge",
                "carrier_visit_id": carrier_visit_id,
            }
        edges.add((ps_key, "OF", p_key))
        return p_key, ps_key

    def ensure_container(
        container_visit_id: int | None,
        *,
        container_number: str = "",
        carrier_visit_id: int | None = None,
    ) -> str | None:
        if container_visit_id is None:
            return None
        c_key = _node_key(epoch, "container", container_visit_id)
        cleaned_num = _normalize_projected_container(container_number)
        node = containers.get(c_key)
        if node is None:
            node = {
                "key": c_key,
                "label": "Container",
                "reset_epoch": epoch,
                "container_visit_id": container_visit_id,
                "container_number": cleaned_num,
                "carrier_visit_id": carrier_visit_id,
                "status": "",
                "revision": -1,
                "current_che_id": None,
                "current_che_name": "",
                "yard_position_id": None,
                "last_event": "",
                "last_sim_time_ms": None,
                "synthetic": False,
                "discharged": False,
            }
            containers[c_key] = node
        else:
            if cleaned_num and not node["container_number"]:
                node["container_number"] = cleaned_num
            if carrier_visit_id is not None and node["carrier_visit_id"] is None:
                node["carrier_visit_id"] = carrier_visit_id
        effective_visit = carrier_visit_id or node["carrier_visit_id"] or container_to_visit.get(container_visit_id)
        if effective_visit is not None:
            container_to_visit[container_visit_id] = effective_visit
            node["carrier_visit_id"] = effective_visit
            v_key, _ = ensure_visit_and_vessel(effective_visit)
            if v_key:
                edges.add((c_key, "ARRIVES_ON", v_key))
        return c_key

    def record_order_che(order_id: int | None, che_id: int | None, che_name: str, step_kind: str = "") -> None:
        if order_id is None or che_id is None:
            return
        role = _infer_che_role(che_name, step_kind)
        if role in {"qc", "tt", "rtg"}:
            order_role_to_che[(order_id, role)] = (che_id, _clean_str(che_name, 64))

    container_custody_events: dict[int, list[dict[str, Any]]] = defaultdict(list)
    _YARD_GROUNDED_STATUSES = frozenset({"InYard", "Completed", "Departed"})
    _CUSTODY_KIND_ORDER = {"pickup": 0, "transfer": 1, "drop": 2, "yard_status": 3}

    # Pass 1: collect order/visit/container/leg/CHE mappings from UNS events.
    for row in epoch_events:
        schema = _clean_str(row.get("schema"), 80)
        payload = _parse_payload(row.get("payload"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if schema == "scms.order.released.v1":
            order_obj = data.get("order") if isinstance(data.get("order"), dict) else {}
            order_id = _safe_int(row.get("order_id")) or _safe_int(order_obj.get("id"))
            c_visit_id = _safe_int(row.get("container_visit_id")) or _safe_int(order_obj.get("container_number"))
            c_unit_no = _normalize_projected_container(order_obj.get("container_unit_number"))
            cv_ids = row.get("carrier_visit_ids") or order_obj.get("carrier_visit_ids") or []
            carrier_visit_id = _safe_int(cv_ids[0]) if isinstance(cv_ids, list) and cv_ids else None
            if order_id is not None and c_visit_id is not None:
                order_to_container[order_id] = c_visit_id
            if order_id is not None and carrier_visit_id is not None:
                order_to_visit[order_id] = carrier_visit_id
            if c_visit_id is not None and carrier_visit_id is not None:
                container_to_visit[c_visit_id] = carrier_visit_id
            ensure_visit_and_vessel(carrier_visit_id)
            ensure_container(c_visit_id, container_number=c_unit_no, carrier_visit_id=carrier_visit_id)
            legs = data.get("legs") if isinstance(data.get("legs"), list) else []
            for leg in legs:
                if not isinstance(leg, dict):
                    continue
                lid = _safe_int(leg.get("id"))
                if lid is not None:
                    step_kind = _normalize_step_kind(
                        leg.get("leg_kind"),
                        sequence=_safe_int(leg.get("sequence")),
                    )
                    leg_to_step_kind[lid] = step_kind
                    ensure_process_and_step(carrier_visit_id, step_kind)

        elif schema == "scms.visit.status_changed.v1":
            agg = payload.get("aggregate") if isinstance(payload.get("aggregate"), dict) else {}
            entity_type = _clean_str(row.get("entity_type") or data.get("entity_type") or agg.get("type"), 40)
            entity_id = _safe_int(row.get("entity_id") or data.get("entity_id") or agg.get("id"))
            revision = _safe_int(row.get("revision") or agg.get("revision"))
            to_status = _clean_str(data.get("to_status") or row.get("event_name"), 40)
            sim_ms = _safe_int(row.get("sim_time_ms") or data.get("sim_time_ms"))
            if entity_type == "carrier_visit" and entity_id is not None:
                cv_meta = data.get("carrier_visit") if isinstance(data.get("carrier_visit"), dict) else {}
                ensure_visit_and_vessel(
                    entity_id,
                    vessel_code=_clean_str(data.get("entity_code"), 64),
                    vessel_name=_clean_str(cv_meta.get("vessel_name"), 128),
                    status=to_status,
                    revision=revision,
                    sim_time_ms=sim_ms,
                )
            elif entity_type == "container_visit" and entity_id is not None:
                cv_meta = data.get("container_visit") if isinstance(data.get("container_visit"), dict) else {}
                ib = cv_meta.get("ib_carrier") if isinstance(cv_meta.get("ib_carrier"), dict) else {}
                carrier_visit_id = _safe_int(ib.get("id"))
                ib_name = _clean_str(ib.get("name"), 64)
                if carrier_visit_id is not None:
                    ensure_visit_and_vessel(carrier_visit_id, vessel_code=ib_name)
                c_key = ensure_container(
                    entity_id,
                    container_number=_normalize_projected_container(cv_meta.get("container_number") or data.get("entity_code")),
                    carrier_visit_id=carrier_visit_id,
                )
                if c_key:
                    node = containers[c_key]
                    rev = revision if revision is not None else -1
                    if rev >= node["revision"] and to_status:
                        node["status"] = to_status
                        node["revision"] = rev
                    if _clean_str(data.get("milestone"), 40) == "Discharged":
                        node["discharged"] = True
                    if to_status in _YARD_GROUNDED_STATUSES:
                        container_custody_events[entity_id].append({
                            "kind": "yard_status",
                            "status": to_status,
                            "sim_time_ms": sim_ms,
                            "occurred_at": _iso_str(row.get("occurred_at") or data.get("occurred_at")),
                            "event_id": _clean_str(row.get("event_id") or payload.get("event_id"), 64),
                        })
                    if _safe_bool(data.get("synthetic")):
                        node["synthetic"] = True
                    if sim_ms is not None and (
                        node["last_sim_time_ms"] is None or sim_ms >= node["last_sim_time_ms"]
                    ):
                        node["last_sim_time_ms"] = sim_ms

        elif schema == "scms.execution.event.v1":
            order_id = _safe_int(row.get("order_id") or data.get("order_id"))
            c_visit_id = _safe_int(row.get("container_visit_id") or data.get("container_visit_id"))
            if order_id is not None and c_visit_id is not None:
                order_to_container[order_id] = c_visit_id
            che_id = _safe_int(row.get("che_id") or data.get("che_id"))
            che_name = _clean_str(data.get("che_name"), 64)
            from_che_id = _safe_int(data.get("from_che_id"))
            from_che_name = _clean_str(data.get("from_che_name"), 64)
            to_che_id = _safe_int(data.get("to_che_id"))
            to_che_name = _clean_str(data.get("to_che_name"), 64)
            if che_id is not None:
                ensure_che(che_id, che_name)
                record_order_che(order_id, che_id, che_name)
            if from_che_id is not None:
                ensure_che(from_che_id, from_che_name)
                record_order_che(order_id, from_che_id, from_che_name)
            if to_che_id is not None:
                ensure_che(to_che_id, to_che_name)
                record_order_che(order_id, to_che_id, to_che_name)

    # Also register CHEs seen only in che_state_transition.
    for tr in epoch_transitions:
        che_id = _safe_int(tr.get("che_id"))
        che_name = _clean_str(tr.get("che_name"), 64)
        order_id = _safe_int(tr.get("order_id"))
        che_key = ensure_che(che_id, che_name)
        if che_key:
            node = ches[che_key]
            sim_ms = _safe_int(tr.get("sim_time_ms"))
            if sim_ms is not None and (node["last_sim_time_ms"] is None or sim_ms >= node["last_sim_time_ms"]):
                node["last_sim_time_ms"] = sim_ms
                node["current_state"] = _clean_str(tr.get("work_state"), 64)
        record_order_che(order_id, che_id, che_name)

    # Pass 2: build Move custody chain & skip/failure Delay nodes from execution events.
    container_moves: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for row in epoch_events:
        if _clean_str(row.get("schema"), 80) != "scms.execution.event.v1":
            continue
        payload = _parse_payload(row.get("payload"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        event_name = _clean_str(row.get("event_name") or data.get("event"), 64)
        order_id = _safe_int(row.get("order_id") or data.get("order_id"))
        leg_id = _safe_int(row.get("leg_id") or data.get("leg_id"))
        c_visit_id = (
            _safe_int(row.get("container_visit_id") or data.get("container_visit_id"))
            or (order_to_container.get(order_id) if order_id is not None else None)
        )
        carrier_visit_id = (
            container_to_visit.get(c_visit_id)
            if c_visit_id is not None
            else (order_to_visit.get(order_id) if order_id is not None else None)
        )
        sim_ms = _safe_int(row.get("sim_time_ms"))
        if sim_ms is None:
            sim_ms = _safe_int(payload.get("source_sim_time_ms"))
        occurred_at = _iso_str(row.get("occurred_at") or data.get("occurred_at"))
        event_id = _clean_str(row.get("event_id") or payload.get("event_id"), 64)
        che_id = _safe_int(row.get("che_id") or data.get("che_id"))
        che_name = _clean_str(data.get("che_name"), 64)
        synthetic = _safe_bool(data.get("synthetic"))

        c_key = ensure_container(
            c_visit_id,
            container_number=_normalize_projected_container(data.get("container_number")),
            carrier_visit_id=carrier_visit_id,
        )
        step_kind = (
            leg_to_step_kind.get(leg_id)
            if leg_id is not None and leg_id in leg_to_step_kind
            else _normalize_step_kind("", che_name=che_name)
        )
        _, ps_key = ensure_process_and_step(carrier_visit_id, step_kind)

        if event_name == "container_transferred":
            from_che_id = _safe_int(data.get("from_che_id"))
            from_che_name = _clean_str(data.get("from_che_name"), 64)
            to_che_id = _safe_int(data.get("to_che_id")) or che_id
            to_che_name = _clean_str(data.get("to_che_name") or che_name, 64)
            move_id = _clean_str(data.get("handoff_id") or event_id, 96)
            m_key = _node_key(epoch, "move", move_id)
            move_node = {
                "key": m_key,
                "label": "Move",
                "reset_epoch": epoch,
                "move_id": move_id,
                "order_id": order_id,
                "leg_id": leg_id,
                "container_visit_id": c_visit_id,
                "carrier_visit_id": carrier_visit_id,
                "che_id": to_che_id,
                "che_name": to_che_name,
                "from_che_id": from_che_id,
                "from_che_name": from_che_name,
                "to_che_id": to_che_id,
                "to_che_name": to_che_name,
                "event_name": event_name,
                "step_kind": step_kind,
                "sim_time_ms": sim_ms,
                "occurred_at": occurred_at,
                "transfer_position_id": _safe_int(data.get("transfer_position_id")),
                "synthetic": synthetic,
            }
            moves[m_key] = move_node
            edges.add((m_key, "PART_OF", ps_key))
            if c_key:
                edges.add((m_key, "FOR_CONTAINER", c_key))
                if synthetic:
                    containers[c_key]["synthetic"] = True
                if c_visit_id is not None:
                    container_moves[c_visit_id].append(move_node)
            from_key = ensure_che(from_che_id, from_che_name)
            to_key = ensure_che(to_che_id, to_che_name)
            if from_key:
                edges.add((m_key, "FROM_CHE", from_key))
            if to_key:
                edges.add((m_key, "TO_CHE", to_key))
                edges.add((m_key, "PERFORMED_BY", to_key))
            if c_visit_id is not None:
                container_custody_events[c_visit_id].append({
                    "kind": "transfer",
                    "che_id": to_che_id,
                    "che_name": to_che_name,
                    "sim_time_ms": sim_ms,
                    "occurred_at": occurred_at,
                    "event_id": event_id,
                })

        elif event_name == "container_picked_up":
            if che_id is not None:
                ensure_che(che_id, che_name)
            if c_visit_id is not None:
                container_custody_events[c_visit_id].append({
                    "kind": "pickup",
                    "che_id": che_id,
                    "che_name": che_name,
                    "sim_time_ms": sim_ms,
                    "occurred_at": occurred_at,
                    "event_id": event_id,
                })

        elif event_name == "container_dropped":
            if che_id is not None:
                ensure_che(che_id, che_name)
            if c_visit_id is not None:
                container_custody_events[c_visit_id].append({
                    "kind": "drop",
                    "position_id": _safe_int(data.get("position_id")),
                    "che_id": che_id,
                    "che_name": che_name,
                    "sim_time_ms": sim_ms,
                    "occurred_at": occurred_at,
                    "event_id": event_id,
                })

        elif event_name == "step_skipped" or event_name in SIM_FAILURE_EVENTS:
            is_skip = event_name == "step_skipped"
            category = "synthetic_skip" if is_skip else "simulator_failure"
            cause = _clean_str(data.get("reason") or event_name, 120)
            detail = _clean_str(data.get("detail"), 512)
            skip_id = _clean_str(data.get("skip_id"), 96)
            delay_id = f"{category}:{skip_id or event_id}"
            d_key = _node_key(epoch, "delay", delay_id)
            owner_id = che_id
            owner_name = che_name
            cause_che_id = _safe_int(data.get("to_che_id")) if is_skip else None
            cause_che_name = _clean_str(data.get("to_che_name"), 64) if is_skip else ""
            if cause_che_id == owner_id:
                cause_che_id = _safe_int(data.get("from_che_id"))
                cause_che_name = _clean_str(data.get("from_che_name"), 64)
            step_for_delay = _normalize_step_kind(data.get("skipped_step"), che_name=owner_name) if is_skip else step_kind
            _, delay_ps_key = ensure_process_and_step(carrier_visit_id, step_for_delay)
            delays[d_key] = {
                "key": d_key,
                "label": "Delay",
                "reset_epoch": epoch,
                "delay_id": delay_id,
                "category": category,
                "bucket_code": "B0",
                "cause": cause,
                "detail": detail,
                "wait_phase": _clean_str(data.get("wait") or event_name, 64),
                "wait_cause_kind": category,
                "owner_che_id": owner_id,
                "owner_che_name": owner_name,
                "wait_cause_che_id": cause_che_id,
                "wait_cause_che_name": cause_che_name,
                "order_id": order_id,
                "leg_id": leg_id,
                "container_visit_id": c_visit_id,
                "carrier_visit_id": carrier_visit_id,
                "start_sim_time_ms": _safe_int(data.get("stuck_since_ms")) or sim_ms,
                "end_sim_time_ms": sim_ms,
                "duration_ms": 0,
                "is_simulator_failure": True,
                "synthetic": is_skip,
                "excluded": True,
            }
            edges.add((d_key, "ON_STEP", delay_ps_key))
            if c_key:
                edges.add((c_key, "HAS_DELAY", d_key))
            owner_key = ensure_che(owner_id, owner_name)
            if owner_key:
                edges.add((d_key, "OWNED_BY", owner_key))
            cause_key = ensure_che(cause_che_id, cause_che_name)
            if cause_key:
                edges.add((d_key, "CAUSED_BY", cause_key))

    # Pass 3: link ordered custody chain (NEXT_MOVE) & resolve current Container AT_CHE / yard grounding.
    for c_visit_id, m_list in container_moves.items():
        m_list.sort(
            key=lambda m: (
                m["sim_time_ms"] if m["sim_time_ms"] is not None else -1,
                m["occurred_at"],
                m["leg_id"] if m["leg_id"] is not None else -1,
                m["move_id"],
            )
        )
        for idx in range(len(m_list) - 1):
            edges.add((m_list[idx]["key"], "NEXT_MOVE", m_list[idx + 1]["key"]))

    for c_visit_id, ev_list in container_custody_events.items():
        c_key = _node_key(epoch, "container", c_visit_id)
        if c_key not in containers or not ev_list:
            continue
        ev_list.sort(
            key=lambda ev: (
                ev["sim_time_ms"] if ev["sim_time_ms"] is not None else -1,
                ev["occurred_at"],
                _CUSTODY_KIND_ORDER.get(ev["kind"], 9),
                ev["event_id"],
            )
        )
        # Apply chronologically so current AT_CHE reflects the true latest custody state:
        # pickup/transfer attaches AT_CHE; drop (or InYard/Completed/Departed) clears it.
        c_node = containers[c_key]
        active_che_id: int | None = None
        active_che_name = ""
        last_drop_seen = False
        for ev in ev_list:
            kind = ev["kind"]
            if ev["sim_time_ms"] is not None and (
                c_node["last_sim_time_ms"] is None or ev["sim_time_ms"] >= c_node["last_sim_time_ms"]
            ):
                c_node["last_sim_time_ms"] = ev["sim_time_ms"]
            if kind == "pickup":
                active_che_id = ev["che_id"]
                active_che_name = ev["che_name"]
                last_drop_seen = False
                c_node["last_event"] = "container_picked_up"
            elif kind == "transfer":
                active_che_id = ev["che_id"]
                active_che_name = ev["che_name"]
                last_drop_seen = False
                c_node["last_event"] = "container_transferred"
            elif kind == "drop":
                active_che_id = None
                active_che_name = ""
                last_drop_seen = True
                c_node["last_event"] = "container_dropped"
                if ev.get("position_id") is not None:
                    c_node["yard_position_id"] = ev["position_id"]
            elif kind == "yard_status":
                active_che_id = None
                active_che_name = ""
                if last_drop_seen:
                    c_node["last_event"] = "container_dropped"
                else:
                    c_node["last_event"] = ev["status"]
        c_node["current_che_id"] = active_che_id
        c_node["current_che_name"] = active_che_name
        if active_che_id is not None:
            edges.add((c_key, "AT_CHE", _node_key(epoch, "che", active_che_id)))

    # Pass 4: derive non-zero operational wait Delay nodes from che_state_transition (D-140 1B).
    by_che: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for tr in epoch_transitions:
        che_id = _safe_int(tr.get("che_id"))
        if che_id is not None:
            by_che[che_id].append(tr)

    for che_id, tr_list in by_che.items():
        for idx in range(len(tr_list) - 1):
            cur = tr_list[idx]
            nxt = tr_list[idx + 1]
            start_ms = _safe_int(cur.get("sim_time_ms"))
            end_ms = _safe_int(nxt.get("sim_time_ms"))
            if start_ms is None or end_ms is None or end_ms <= start_ms:
                continue
            duration_ms = end_ms - start_ms
            state = _clean_str(cur.get("work_state"), 64)
            owner_name = _clean_str(cur.get("che_name"), 64)
            owner_role = _infer_che_role(owner_name)
            order_id = _safe_int(cur.get("order_id"))
            leg_id = _safe_int(cur.get("leg_id"))
            c_visit_id = (
                _safe_int(cur.get("container_visit_id"))
                or (order_to_container.get(order_id) if order_id is not None else None)
            )
            carrier_visit_id = (
                container_to_visit.get(c_visit_id)
                if c_visit_id is not None
                else (order_to_visit.get(order_id) if order_id is not None else None)
            )

            bucket_code: str | None = None
            wait_phase = ""
            counterpart_role = ""
            if state in TT_WAIT_BUCKETS:
                bucket_code, wait_phase, counterpart_role = TT_WAIT_BUCKETS[state]
            elif state == "waiting_for_tt":
                bucket_code = "RTG_WAIT_TT" if owner_role == "rtg" else "QC_WAIT_TT"
                wait_phase = "waiting_for_tt"
                counterpart_role = "tt"
            else:
                continue

            cause_che_id: int | None = None
            cause_che_name = ""
            if order_id is not None and counterpart_role:
                found = order_role_to_che.get((order_id, counterpart_role))
                if found is not None:
                    cause_che_id, cause_che_name = found

            delay_id = f"wait:{che_id}:{bucket_code}:{start_ms}:{end_ms}"
            d_key = _node_key(epoch, "delay", delay_id)
            step_kind = (
                leg_to_step_kind.get(leg_id)
                if leg_id is not None and leg_id in leg_to_step_kind
                else _normalize_step_kind("", che_name=owner_name)
            )
            _, ps_key = ensure_process_and_step(carrier_visit_id, step_kind)
            delays[d_key] = {
                "key": d_key,
                "label": "Delay",
                "reset_epoch": epoch,
                "delay_id": delay_id,
                "category": "real_delay",
                "bucket_code": bucket_code,
                "cause": wait_phase,
                "detail": "",
                "wait_phase": wait_phase,
                "wait_cause_kind": f"waiting_for_{counterpart_role}" if counterpart_role else "operational_wait",
                "owner_che_id": che_id,
                "owner_che_name": owner_name,
                "wait_cause_che_id": cause_che_id,
                "wait_cause_che_name": cause_che_name,
                "order_id": order_id,
                "leg_id": leg_id,
                "container_visit_id": c_visit_id,
                "carrier_visit_id": carrier_visit_id,
                "start_sim_time_ms": start_ms,
                "end_sim_time_ms": end_ms,
                "duration_ms": duration_ms,
                "is_simulator_failure": False,
                "synthetic": False,
                "excluded": False,
            }
            edges.add((d_key, "ON_STEP", ps_key))
            owner_key = ensure_che(che_id, owner_name)
            if owner_key:
                edges.add((d_key, "OWNED_BY", owner_key))
            if cause_che_id is not None:
                cause_key = ensure_che(cause_che_id, cause_che_name)
                if cause_key:
                    edges.add((d_key, "CAUSED_BY", cause_key))
            if c_visit_id is not None:
                c_key = ensure_container(c_visit_id, carrier_visit_id=carrier_visit_id)
                if c_key:
                    edges.add((c_key, "HAS_DELAY", d_key))
            if c_visit_id is not None and c_visit_id in container_moves:
                for m in container_moves[c_visit_id]:
                    if m["order_id"] == order_id and (leg_id is None or m["leg_id"] == leg_id or m["from_che_id"] == che_id or m["to_che_id"] == che_id):
                        edges.add((m["key"], "HAS_DELAY", d_key))

    # Collect & deterministically sort all nodes and edges.
    all_nodes: list[dict[str, Any]] = []
    for bucket in (vessels, visits, containers, ches, processes, process_steps, moves, delays):
        all_nodes.extend(bucket.values())
    all_nodes.sort(key=lambda n: n["key"])

    valid_keys = {n["key"] for n in all_nodes}
    all_edges = [
        {"source": src, "type": rel, "target": tgt}
        for src, rel, tgt in sorted(edges)
        if src in valid_keys and tgt in valid_keys and rel in EDGE_TYPES
    ]

    # Sanity check labels.
    for node in all_nodes:
        if node["label"] not in D133_NODE_LABELS:
            raise ValueError(f"Unexpected node label: {node['label']}")

    digest_payload = json.dumps(
        {"reset_epoch": epoch, "nodes": all_nodes, "edges": all_edges},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(digest_payload).hexdigest()

    return GraphSnapshot(
        reset_epoch=epoch,
        nodes=tuple(all_nodes),
        edges=tuple(all_edges),
        digest=digest,
    )
