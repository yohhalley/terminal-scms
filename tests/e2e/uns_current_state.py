#!/usr/bin/env python3
"""UNS Current-State Verification Suite (Plan 1 QA).

Verifies that the MQTT Unified Namespace (scms/v2/... and spBv1.0/...)
accurately represents the live current state of MiniTOS and Terminal OES across
all four verification pillars:

  (a) Cold-subscriber MQTT broker snapshot vs live MiniTOS + OES DB parity at
      post-reset, mid-run, post-completion, and post-re-reset.
  (b) Stale / ghost retained topic detection after completion, cancellation, or
      reset (flags retained topics with no active entity in MiniTOS/OES DB,
      leftover pre-reset/terminal state, or retained events, and validates
      tombstone/clear behavior).
  (c) Per-CHE Sparkplug B DBIRTH/DDATA vs OES EquipmentState parity
      (availability/status, active order/work state, position/block, online
      state — zero missing CHEs, zero ghost CHEs, zero metric drift).
  (d) Automated retain-flag policy audit (both runtime broker/traffic audit and
      static codebase publisher audit across MiniTOS, OES, and Godot).

Can be imported from unittest / pytest or run as a CLI against a live
broker + OES/MiniTOS stack (local Docker Compose or testing server).
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parents[1]
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sparkplug_codec import (  # noqa: E402
    decode_payload,
    encode_rebirth_ncmd,
    metrics_by_name,
    parse_sparkplug_topic,
)

# ---------------------------------------------------------------------------
# Lifecycle checkpoints & pillars
# ---------------------------------------------------------------------------

CHECKPOINT_POST_RESET = "post-reset"
CHECKPOINT_MID_RUN = "mid-run"
CHECKPOINT_POST_COMPLETION = "post-completion"
CHECKPOINT_POST_RE_RESET = "post-re-reset"

VALID_CHECKPOINTS = (
    CHECKPOINT_POST_RESET,
    CHECKPOINT_MID_RUN,
    CHECKPOINT_POST_COMPLETION,
    CHECKPOINT_POST_RE_RESET,
)

PILLAR_A = "a_cold_subscriber_parity"
PILLAR_B = "b_stale_ghost_retained"
PILLAR_C = "c_che_sparkplug_parity"
PILLAR_D = "d_retain_flag_policy"

ALL_PILLARS = (PILLAR_A, PILLAR_B, PILLAR_C, PILLAR_D)

# Terminal entity statuses that must not linger as un-tombstoned retained state
# once an order/visit is completed, cancelled, or departed.
# Statuses are compared lower-cased (MiniTOS stores e.g. 'Complete', 'Departed').
TERMINAL_ORDER_STATUSES = frozenset({
    "completed",
    "complete",
    "complete_with_exception",
    "cancelled",
    "canceled",
    "failed",
})
# SME post-merge review of PR #177 (Rabbid, D-021), D-117/D-130:
# CarrierVisit 'Complete' ("Work complete") means crane work is done but the vessel
# is still at berth; the only next status is 'Departed'. So 'complete' stays
# retained for carrier visits and is tombstoned only on 'Departed'.
TERMINAL_CARRIER_VISIT_STATUSES = frozenset({
    "departed",
    "cancelled",
    "canceled",
})
# ContainerVisit 'Completed'/'Departed' both end the visit.
TERMINAL_CONTAINER_VISIT_STATUSES = frozenset({
    "departed",
    "completed",
    "complete",
    "cancelled",
    "canceled",
})
# Backwards-compatible alias (the pre-split shared set == container-visit set).
TERMINAL_VISIT_STATUSES = TERMINAL_CONTAINER_VISIT_STATUSES

# ---------------------------------------------------------------------------
# Pillar (d) canonical retain-flag policy matrix
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TopicPolicyRule:
    """Canonical retain-flag policy for one UNS or Sparkplug B topic family."""

    name: str
    pattern: re.Pattern[str]
    expected_retain: bool
    category: str
    description: str


_SEG = r"[^/]+"
_ID = r"[0-9]+"
_SCMS_V2 = rf"^scms/v2/(?P<enterprise>{_SEG})/(?P<site>{_SEG})"

RETAIN_POLICY_RULES: tuple[TopicPolicyRule, ...] = (
    # ---- Sparkplug B 3.0 Host Application STATE (MUST be retain=True) ----
    TopicPolicyRule(
        name="sparkplug.host_state",
        pattern=re.compile(rf"^spBv1\.0/STATE/(?P<host_id>{_SEG})$"),
        expected_retain=True,
        category="sparkplug_host_state",
        description="Sparkplug B Host Application ONLINE/OFFLINE state (retained + LWT).",
    ),
    # ---- Sparkplug B 3.0 Edge Node & Device messages (MUST be retain=False) ----
    TopicPolicyRule(
        name="sparkplug.node_lifecycle_or_data",
        pattern=re.compile(
            rf"^spBv1\.0/(?P<group_id>{_SEG})/(?P<msg_type>NBIRTH|NDEATH|NDATA|NCMD)/(?P<node_id>{_SEG})$"
        ),
        expected_retain=False,
        category="sparkplug_lifecycle",
        description="Sparkplug B Edge Node birth/death/data/command (never retained per Sparkplug 3.0).",
    ),
    TopicPolicyRule(
        name="sparkplug.device_lifecycle_or_data",
        pattern=re.compile(
            rf"^spBv1\.0/(?P<group_id>{_SEG})/(?P<msg_type>DBIRTH|DDEATH|DDATA|DCMD)/(?P<node_id>{_SEG})/(?P<device_id>{_SEG})$"
        ),
        expected_retain=False,
        category="sparkplug_data",
        description="Sparkplug B Device birth/death/data/command (never retained per Sparkplug 3.0).",
    ),
    # ---- scms/v2 Current-State topics (MUST be retain=True) ----
    TopicPolicyRule(
        name="scms.tos.site.state",
        pattern=re.compile(rf"{_SCMS_V2}/tos/site/state$"),
        expected_retain=True,
        category="state",
        description="Retained MiniTOS Site current-state projection.",
    ),
    TopicPolicyRule(
        name="scms.tos.carrier_visit.state",
        pattern=re.compile(rf"{_SCMS_V2}/tos/carrier-visits/(?P<entity_id>{_ID})/state$"),
        expected_retain=True,
        category="state",
        description="Retained MiniTOS CarrierVisit current state (stays retained at Complete/Work complete; tombstoned on departure/reset).",
    ),
    TopicPolicyRule(
        name="scms.tos.container_visit.state",
        pattern=re.compile(rf"{_SCMS_V2}/tos/container-visits/(?P<entity_id>{_ID})/state$"),
        expected_retain=True,
        category="state",
        description="Retained MiniTOS ContainerVisit current state (tombstoned on departure/reset).",
    ),
    TopicPolicyRule(
        name="scms.tos.order.state",
        pattern=re.compile(rf"{_SCMS_V2}/tos/orders/(?P<entity_id>{_ID})/state$"),
        expected_retain=True,
        category="state",
        description="Retained MiniTOS Order current state (tombstoned on completion/cancel/reset).",
    ),
    TopicPolicyRule(
        name="scms.oes.order.state",
        pattern=re.compile(rf"{_SCMS_V2}/oes/orders/(?P<entity_id>{_ID})/state$"),
        expected_retain=True,
        category="state",
        description="Retained OES ExecutionOrder current state (tombstoned on completion/cancel/reset).",
    ),
    TopicPolicyRule(
        name="scms.oes.equipment.state",
        pattern=re.compile(rf"{_SCMS_V2}/oes/equipment/(?P<entity_id>{_ID})/state$"),
        expected_retain=True,
        category="state",
        description="Retained OES EquipmentState current-state projection.",
    ),
    # ---- scms/v2 Business Event topics (MUST be retain=False) ----
    TopicPolicyRule(
        name="scms.tos.site.created",
        pattern=re.compile(rf"{_SCMS_V2}/tos/site/created$"),
        expected_retain=False,
        category="event",
        description="MiniTOS site-created business event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.tos.configuration.published",
        pattern=re.compile(rf"{_SCMS_V2}/tos/configuration/published$"),
        expected_retain=False,
        category="event",
        description="MiniTOS site-configuration-published event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.tos.execution_context",
        pattern=re.compile(rf"{_SCMS_V2}/tos/execution-context$"),
        expected_retain=True,
        category="retained_context",
        description="MiniTOS execution-context epoch event (retained so a late Historian receives it; cleared on reset).",
    ),
    TopicPolicyRule(
        name="scms.tos.order.released",
        pattern=re.compile(rf"{_SCMS_V2}/tos/orders/(?P<entity_id>{_ID})/released$"),
        expected_retain=False,
        category="event",
        description="MiniTOS order-released business event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.tos.carrier_visit.status_changed",
        pattern=re.compile(rf"{_SCMS_V2}/tos/carrier-visits/(?P<entity_id>{_ID})/status-changed$"),
        expected_retain=False,
        category="event",
        description="MiniTOS carrier-visit status-changed event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.tos.container_visit.status_changed",
        pattern=re.compile(rf"{_SCMS_V2}/tos/container-visits/(?P<entity_id>{_ID})/status-changed$"),
        expected_retain=False,
        category="event",
        description="MiniTOS container-visit status-changed event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.oes.order.execution",
        pattern=re.compile(rf"{_SCMS_V2}/oes/orders/(?P<entity_id>{_ID})/execution$"),
        expected_retain=False,
        category="event",
        description="OES order execution business event (non-retained).",
    ),
    TopicPolicyRule(
        name="scms.oes.equipment.state_changed",
        pattern=re.compile(rf"{_SCMS_V2}/oes/equipment/(?P<entity_id>{_ID})/state-changed$"),
        expected_retain=False,
        category="event",
        description="OES equipment state-changed business event (non-retained).",
    ),
)


def classify_topic(topic: str) -> tuple[TopicPolicyRule | None, dict[str, str]]:
    """Return (rule, match_groups) for a topic, or (None, {}) if unclassified."""
    for rule in RETAIN_POLICY_RULES:
        match = rule.pattern.match(topic)
        if match:
            return rule, match.groupdict()
    return None, {}


# ---------------------------------------------------------------------------
# Structured data models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """Single verification finding (error fails the check; warning is advisory)."""

    pillar: str
    severity: str  # "error" | "warning"
    code: str
    message: str
    topic: str = ""
    entity: str = ""
    expected: Any = None
    actual: Any = None


@dataclass
class BrokerMessage:
    """One MQTT message observed on the broker (retained or live)."""

    topic: str
    payload: bytes
    retain: bool
    qos: int = 1
    received_at: float = 0.0

    def json_payload(self) -> dict[str, Any] | None:
        if not self.payload:
            return None
        try:
            decoded = json.loads(self.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return decoded if isinstance(decoded, dict) else None

    def text_payload(self) -> str:
        return self.payload.decode("utf-8", errors="replace")


@dataclass
class CheSparkplugState:
    """Latest Sparkplug B state observed for one CHE device."""

    device_id: str
    group_id: str
    node_id: str
    message_type: str  # "DBIRTH" | "DDATA" | "DDEATH"
    connected: bool
    metrics: dict[str, Any] = field(default_factory=dict)
    seq: int | None = None
    topic: str = ""


@dataclass
class BrokerSnapshot:
    """Cold-subscriber snapshot of broker retained state + optional Sparkplug rebirth/live stream."""

    retained_messages: dict[str, BrokerMessage] = field(default_factory=dict)
    live_messages: list[BrokerMessage] = field(default_factory=list)
    host_states: dict[str, str] = field(default_factory=dict)
    nbirth_by_node: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    che_sparkplug_by_device: dict[str, CheSparkplugState] = field(default_factory=dict)
    sparkplug_decode_failures: list[dict[str, str]] = field(default_factory=list)
    sparkplug_messages_observed: int = 0

    @classmethod
    def from_messages(
        cls,
        retained: Iterable[BrokerMessage] = (),
        live: Iterable[BrokerMessage] = (),
    ) -> "BrokerSnapshot":
        """Build a normalized BrokerSnapshot from raw retained and live messages."""
        snap = cls()
        for msg in retained:
            # Empty retained payload is a tombstone (clears the retained topic).
            if msg.retain and len(msg.payload) == 0:
                snap.retained_messages.pop(msg.topic, None)
                continue
            snap.retained_messages[msg.topic] = msg
            snap._ingest_special(msg)
        for msg in live:
            snap.live_messages.append(msg)
            snap._ingest_special(msg)
        return snap

    def _ingest_special(self, msg: BrokerMessage) -> None:
        if msg.topic.startswith("spBv1.0/STATE/"):
            host_id = msg.topic.split("/", 2)[2]
            if msg.payload:
                self.host_states[host_id] = msg.text_payload().strip()
            return
        if not msg.topic.startswith("spBv1.0/") or not msg.payload:
            return
        try:
            parts = parse_sparkplug_topic(msg.topic)
        except Exception as exc:  # noqa: BLE001 - reported as a decode failure (TL n-2)
            self.sparkplug_decode_failures.append({"topic": msg.topic, "error": f"{type(exc).__name__}: {exc}"})
            return
        if parts.get("message_type") in ("NCMD", "DCMD"):
            # Commands carry Sparkplug payloads too; they are not CHE state.
            try:
                decode_payload(msg.payload)
            except Exception as exc:  # noqa: BLE001
                self.sparkplug_decode_failures.append({"topic": msg.topic, "error": f"{type(exc).__name__}: {exc}"})
            return
        try:
            doc = decode_payload(msg.payload)
            metrics = metrics_by_name(doc)
        except Exception as exc:  # noqa: BLE001 - reported as a decode failure (TL n-2)
            self.sparkplug_decode_failures.append({"topic": msg.topic, "error": f"{type(exc).__name__}: {exc}"})
            return
        self.sparkplug_messages_observed += 1
        msg_type = parts["message_type"]
        group_id = parts["group_id"]
        node_id = parts["node_id"]
        device_id = parts.get("device_id") or ""
        if msg_type == "NBIRTH":
            self.nbirth_by_node[(group_id, node_id)] = metrics
        elif msg_type == "NDEATH":
            for state in self.che_sparkplug_by_device.values():
                if state.group_id == group_id and state.node_id == node_id:
                    state.connected = False
        elif msg_type in ("DBIRTH", "DDATA") and device_id:
            prev = self.che_sparkplug_by_device.get(device_id)
            merged = dict(prev.metrics) if (prev and msg_type == "DDATA") else {}
            merged.update(metrics)
            self.che_sparkplug_by_device[device_id] = CheSparkplugState(
                device_id=device_id,
                group_id=group_id,
                node_id=node_id,
                message_type=msg_type,
                connected=True,
                metrics=merged,
                seq=doc.get("seq"),
                topic=msg.topic,
            )
        elif msg_type == "DDEATH" and device_id:
            prev = self.che_sparkplug_by_device.get(device_id)
            self.che_sparkplug_by_device[device_id] = CheSparkplugState(
                device_id=device_id,
                group_id=group_id,
                node_id=node_id,
                message_type="DDEATH",
                connected=False,
                metrics=dict(prev.metrics) if prev else {},
                seq=doc.get("seq"),
                topic=msg.topic,
            )


@dataclass
class DbSnapshot:
    """Authoritative current state read from MiniTOS and Terminal OES."""

    enterprise_code: str
    site_code: str
    host_id: str = "TERMINAL-OES"
    reset_epoch: str | None = None
    session_id: str | None = None
    session_active: bool = False
    carrier_visits: dict[int, dict[str, Any]] = field(default_factory=dict)
    container_visits: dict[int, dict[str, Any]] = field(default_factory=dict)
    minitos_orders: dict[int, dict[str, Any]] = field(default_factory=dict)
    oes_orders: dict[int, dict[str, Any]] = field(default_factory=dict)
    equipment: dict[int, dict[str, Any]] = field(default_factory=dict)
    minitos_state_loaded: bool = False
    minitos_state_source: str = ""
    site_lifecycle_status: str | None = None


@dataclass
class VerificationReport:
    """Full structured output across all four UNS current-state pillars."""

    checkpoint: str
    findings: list[Finding] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0

    def summary_by_pillar(self) -> dict[str, dict[str, Any]]:
        """Per-pillar status: PASS, FAIL, or NOT_OBSERVED (never a silent PASS, TL M-2)."""
        not_observed = set(self.metadata.get("pillars_not_observed") or [])
        out: dict[str, dict[str, Any]] = {}
        for pillar in ALL_PILLARS:
            errs = sum(1 for f in self.findings if f.pillar == pillar and f.severity == "error")
            warns = sum(1 for f in self.findings if f.pillar == pillar and f.severity == "warning")
            if errs:
                status = "FAIL"
            elif pillar in not_observed:
                status = "NOT_OBSERVED"
            else:
                status = "PASS"
            out[pillar] = {"status": status, "passed": errs == 0, "errors": errs, "warnings": warns}
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint": self.checkpoint,
            "passed": self.passed,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "summary_by_pillar": self.summary_by_pillar(),
            "metadata": self.metadata,
            "findings": [asdict(f) for f in self.findings],
        }

    def to_markdown(self) -> str:
        bt = chr(96)
        lines = [
            f"# UNS Current-State Verification Report ({self.checkpoint})",
            "",
            f"- **Overall:** {'PASS' if self.passed else 'FAIL'}",
            f"- **Errors:** {len(self.errors)}",
            f"- **Warnings:** {len(self.warnings)}",
            "",
            "| Pillar | Status | Errors | Warnings |",
            "| --- | --- | ---: | ---: |",
        ]
        for pillar, stats in self.summary_by_pillar().items():
            status = stats["status"]
            lines.append(f"| {bt}{pillar}{bt} | {status} | {stats['errors']} | {stats['warnings']} |")
        if self.findings:
            lines.extend(["", "## Findings", ""])
            for f in self.findings:
                loc = f" ({bt}{f.topic}{bt})" if f.topic else (f" ({f.entity})" if f.entity else "")
                lines.append(
                    f"- **[{f.severity.upper()}]** {bt}{f.pillar}{bt} / {bt}{f.code}{bt}{loc}: {f.message}"
                )
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Pillar (a): Cold-subscriber broker snapshot vs live MiniTOS + OES DB parity
# ---------------------------------------------------------------------------


def _extract_status(payload: dict[str, Any]) -> str | None:
    if isinstance(payload.get("status"), str):
        return payload["status"].strip().lower()
    data = payload.get("data")
    if isinstance(data, dict):
        if isinstance(data.get("status"), str):
            return data["status"].strip().lower()
        for key in ("order", "visit", "carrier_visit", "container_visit", "equipment"):
            sub = data.get(key)
            if isinstance(sub, dict) and isinstance(sub.get("status"), str):
                return sub["status"].strip().lower()
    return None


def _extract_reset_epoch(payload: dict[str, Any]) -> str | None:
    for container in (payload, payload.get("data") if isinstance(payload.get("data"), dict) else {}):
        val = container.get("reset_epoch")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def derived_equipment_status(row: dict[str, Any]) -> str:
    """TL n-3: OES EquipmentState has no status column; derive one from its flags."""
    if row.get("status"):
        return str(row["status"]).strip().lower()
    if not bool(row.get("device_connected", False)):
        return "offline"
    if bool(row.get("is_in_maintenance", False)):
        return "maintenance"
    if not bool(row.get("powered_on", False)):
        return "powered_off"
    if bool(row.get("working", False)):
        return "working"
    return "idle"


def _db_status(label: str, row: dict[str, Any]) -> str:
    if label == "equipment":
        return derived_equipment_status(row)
    return str(row.get("status") or "").strip().lower()


def check_cold_subscriber_parity(
    snapshot: BrokerSnapshot,
    db: DbSnapshot,
    *,
    checkpoint: str = CHECKPOINT_MID_RUN,
    expect_host_online: bool = True,
    require_retained_business_state: bool = True,
) -> list[Finding]:
    """Pillar (a): verify cold-subscriber retained state matches live MiniTOS + OES DB."""
    if checkpoint not in VALID_CHECKPOINTS:
        raise ValueError(f"Unknown checkpoint {checkpoint!r}; expected one of {VALID_CHECKPOINTS}")

    findings: list[Finding] = []
    site_prefix = f"scms/v2/{db.enterprise_code}/{db.site_code}"

    # 1. Sparkplug Host Application retained ONLINE/OFFLINE check
    host_topic = f"spBv1.0/STATE/{db.host_id}"
    host_state = snapshot.host_states.get(db.host_id)
    if expect_host_online:
        if host_topic not in snapshot.retained_messages:
            findings.append(Finding(
                pillar=PILLAR_A,
                severity="error",
                code="missing_host_state_retained",
                topic=host_topic,
                entity=db.host_id,
                message=f"Expected retained Sparkplug Host Application STATE at {host_topic}.",
                expected="ONLINE",
                actual=None,
            ))
        elif host_state != "ONLINE":
            findings.append(Finding(
                pillar=PILLAR_A,
                severity="error",
                code="host_state_not_online",
                topic=host_topic,
                entity=db.host_id,
                message=f"Sparkplug Host Application STATE is {host_state!r}, expected 'ONLINE'.",
                expected="ONLINE",
                actual=host_state,
            ))

    # 2. Check retained scms/v2/.../state topics against active MiniTOS + OES DB entities
    entity_specs: list[tuple[str, dict[int, dict[str, Any]], frozenset[str], str]] = [
        ("tos/carrier-visits", db.carrier_visits, TERMINAL_CARRIER_VISIT_STATUSES, "carrier_visit"),
        ("tos/container-visits", db.container_visits, TERMINAL_CONTAINER_VISIT_STATUSES, "container_visit"),
        ("tos/orders", db.minitos_orders, TERMINAL_ORDER_STATUSES, "minitos_order"),
        ("oes/orders", db.oes_orders, TERMINAL_ORDER_STATUSES, "oes_order"),
        ("oes/equipment", db.equipment, frozenset(), "equipment"),
    ]

    missing_severity = "error" if require_retained_business_state else "warning"

    for subpath, entities, terminal_statuses, label in entity_specs:
        for entity_id, entity_row in sorted(entities.items()):
            db_status = _db_status(label, entity_row)
            is_terminal = bool(db_status and db_status in terminal_statuses)
            topic = f"{site_prefix}/{subpath}/{entity_id}/state"
            msg = snapshot.retained_messages.get(topic)

            if is_terminal:
                # Terminal entities should be tombstoned (checked strictly in Pillar b).
                continue

            if msg is None:
                findings.append(Finding(
                    pillar=PILLAR_A,
                    severity=missing_severity,
                    code="missing_retained_entity_state",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"{label} {entity_id} (status={db_status or 'unknown'}) in DB has no "
                        f"retained UNS current-state topic at {topic} at checkpoint {checkpoint}."
                    ),
                    expected={"present": True, "status": db_status or None},
                    actual={"present": False},
                ))
                continue

            payload = msg.json_payload()
            if payload is None:
                findings.append(Finding(
                    pillar=PILLAR_A,
                    severity="error",
                    code="invalid_retained_json",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=f"Retained topic {topic} does not contain a valid JSON object.",
                ))
                continue

            # Reset-epoch fencing check (critical at post-reset / post-re-reset)
            msg_epoch = _extract_reset_epoch(payload)
            if db.reset_epoch and not msg_epoch:
                # TL n-1: a retained state payload without reset_epoch cannot be fenced.
                findings.append(Finding(
                    pillar=PILLAR_A,
                    severity=missing_severity,
                    code="missing_reset_epoch_in_retained_state",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"Retained state at {topic} carries no reset_epoch, so it cannot be fenced "
                        f"against current reset_epoch={db.reset_epoch!r} at {checkpoint}."
                    ),
                    expected=db.reset_epoch,
                    actual=None,
                ))
            if db.reset_epoch and msg_epoch and msg_epoch != db.reset_epoch:
                findings.append(Finding(
                    pillar=PILLAR_A,
                    severity="error",
                    code="reset_epoch_mismatch",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"Retained state at {topic} carries reset_epoch={msg_epoch!r}, "
                        f"expected current reset_epoch={db.reset_epoch!r} at {checkpoint}."
                    ),
                    expected=db.reset_epoch,
                    actual=msg_epoch,
                ))

            # Status parity check
            if db_status:
                msg_status = _extract_status(payload)
                if msg_status != db_status:
                    findings.append(Finding(
                        pillar=PILLAR_A,
                        severity="error",
                        code="entity_status_mismatch",
                        topic=topic,
                        entity=f"{label}:{entity_id}",
                        message=(
                            f"Retained status for {label} {entity_id} is {msg_status!r}, "
                            f"but DB has {db_status!r} at {checkpoint}."
                        ),
                        expected=db_status,
                        actual=msg_status,
                    ))

    # n-4: tos/site/state (only once a site-state publisher exists and retains it).
    site_topic = f"{site_prefix}/tos/site/state"
    site_msg = snapshot.retained_messages.get(site_topic)
    if site_msg is not None and site_msg.payload:
        site_payload = site_msg.json_payload()
        if site_payload is None:
            findings.append(Finding(
                pillar=PILLAR_A, severity="error", code="invalid_retained_json", topic=site_topic,
                entity="site", message=f"Retained topic {site_topic} does not contain a valid JSON object.",
            ))
        else:
            site_epoch = _extract_reset_epoch(site_payload)
            if db.reset_epoch and site_epoch and site_epoch != db.reset_epoch:
                findings.append(Finding(
                    pillar=PILLAR_A, severity="error", code="reset_epoch_mismatch", topic=site_topic,
                    entity="site", expected=db.reset_epoch, actual=site_epoch,
                    message=f"Retained site state carries reset_epoch={site_epoch!r}, expected {db.reset_epoch!r}.",
                ))
            site_status = _extract_status(site_payload) or str(site_payload.get("lifecycle_status") or "").strip().lower() or None
            if db.site_lifecycle_status and site_status and site_status != db.site_lifecycle_status.strip().lower():
                findings.append(Finding(
                    pillar=PILLAR_A, severity="error", code="entity_status_mismatch", topic=site_topic,
                    entity="site", expected=db.site_lifecycle_status, actual=site_status,
                    message=f"Retained site state status {site_status!r} != MiniTOS {db.site_lifecycle_status!r}.",
                ))

    return findings


# ---------------------------------------------------------------------------
# Pillar (b): Stale / ghost retained topic detection
# ---------------------------------------------------------------------------


def check_stale_ghost_retained(
    snapshot: BrokerSnapshot,
    db: DbSnapshot,
    *,
    checkpoint: str = CHECKPOINT_POST_COMPLETION,
) -> list[Finding]:
    """Pillar (b): detect ghost, stale, terminal, or non-state retained topics."""
    if checkpoint not in VALID_CHECKPOINTS:
        raise ValueError(f"Unknown checkpoint {checkpoint!r}; expected one of {VALID_CHECKPOINTS}")

    findings: list[Finding] = []
    entity_lookup: dict[str, tuple[dict[int, dict[str, Any]], frozenset[str], str]] = {
        "scms.tos.carrier_visit.state": (db.carrier_visits, TERMINAL_CARRIER_VISIT_STATUSES, "carrier_visit"),
        "scms.tos.container_visit.state": (db.container_visits, TERMINAL_CONTAINER_VISIT_STATUSES, "container_visit"),
        "scms.tos.order.state": (db.minitos_orders, TERMINAL_ORDER_STATUSES, "minitos_order"),
        "scms.oes.order.state": (db.oes_orders, TERMINAL_ORDER_STATUSES, "oes_order"),
        "scms.oes.equipment.state": (db.equipment, frozenset(), "equipment"),
    }

    for topic, msg in sorted(snapshot.retained_messages.items()):
        if not msg.payload:
            # Empty retained payload is a tombstone, not a live retained message.
            continue

        rule, groups = classify_topic(topic)
        if rule is None:
            findings.append(Finding(
                pillar=PILLAR_B,
                severity="error",
                code="ghost_unclassified_retained_topic",
                topic=topic,
                message=f"Unclassified retained topic {topic!r} present on broker at {checkpoint}.",
            ))
            continue

        # Any retained topic whose policy is retain=False is a stale/illegal retained artifact
        if not rule.expected_retain:
            findings.append(Finding(
                pillar=PILLAR_B,
                severity="error",
                code="illegal_retained_non_state_topic",
                topic=topic,
                message=(
                    f"Non-state topic {topic!r} ({rule.name}) is retained on the broker "
                    f"at {checkpoint}; events/commands/Sparkplug device topics must never be retained."
                ),
                expected=False,
                actual=True,
            ))
            continue

        if rule.name == "sparkplug.host_state":
            continue

        # Enterprise / Site scope check
        ent = groups.get("enterprise")
        site = groups.get("site")
        if ent and site and (ent != db.enterprise_code or site != db.site_code):
            findings.append(Finding(
                pillar=PILLAR_B,
                severity="error",
                code="foreign_site_retained_topic",
                topic=topic,
                message=(
                    f"Retained topic {topic!r} belongs to {ent}/{site}, "
                    f"not active site {db.enterprise_code}/{db.site_code} (possible pre-reset ghost)."
                ),
                expected=f"{db.enterprise_code}/{db.site_code}",
                actual=f"{ent}/{site}",
            ))
            continue

        # D-152: the retained execution-context event must carry the current reset epoch.
        if rule.name == "scms.tos.execution_context" and db.reset_epoch:
            payload = msg.json_payload()
            msg_epoch = _extract_reset_epoch(payload) if isinstance(payload, dict) else None
            if msg_epoch != db.reset_epoch:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="error",
                    code="stale_reset_epoch_retained",
                    topic=topic,
                    message=(
                        f"Retained execution context {topic!r} carries reset_epoch={msg_epoch!r}, "
                        f"expected current reset_epoch={db.reset_epoch!r} at {checkpoint}."
                    ),
                    expected=db.reset_epoch,
                    actual=msg_epoch,
                ))
            continue

        # Reset-epoch staleness check on any scms/v2 retained state payload
        payload = msg.json_payload()
        if payload is not None and db.reset_epoch and rule.category == "state":
            msg_epoch = _extract_reset_epoch(payload)
            if not msg_epoch:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="warning",
                    code="missing_reset_epoch_in_retained_state",
                    topic=topic,
                    message=(
                        f"Retained state topic {topic!r} carries no reset_epoch; cannot confirm it "
                        f"belongs to the current run {db.reset_epoch!r} at {checkpoint}."
                    ),
                    expected=db.reset_epoch,
                    actual=None,
                ))
            if msg_epoch and msg_epoch != db.reset_epoch:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="error",
                    code="stale_reset_epoch_retained",
                    topic=topic,
                    message=(
                        f"Retained topic {topic!r} holds stale reset_epoch={msg_epoch!r} "
                        f"(current={db.reset_epoch!r}); not cleared on reset."
                    ),
                    expected=db.reset_epoch,
                    actual=msg_epoch,
                ))

        # Entity existence & terminal-state tombstone check
        if rule.name in entity_lookup:
            entities, terminal_statuses, label = entity_lookup[rule.name]
            entity_id = int(groups["entity_id"])
            entity_row = entities.get(entity_id)
            if entity_row is None and label in MINITOS_LABELS and not db.minitos_state_loaded:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="warning",
                    code="minitos_state_not_loaded",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"Retained topic {topic!r} cannot be checked for ghosts: MiniTOS state was "
                        f"not loaded (load it with the MiniTOS probe; see --minitos-probe)."
                    ),
                ))
                continue
            if entity_row is None:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="error",
                    code="ghost_retained_entity",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"Ghost retained topic {topic!r}: {label} {entity_id} does not exist "
                        f"in MiniTOS/OES DB at {checkpoint}."
                    ),
                    expected="tombstoned/absent",
                    actual="retained",
                ))
                continue

            db_status = str(entity_row.get("status") or "").strip().lower()
            if db_status and db_status in terminal_statuses:
                findings.append(Finding(
                    pillar=PILLAR_B,
                    severity="error",
                    code="stale_terminal_retained_entity",
                    topic=topic,
                    entity=f"{label}:{entity_id}",
                    message=(
                        f"Stale retained topic {topic!r}: {label} {entity_id} is terminal "
                        f"(status={db_status!r}) in DB and should have been tombstoned at {checkpoint}."
                    ),
                    expected="tombstoned (empty retained payload)",
                    actual=db_status,
                ))

    return findings


# ---------------------------------------------------------------------------
# Pillar (c): Per-CHE Sparkplug B DBIRTH/DDATA vs OES EquipmentState parity
# ---------------------------------------------------------------------------

BOOL_METRIC_PARITY: tuple[tuple[str, str], ...] = (
    ("State/PoweredOn", "powered_on"),
    ("State/Working", "working"),
    ("State/IsAvailable", "is_available"),
    ("State/IsDispatched", "is_dispatched"),
    ("State/InMaintenance", "is_in_maintenance"),
)

FLOAT_METRIC_PARITY: tuple[tuple[str, str, float], ...] = (
    ("Position/Latitude", "latitude", 1e-4),
    ("Position/Longitude", "longitude", 1e-4),
    ("Position/HeadingTrueNorthDeg", "rotation", 1e-2),
    ("Fuel/LevelPercent", "fuel_level", 1e-2),
    ("Energy/LevelPercent", "energy_level", 1e-2),
    ("Motion/DrivingSpeedMps", "speed_mps", 1e-2),
)


def _match_che_sparkplug(
    che_id: int,
    che_row: dict[str, Any],
    by_device: dict[str, CheSparkplugState],
) -> CheSparkplugState | None:
    device_id = str(che_row.get("sparkplug_device_id") or "").strip()
    if device_id and device_id in by_device:
        return by_device[device_id]
    che_name = str(che_row.get("name") or "").strip()
    if che_name and che_name in by_device:
        return by_device[che_name]
    for state in by_device.values():
        ident = state.metrics.get("Identity/Id")
        if ident is not None:
            try:
                if int(ident) == che_id:
                    return state
            except (TypeError, ValueError):
                pass
    return None


MINITOS_LABELS = frozenset({"carrier_visit", "container_visit", "minitos_order"})


def oes_current_block_id(che_row: dict[str, Any]) -> Any:
    """TL m-1: OES keeps the last device metrics in EquipmentState.raw_state.

    There is no current_block_id column; Godot's Location/CurrentBlockId is stored
    in raw_state (sparkplug_runtime._apply_device_metrics sets raw_state = metrics).
    """
    if che_row.get("current_block_id") is not None:
        return che_row.get("current_block_id")
    raw = che_row.get("raw_state")
    if isinstance(raw, dict):
        return raw.get("Location/CurrentBlockId")
    return None


def check_che_sparkplug_parity(
    snapshot: BrokerSnapshot,
    db: DbSnapshot,
    *,
    checkpoint: str = CHECKPOINT_MID_RUN,
    strict: bool = False,
) -> list[Finding]:
    """Pillar (c): verify per-CHE Sparkplug B DBIRTH/DDATA matches OES EquipmentState."""
    findings: list[Finding] = []
    matched_devices: set[str] = set()

    # TL n-2: undecodable Sparkplug payloads are reported, never silently dropped.
    for failure in snapshot.sparkplug_decode_failures:
        findings.append(Finding(
            pillar=PILLAR_C,
            severity="error",
            code="sparkplug_decode_failed",
            topic=failure.get("topic", ""),
            message=f"Sparkplug payload on {failure.get('topic')!r} could not be decoded: {failure.get('error')}",
        ))

    observed = bool(snapshot.che_sparkplug_by_device)
    if db.equipment and not observed:
        # TL M-2: no Sparkplug DBIRTH/DDATA seen at all -> explicit finding, never a silent PASS.
        findings.append(Finding(
            pillar=PILLAR_C,
            severity="error" if strict else "warning",
            code="sparkplug_not_observed",
            message=(
                f"No Sparkplug B DBIRTH/DDATA/DDEATH observed for {len(db.equipment)} OES CHE(s) at "
                f"{checkpoint} (session_active={db.session_active}); per-CHE parity was NOT checked. "
                "Sparkplug births are not retained: run mid-run with --request-rebirth."
            ),
            expected="DBIRTH/DDATA for every OES CHE",
            actual=None,
        ))

    for che_id, che_row in sorted(db.equipment.items()):
        che_name = str(che_row.get("name") or f"CHE_{che_id}")
        entity_label = f"CHE:{che_id}({che_name})"
        spb = _match_che_sparkplug(che_id, che_row, snapshot.che_sparkplug_by_device)

        if spb is None:
            if not observed and db.equipment:
                # Covered once by sparkplug_not_observed above.
                continue
            if observed or db.session_active or bool(che_row.get("device_connected")):
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="missing_che_sparkplug",
                    entity=entity_label,
                    message=(
                        f"OES CHE {che_name} (id={che_id}) has no Sparkplug B DBIRTH/DDATA "
                        f"in broker snapshot at {checkpoint}."
                    ),
                    expected="DBIRTH/DDATA present",
                    actual=None,
                ))
            continue

        matched_devices.add(spb.device_id)
        metrics = spb.metrics

        # 1. Session/Id parity (no cross-session leakage)
        if db.session_id and "Session/Id" in metrics:
            spb_session = str(metrics["Session/Id"])
            if spb_session != str(db.session_id):
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="che_session_id_mismatch",
                    topic=spb.topic,
                    entity=entity_label,
                    message=(
                        f"CHE {che_name} Sparkplug Session/Id is {spb_session!r}, "
                        f"expected active session {db.session_id!r}."
                    ),
                    expected=str(db.session_id),
                    actual=spb_session,
                ))

        # 2. Online / device_connected parity
        db_connected = bool(che_row.get("device_connected", False))
        if spb.connected != db_connected:
            findings.append(Finding(
                pillar=PILLAR_C,
                severity="error",
                code="che_connection_state_mismatch",
                topic=spb.topic,
                entity=entity_label,
                message=(
                    f"CHE {che_name} Sparkplug connected={spb.connected} ({spb.message_type}), "
                    f"but OES device_connected={db_connected}."
                ),
                expected=db_connected,
                actual=spb.connected,
            ))

        if not spb.connected:
            continue

        # 3. Boolean operational state parity
        for metric_name, db_field in BOOL_METRIC_PARITY:
            if metric_name not in metrics or db_field not in che_row or che_row[db_field] is None:
                continue
            spb_val = bool(metrics[metric_name])
            db_val = bool(che_row[db_field])
            if spb_val != db_val:
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="che_boolean_metric_drift",
                    topic=spb.topic,
                    entity=entity_label,
                    message=(
                        f"CHE {che_name} metric {metric_name}={spb_val}, "
                        f"but OES {db_field}={db_val}."
                    ),
                    expected=db_val,
                    actual=spb_val,
                ))

        # 4. Numeric position / heading / energy / speed parity
        for metric_name, db_field, tol in FLOAT_METRIC_PARITY:
            if metric_name not in metrics or db_field not in che_row or che_row[db_field] is None:
                continue
            try:
                spb_num = float(metrics[metric_name])
                db_num = float(che_row[db_field])
            except (TypeError, ValueError):
                continue
            if not math.isclose(spb_num, db_num, rel_tol=0.0, abs_tol=tol):
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="che_numeric_metric_drift",
                    topic=spb.topic,
                    entity=entity_label,
                    message=(
                        f"CHE {che_name} metric {metric_name}={spb_num}, "
                        f"but OES {db_field}={db_num} (tolerance={tol})."
                    ),
                    expected=db_num,
                    actual=spb_num,
                ))

        # 5. Work/State parity (when emitted)
        if "Work/State" in metrics and che_row.get("work_state"):
            spb_work = str(metrics["Work/State"]).strip()
            db_work = str(che_row["work_state"]).strip()
            if spb_work != db_work:
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="che_work_state_drift",
                    topic=spb.topic,
                    entity=entity_label,
                    message=(
                        f"CHE {che_name} metric Work/State={spb_work!r}, "
                        f"but OES work_state={db_work!r}."
                    ),
                    expected=db_work,
                    actual=spb_work,
                ))

        # 6. Current block parity (TL m-1: OES side read from raw_state)
        db_block_raw = oes_current_block_id(che_row)
        if "Location/CurrentBlockId" in metrics and db_block_raw is not None:
            try:
                spb_block = int(metrics["Location/CurrentBlockId"])
                db_block = int(db_block_raw)
            except (TypeError, ValueError):
                spb_block = db_block = 0
            if spb_block != db_block:
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error",
                    code="che_block_mismatch",
                    topic=spb.topic,
                    entity=entity_label,
                    message=(
                        f"CHE {che_name} Location/CurrentBlockId={spb_block}, "
                        f"but OES raw_state Location/CurrentBlockId={db_block}."
                    ),
                    expected=db_block,
                    actual=spb_block,
                ))

    # 7. Ghost CHEs: Sparkplug devices on the broker that do not exist in OES DB
    for device_id, spb in sorted(snapshot.che_sparkplug_by_device.items()):
        if device_id not in matched_devices:
            findings.append(Finding(
                pillar=PILLAR_C,
                severity="error",
                code="ghost_che_sparkplug",
                topic=spb.topic,
                entity=f"SparkplugDevice:{device_id}",
                message=(
                    f"Ghost Sparkplug CHE device {device_id!r} (Identity/Id={spb.metrics.get('Identity/Id')}) "
                    f"present on broker but absent from OES EquipmentState."
                ),
                expected="absent",
                actual=device_id,
            ))

    return findings


# ---------------------------------------------------------------------------
# Pillar (d): Automated retain-flag policy audit (runtime + static source)
# ---------------------------------------------------------------------------


def audit_retain_policy(snapshot: BrokerSnapshot) -> list[Finding]:
    """Pillar (d) runtime audit: verify every observed message obeys retain policy.

    TL m-3: the MQTT retain flag on a *live* delivery only says "newly published",
    so a live update of a retained state topic arrives with retain=0 and is not a
    violation. Live deliveries are therefore checked only for illegal retain=1 on
    topics whose policy is retain=False; retained deliveries (retain=1) are checked
    in both directions.
    """
    findings: list[Finding] = []
    seen_violations: set[tuple[str, str]] = set()

    def _check(msg: BrokerMessage, *, retained_delivery: bool) -> None:
        rule, _ = classify_topic(msg.topic)
        if rule is None:
            key = ("unclassified_topic", msg.topic)
            if key not in seen_violations:
                seen_violations.add(key)
                findings.append(Finding(
                    pillar=PILLAR_D,
                    severity="error",
                    code="unclassified_topic",
                    topic=msg.topic,
                    message=f"Topic {msg.topic!r} does not match any canonical SCMS/Sparkplug retain policy rule.",
                ))
            return

        if retained_delivery:
            # Empty-payload tombstone with retain=True is valid ONLY for retained-state topics
            if len(msg.payload) == 0 and rule.expected_retain:
                return
            violation = msg.retain != rule.expected_retain
        else:
            violation = bool(msg.retain) and not rule.expected_retain

        if violation:
            key = ("retain_flag_violation", msg.topic)
            if key not in seen_violations:
                seen_violations.add(key)
                findings.append(Finding(
                    pillar=PILLAR_D,
                    severity="error",
                    code="retain_flag_violation",
                    topic=msg.topic,
                    message=(
                        f"Topic {msg.topic!r} ({rule.name}) "
                        f"{'retained on the broker' if retained_delivery else 'delivered live'} "
                        f"with retain={msg.retain}, policy requires retain={rule.expected_retain}."
                    ),
                    expected=rule.expected_retain,
                    actual=msg.retain,
                ))

    for msg in snapshot.retained_messages.values():
        _check(msg, retained_delivery=True)
    for msg in snapshot.live_messages:
        _check(msg, retained_delivery=False)

    return findings


_PY_SCAN_ROOTS = ("apps/minitos", "apps/terminal-oes", "apps/historian", "apps/simulator-runner")
_GD_SCAN_ROOTS = ("clients/godot-open-terminal",)
_SKIP_DIR_PARTS = frozenset({"migrations", "tests", "node_modules", "addons", ".godot", "__pycache__"})


def _is_skipped(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    if any(part in _SKIP_DIR_PARTS for part in rel.parts[:-1]):
        return True
    name = rel.name
    return name.startswith("test_") or name.endswith("_test.py") or name.startswith("tests")


def _string_fragments(node: ast.AST | None) -> str:
    if node is None:
        return ""
    return "".join(
        sub.value for sub in ast.walk(node) if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
    )


class _RetainSite:
    def __init__(self, path, lineno, kind, retain_node, topic_text, empty_payload):
        self.path = path
        self.lineno = lineno
        self.kind = kind  # "publish" | "will" | "outbox"
        self.retain_node = retain_node
        self.topic_text = topic_text
        self.empty_payload = empty_payload


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _dict_retain_value(node: ast.AST) -> ast.AST | None:
    if isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == "retain":
                return v
    return None


def _retain_arg(call: ast.Call, positional_index: int) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == "retain":
            return kw.value
        if kw.arg is None:  # **{"retain": ...}
            val = _dict_retain_value(kw.value)
            if val is not None:
                return val
    if len(call.args) > positional_index:
        return call.args[positional_index]
    return None


def _assignments_by_scope(tree: ast.AST) -> dict[int, dict[str, list[ast.AST]]]:
    scopes: dict[int, dict[str, list[ast.AST]]] = {id(tree): {}}

    def visit(node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scopes.setdefault(id(child), {})
                visit(child, child)
                continue
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    if isinstance(target, ast.Name):
                        scopes.setdefault(id(scope), {}).setdefault(target.id, []).append(child.value)
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name) and child.value is not None:
                scopes.setdefault(id(scope), {}).setdefault(child.target.id, []).append(child.value)
            visit(child, scope)

    visit(tree, tree)
    return scopes


def _names_in(node: ast.AST) -> list[str]:
    names = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.append(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.append(sub.attr)
        elif isinstance(sub, ast.Call):
            names.append(_call_name(sub))
    return names


def _resolve_topic_text(node, local, module_scope, depth=0) -> str:
    if node is None:
        return ""
    text = _string_fragments(node)
    names = _names_in(node)
    if depth < 3:
        for nm in names:
            for value in list(local.get(nm, [])) + list(module_scope.get(nm, [])):
                text += " " + _resolve_topic_text(value, local, module_scope, depth + 1)
    for nm in names:
        text += " " + nm
    return text


def _is_outbox_create(call: ast.Call) -> bool:
    f = call.func
    return (
        isinstance(f, ast.Attribute) and f.attr == "create"
        and isinstance(f.value, ast.Attribute) and f.value.attr == "objects"
        and isinstance(f.value.value, ast.Name) and f.value.value.id in ("IntegrationOutbox", "OutboxEvent")
    )


def _collect_python_sites(path: Path, root: Path, findings: list[Finding]):
    rel = str(path.relative_to(root))
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except SyntaxError as exc:
        findings.append(Finding(
            pillar=PILLAR_D, severity="error", code="source_parse_failed", entity=rel,
            message=f"Could not parse {rel}: {exc}",
        ))
        return []
    scopes = _assignments_by_scope(tree)
    module_scope = scopes.get(id(tree), {})
    out = []

    def walk(node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            child_scope = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else scope
            if isinstance(child, ast.Call):
                name = _call_name(child)
                local = scopes.get(id(scope), {})
                if name in ("publish", "will_set") and child.args:
                    topic_node = child.args[0]
                    payload_node = child.args[1] if len(child.args) > 1 else next(
                        (kw.value for kw in child.keywords if kw.arg == "payload"), None)
                    empty = isinstance(payload_node, ast.Constant) and payload_node.value in (b"", "")
                    out.append((_RetainSite(
                        rel, child.lineno, "will" if name == "will_set" else "publish",
                        _retain_arg(child, 3), _resolve_topic_text(topic_node, local, module_scope), empty,
                    ), local, module_scope))
                elif _is_outbox_create(child):
                    topic_node = next((kw.value for kw in child.keywords if kw.arg == "topic"), None)
                    retain_node = next((kw.value for kw in child.keywords if kw.arg == "retain"), None)
                    if retain_node is None:
                        for kw in child.keywords:
                            if kw.arg is None:
                                retain_node = _dict_retain_value(kw.value)
                    out.append((_RetainSite(
                        rel, child.lineno, "outbox", retain_node,
                        _resolve_topic_text(topic_node, local, module_scope), False,
                    ), local, module_scope))
            walk(child, child_scope)

    walk(tree, tree)
    return out


def _classify_static_topic(text: str) -> str:
    """Return 'host_state', 'state', 'non_state', or 'unknown'."""
    if "spBv1.0/STATE/" in text:
        return "host_state"
    if "spBv1.0" in text:
        return "non_state"
    if re.search(r"/state(?![-\w])", text) or re.search(r"\w*state_topic\b", text):
        return "state"
    if any(k in text for k in ("released", "execution", "status-changed", "state-changed",
                               "created", "published", "command")):
        return "non_state"
    return "unknown"


def _truth_values(node, local, module_scope, depth=0) -> set[str]:
    """Possible truth values of a retain expression: subset of {true,false,forwarded,unknown}."""
    if node is None:
        return {"false"}  # paho default retain=False; outbox model default False
    if isinstance(node, ast.Constant):
        return {"true" if bool(node.value) else "false"}
    if isinstance(node, ast.Name):
        if depth > 3:
            return {"unknown"}
        values = list(local.get(node.id, [])) + list(module_scope.get(node.id, []))
        if not values:
            return {"unknown"}
        out: set[str] = set()
        for v in values:
            out |= _truth_values(v, local, module_scope, depth + 1)
        return out
    if isinstance(node, ast.Attribute) and node.attr == "retain":
        return {"forwarded"}  # outbox row flag; the row creators are audited separately
    if isinstance(node, ast.IfExp):
        return (_truth_values(node.body, local, module_scope, depth + 1)
                | _truth_values(node.orelse, local, module_scope, depth + 1))
    return {"unknown"}


def _strip_gd_comments(text: str) -> str:
    out_lines = []
    for line in text.splitlines():
        in_str = None
        cut = len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            elif ch in ('"', "'"):
                in_str = ch
            elif ch == "#":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def _split_args(arg_text: str) -> list[str]:
    args, depth, cur, in_str = [], 0, "", None
    for ch in arg_text:
        if in_str:
            cur += ch
            if ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'"):
            in_str = ch
            cur += ch
        elif ch in "([{":
            depth += 1
            cur += ch
        elif ch in ")]}":
            depth -= 1
            cur += ch
        elif ch == "," and depth == 0:
            args.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        args.append(cur.strip())
    return args


def _gd_calls(text: str, callee: str) -> list[tuple[int, list[str]]]:
    calls = []
    for m in re.finditer(r"(?<![\w.])" + re.escape(callee) + r"\s*\(", text):
        i = m.end()
        depth, in_str, j = 1, None, m.end()
        while j < len(text) and depth:
            ch = text[j]
            if in_str:
                if ch == "\\":
                    j += 2
                    continue
                if ch == in_str:
                    in_str = None
            elif ch in ('"', "'"):
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            j += 1
        calls.append((text.count("\n", 0, m.start()) + 1, _split_args(text[i:j - 1])))
    return calls


def _gd_wrapper_called_retained(root: Path, param: str) -> bool:
    """True if any Godot script passes literal true as a publish retain argument."""
    for scan_root in _GD_SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            continue
        for path in base.rglob("*.gd"):
            if _is_skipped(path, root) or "mqttexample" in path.name:
                continue
            text = _strip_gd_comments(path.read_text(encoding="utf-8"))
            for callee in ("publish", "_publish"):
                for _lineno, args in _gd_calls(text, callee):
                    idx = 2 if callee == "publish" else 4
                    if len(args) > idx and args[idx].strip().lower() == "true":
                        return True
    return False


def _audit_godot(root: Path, findings: list[Finding]) -> int:
    scanned = 0
    manager_rel = "clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd"
    for scan_root in _GD_SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            findings.append(Finding(pillar=PILLAR_D, severity="error", code="source_file_missing",
                                    entity=scan_root, message=f"Expected Godot source dir {scan_root} not found."))
            continue
        for path in sorted(base.rglob("*.gd")):
            if _is_skipped(path, root) or "mqttexample" in path.name:
                continue
            rel = str(path.relative_to(root))
            text = _strip_gd_comments(path.read_text(encoding="utf-8"))
            if not any(tok in text for tok in (".publish(", "_publish(", "set_last_will(")):
                continue
            scanned += 1
            if rel == manager_rel and not re.search(r"func\s+_publish\s*\([^)]*retain\s*:=\s*false", text, re.S):
                findings.append(Finding(
                    pillar=PILLAR_D, severity="error", code="godot_sparkplug_default_retain_drift", entity=rel,
                    message="Godot SparkPlugMQTTManager._publish must default retain := false.",
                    expected="retain := false",
                ))
            # _publish(message_type, topic, payload, qos, retain := false): 5th arg explicit
            for lineno, args in _gd_calls(text, "_publish"):
                if len(args) >= 5 and args[4].strip().lower() not in ("false", "retain := false"):
                    findings.append(Finding(
                        pillar=PILLAR_D, severity="error", code="godot_sparkplug_message_retained",
                        entity=f"{rel}:{lineno}",
                        message=f"Godot Sparkplug _publish passes retain={args[4]!r}; Sparkplug messages must not be retained.",
                        expected=False, actual=args[4],
                    ))
            # mqtt.publish(topic, payload, retain, qos): retain is the 3rd arg; the manager
            # forwards its own "retain" parameter, whose default and callers are checked above.
            for lineno, args in _gd_calls(text, "publish"):
                if len(args) >= 3:
                    val = args[2].strip().lower()
                    if val == "false" or (val == "retain" and rel == manager_rel):
                        continue
                    if re.fullmatch(r"[a-z_]\w*", val) and not _gd_wrapper_called_retained(root, val):
                        # Forwarded wrapper parameter (e.g. MqttUtils.publish(..., publishretain)):
                        # only a drift if some caller passes literal true.
                        continue
                    findings.append(Finding(
                        pillar=PILLAR_D, severity="error", code="godot_mqtt_publish_retained",
                        entity=f"{rel}:{lineno}",
                        message=f"Godot publish passes retain={args[2]!r}; expected false.",
                        expected=False, actual=args[2],
                    ))
            for lineno, args in _gd_calls(text, "set_last_will"):
                if len(args) >= 3 and args[2].strip().lower() != "false":
                    findings.append(Finding(
                        pillar=PILLAR_D, severity="error", code="godot_ndeath_lwt_retained",
                        entity=f"{rel}:{lineno}",
                        message=f"Godot set_last_will passes retain={args[2]!r}; Sparkplug wills must not be retained.",
                        expected=False, actual=args[2],
                    ))
    if not (root / manager_rel).is_file():
        findings.append(Finding(pillar=PILLAR_D, severity="error", code="source_file_missing",
                                entity=manager_rel, message=f"Expected {manager_rel} not found."))
    return scanned


def audit_source_publishers(repo_root: Path | str = _REPO_ROOT) -> list[Finding]:
    """Pillar (d) static codebase audit (advisory guard; the runtime audit is authoritative).

    TL m-2: parses every Python module under the MiniTOS / OES / historian /
    simulator-runner apps with ast (comments ignored) and every Godot script with
    comments stripped. Flags retain that is literally True, a variable that can
    be True, or unresolvable, on publish / will_set / outbox-create sites whose
    topic is not a retained-state topic (spBv1.0/STATE/... or scms/v2/.../state)
    and is not an empty-payload tombstone.
    """
    root = Path(repo_root)
    findings: list[Finding] = []
    scanned = 0
    host_state_retained_sites = 0

    for scan_root in _PY_SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            findings.append(Finding(pillar=PILLAR_D, severity="error", code="source_file_missing",
                                    entity=scan_root, message=f"Expected source dir {scan_root} not found."))
            continue
        for path in sorted(base.rglob("*.py")):
            if _is_skipped(path, root):
                continue
            scanned += 1
            for site, local, module_scope in _collect_python_sites(path, root, findings):
                truths = _truth_values(site.retain_node, local, module_scope)
                topic_kind = _classify_static_topic(site.topic_text)
                where = f"{site.path}:{site.lineno}"
                if "true" in truths or "unknown" in truths:
                    if topic_kind == "host_state":
                        host_state_retained_sites += 1
                        continue
                    if topic_kind == "state":
                        continue  # Plan 1 retained current-state publishers may retain
                    if site.empty_payload and "unknown" not in truths:
                        continue  # tombstone that clears a retained topic
                    findings.append(Finding(
                        pillar=PILLAR_D, severity="error",
                        code="static_retain_true_on_non_state_topic" if "true" in truths else "static_retain_unresolved",
                        entity=where,
                        message=(
                            f"{site.kind} in {where} may publish with retain=True on a "
                            f"{topic_kind} topic ({' '.join(site.topic_text.split())[:80]!r}); only retained-state "
                            "topics and tombstones may be retained."
                        ),
                        expected=False, actual=sorted(truths),
                    ))
                elif topic_kind == "host_state" and truths == {"false"} and site.retain_node is not None:
                    findings.append(Finding(
                        pillar=PILLAR_D, severity="error", code="oes_host_state_missing_retain_true",
                        entity=where,
                        message=f"Sparkplug Host Application STATE publish in {where} must set retain=True.",
                        expected=True, actual=False,
                    ))

    if host_state_retained_sites == 0:
        findings.append(Finding(
            pillar=PILLAR_D, severity="error", code="oes_host_state_missing_retain_true",
            entity="apps/terminal-oes",
            message="No retained Sparkplug Host Application STATE publish/will found in OES.",
            expected=True, actual=False,
        ))

    for rel, code in (
        ("apps/minitos/minitos_core/models.py", "minitos_outbox_default_retain_drift"),
        ("apps/terminal-oes/execution/models.py", "oes_outbox_default_retain_drift"),
    ):
        path = root / rel
        if not path.is_file():
            findings.append(Finding(pillar=PILLAR_D, severity="error", code="source_file_missing",
                                    entity=rel, message=f"Expected {rel} not found."))
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defaults = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "retain" for t in node.targets):
                call = node.value
                if isinstance(call, ast.Call) and _call_name(call) == "BooleanField":
                    defaults.append(next((kw.value for kw in call.keywords if kw.arg == "default"), None))
        if not defaults or any(not (isinstance(d, ast.Constant) and d.value is False) for d in defaults):
            findings.append(Finding(
                pillar=PILLAR_D, severity="error", code=code, entity=rel,
                message=f"{rel}: outbox retain must default to False.", expected="default=False",
            ))

    gd_scanned = _audit_godot(root, findings)

    reset_rel = "apps/minitos/minitos_core/scenarios/mqtt_reset.py"
    reset_path = root / reset_rel
    if not reset_path.is_file():
        findings.append(Finding(pillar=PILLAR_D, severity="error", code="source_file_missing",
                                entity=reset_rel, message=f"Expected {reset_rel} not found."))
    elif "spBv1.0/STATE/" not in reset_path.read_text(encoding="utf-8"):
        findings.append(Finding(
            pillar=PILLAR_D, severity="error", code="mqtt_reset_missing_state_protection", entity=reset_rel,
            message="mqtt_reset.py must protect spBv1.0/STATE/ from retained-topic clearing.",
        ))

    audit_source_publishers.last_stats = {  # type: ignore[attr-defined]
        "python_modules_scanned": scanned,
        "godot_mqtt_scripts_scanned": gd_scanned,
        "host_state_retained_sites": host_state_retained_sites,
    }
    return findings


# ---------------------------------------------------------------------------
# Combined verification entrypoint
# ---------------------------------------------------------------------------


def verify_uns_current_state(
    snapshot: BrokerSnapshot,
    db: DbSnapshot,
    *,
    checkpoint: str = CHECKPOINT_MID_RUN,
    expect_host_online: bool = True,
    require_retained_business_state: bool = True,
    include_source_audit: bool = False,
    repo_root: Path | str = _REPO_ROOT,
    rebirth_requested: bool = False,
    rebirth_target: tuple[str, str] | None = None,
    extra_findings: Iterable[Finding] = (),
    extra_metadata: dict[str, Any] | None = None,
) -> VerificationReport:
    """Run all four UNS current-state verification pillars and return a structured report."""
    strict = require_retained_business_state
    findings: list[Finding] = list(extra_findings)
    findings.extend(
        check_cold_subscriber_parity(
            snapshot,
            db,
            checkpoint=checkpoint,
            expect_host_online=expect_host_online,
            require_retained_business_state=require_retained_business_state,
        )
    )
    findings.extend(check_stale_ghost_retained(snapshot, db, checkpoint=checkpoint))
    findings.extend(check_che_sparkplug_parity(snapshot, db, checkpoint=checkpoint, strict=strict))
    findings.extend(audit_retain_policy(snapshot))
    source_stats: dict[str, Any] | None = None
    if include_source_audit:
        findings.extend(audit_source_publishers(repo_root))
        source_stats = getattr(audit_source_publishers, "last_stats", None)

    # TL M-2: rebirth requested but no active session / rebirth target.
    rebirth_answered: bool | None = None
    if rebirth_requested:
        if rebirth_target is None:
            findings.append(Finding(
                pillar=PILLAR_C,
                severity="error" if strict else "warning",
                code="rebirth_requested_without_active_session",
                message=(
                    "--request-rebirth was set but there is no active simulation session with "
                    "Sparkplug group/node ids, so no NCMD Rebirth was sent."
                ),
            ))
            rebirth_answered = False
        else:
            rebirth_answered = bool(snapshot.nbirth_by_node or snapshot.che_sparkplug_by_device)
            if not rebirth_answered:
                findings.append(Finding(
                    pillar=PILLAR_C,
                    severity="error" if strict else "warning",
                    code="rebirth_not_answered",
                    message=(
                        f"NCMD Rebirth sent to spBv1.0/{rebirth_target[0]}/NCMD/{rebirth_target[1]} but no "
                        "NBIRTH/DBIRTH/DDATA arrived within the rebirth wait."
                    ),
                ))

    sparkplug_observed = bool(snapshot.che_sparkplug_by_device)
    pillars_not_observed: list[str] = []
    if db.equipment and not sparkplug_observed:
        pillars_not_observed.append(PILLAR_C)
    if not db.equipment and not sparkplug_observed:
        pillars_not_observed.append(PILLAR_C)

    metadata: dict[str, Any] = {
        "enterprise_code": db.enterprise_code,
        "site_code": db.site_code,
        "reset_epoch": db.reset_epoch,
        "session_id": db.session_id,
        "session_active": db.session_active,
        "minitos_state_loaded": db.minitos_state_loaded,
        "minitos_state_source": db.minitos_state_source,
        "minitos_carrier_visits": len(db.carrier_visits),
        "minitos_container_visits": len(db.container_visits),
        "minitos_orders": len(db.minitos_orders),
        "oes_orders": len(db.oes_orders),
        "retained_topic_count": len(snapshot.retained_messages),
        "live_message_count": len(snapshot.live_messages),
        "sparkplug_che_count": len(snapshot.che_sparkplug_by_device),
        "sparkplug_observed": sparkplug_observed,
        "sparkplug_decode_failures": len(snapshot.sparkplug_decode_failures),
        "db_equipment_count": len(db.equipment),
        "rebirth_requested": rebirth_requested,
        "rebirth_target": list(rebirth_target) if rebirth_target else None,
        "rebirth_answered": rebirth_answered,
        "require_retained_business_state": require_retained_business_state,
        "pillars_not_observed": pillars_not_observed,
    }
    if source_stats is not None:
        metadata["static_audit"] = source_stats
    if extra_metadata:
        metadata.update(extra_metadata)

    return VerificationReport(checkpoint=checkpoint, findings=findings, metadata=metadata)


# ---------------------------------------------------------------------------
# Live broker & OES/MiniTOS adapters (used by CLI against Compose / test host)
# ---------------------------------------------------------------------------


def collect_broker_snapshot(
    *,
    host: str = "127.0.0.1",
    port: int = 1883,
    settle_seconds: float = 1.5,
    filters: tuple[str, ...] = ("scms/#", "spBv1.0/#"),
    rebirth_target: tuple[str, str] | None = None,
    rebirth_wait_seconds: float = 3.0,
    username: str | None = None,
    password: str | None = None,
    connack_timeout_seconds: float = 5.0,
) -> BrokerSnapshot:
    """Connect as a fresh cold subscriber, collect retained state + optional Sparkplug rebirth.

    Waits for a successful MQTT CONNACK before subscribing. A refused connection,
    a broker that accepts and drops, a hang before CONNACK, or a rejected CONNACK
    raises RuntimeError instead of returning an empty snapshot.
    """
    import paho.mqtt.client as mqtt

    retained: list[BrokerMessage] = []
    live: list[BrokerMessage] = []

    def _on_message(_client: Any, _userdata: Any, message: Any) -> None:
        bm = BrokerMessage(
            topic=str(message.topic),
            payload=bytes(message.payload or b""),
            retain=bool(message.retain),
            qos=int(message.qos),
            received_at=time.time(),
        )
        if bm.retain:
            retained.append(bm)
        else:
            live.append(bm)

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"qa-uns-verify-{os.getpid()}-{int(time.time() * 1000) % 100000}",
        clean_session=True,
    )
    if username:
        client.username_pw_set(username, password)
    client.on_message = _on_message

    connack = threading.Event()
    outcome: dict[str, Any] = {}

    def _on_connect(_client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None) -> None:
        outcome["reason_code"] = reason_code
        connack.set()

    def _on_disconnect(
        _client: Any,
        _userdata: Any,
        _flags: Any,
        reason_code: Any,
        _properties: Any = None,
    ) -> None:
        if "reason_code" not in outcome:
            outcome["disconnected_before_connack"] = True
            outcome["disconnect_reason"] = reason_code
            connack.set()

    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    try:
        client.connect(host, port, keepalive=30)
    except OSError as exc:
        raise RuntimeError(
            f"MQTT broker at {host}:{port} refused the connection before CONNACK: {exc}"
        ) from exc

    client.loop_start()
    try:
        if not connack.wait(connack_timeout_seconds):
            raise RuntimeError(
                f"MQTT broker at {host}:{port} did not send CONNACK within {connack_timeout_seconds:g}s"
            )
        if outcome.get("disconnected_before_connack"):
            raise RuntimeError(
                f"MQTT broker at {host}:{port} closed the connection before CONNACK"
            )
        reason_code = outcome.get("reason_code")
        failed = bool(getattr(reason_code, "is_failure", reason_code != 0))
        if failed:
            raise RuntimeError(
                f"MQTT broker at {host}:{port} rejected the connection (CONNACK {reason_code})"
            )
        for topic_filter in filters:
            client.subscribe(topic_filter, qos=1)
        time.sleep(settle_seconds)
        if rebirth_target is not None:
            group_id, node_id = rebirth_target
            ncmd_topic = f"spBv1.0/{group_id}/NCMD/{node_id}"
            info = client.publish(ncmd_topic, encode_rebirth_ncmd(), qos=1, retain=False)
            info.wait_for_publish(timeout=5)
            time.sleep(rebirth_wait_seconds)
    finally:
        client.loop_stop()
        client.disconnect()

    return BrokerSnapshot.from_messages(retained=retained, live=live)


def _http_get_json(url: str, *, token: str | None = None, timeout: float = 10.0) -> Any:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-OES-Token"] = token
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _unwrap_results(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return payload["results"]
    return []


MINITOS_PROBE_MARKER = "UNS_MINITOS_JSON "


class MinitosStateError(RuntimeError):
    """MiniTOS state could not be loaded (fail loudly, TL M-1)."""


def parse_minitos_probe_output(stdout: str) -> dict[str, Any]:
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith(MINITOS_PROBE_MARKER):
            return json.loads(line[len(MINITOS_PROBE_MARKER):])
    raise MinitosStateError("MiniTOS probe printed no UNS_MINITOS_JSON line")


def load_minitos_state_via_compose(
    *,
    site_code: str,
    compose: str | None = None,
    probe_path: Path | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run the read-only MiniTOS probe inside the minitos container (docker compose exec)."""
    probe = probe_path or (_THIS_DIR / "probe_minitos_state.py")
    command = shlex.split(compose or os.environ.get("COMPOSE", "docker compose")) + [
        "exec", "-T", "-e", f"UNS_SITE_CODE={site_code}", "minitos", "python", "manage.py", "shell",
    ]
    try:
        proc = subprocess.run(
            command, input=probe.read_text(encoding="utf-8"), capture_output=True, text=True,
            timeout=timeout, cwd=_REPO_ROOT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MinitosStateError(f"MiniTOS probe failed: {type(exc).__name__}: {exc}") from exc
    if proc.returncode != 0:
        raise MinitosStateError(
            f"MiniTOS probe exit {proc.returncode}: {(proc.stderr or '')[-400:]}"
        )
    state = parse_minitos_probe_output(proc.stdout)
    if not state.get("ok"):
        raise MinitosStateError(f"MiniTOS probe error: {state.get('error')}")
    return state


def apply_minitos_state(db: DbSnapshot, state: dict[str, Any], source: str) -> None:
    """Fill MiniTOS entities + reset_epoch from probe JSON (probe or legacy POL-14 shapes)."""
    epoch = state.get("reset_epoch")
    db.reset_epoch = str(epoch).strip() if isinstance(epoch, str) and epoch.strip() else None
    site = state.get("site")
    if isinstance(site, dict):
        db.site_lifecycle_status = site.get("lifecycle_status")
    db.carrier_visits = {}
    db.container_visits = {}
    db.minitos_orders = {}
    visits = state.get("carrier_visits")
    if isinstance(visits, list):
        for v in visits:
            if isinstance(v, dict) and v.get("id") is not None:
                db.carrier_visits[int(v["id"])] = v
    visit = state.get("visit")
    if isinstance(visit, dict) and visit.get("id") is not None:
        db.carrier_visits[int(visit["id"])] = visit
    for cv in state.get("container_visits", state.get("containers", [])) or []:
        if isinstance(cv, dict) and cv.get("id") is not None:
            db.container_visits[int(cv["id"])] = cv
    for order in state.get("orders", []) or []:
        if isinstance(order, dict) and order.get("id") is not None:
            db.minitos_orders[int(order["id"])] = order
    db.minitos_state_loaded = True
    db.minitos_state_source = source


def fetch_live_db_snapshot(
    *,
    oes_url: str,
    site_code: str = "test-terminal",
    enterprise_code: str = "terminal-velocity",
    host_id: str = "TERMINAL-OES",
    oes_token: str | None = None,
    minitos_state: dict[str, Any] | None = None,
    minitos_state_source: str = "",
) -> tuple[DbSnapshot, tuple[str, str] | None]:
    """Build a DbSnapshot from live OES REST API + MiniTOS probe JSON."""
    base = oes_url.rstrip("/")
    sites = _unwrap_results(_http_get_json(f"{base}/api/sites/", token=oes_token))
    site = next((s for s in sites if s.get("code") == site_code), sites[0] if sites else None)
    if site is None:
        raise RuntimeError(f"No site {site_code!r} found at {base}/api/sites/")

    ent = str(site.get("enterprise_code") or enterprise_code)
    s_code = str(site.get("code") or site_code)
    site_pk = site.get("id")

    sessions = _unwrap_results(_http_get_json(f"{base}/api/simulation-sessions/", token=oes_token))
    site_sessions = [s for s in sessions if s.get("site") == site_pk or s.get("site_code") == s_code]
    active_session = next((s for s in site_sessions if s.get("is_active")), None)
    rebirth_target: tuple[str, str] | None = None
    if active_session and active_session.get("sparkplug_group_id") and active_session.get("sparkplug_node_id"):
        rebirth_target = (
            str(active_session["sparkplug_group_id"]),
            str(active_session["sparkplug_node_id"]),
        )

    eq_rows = _unwrap_results(_http_get_json(f"{base}/api/equipment/", token=oes_token))
    equipment: dict[int, dict[str, Any]] = {}
    for row in eq_rows:
        if site_pk is not None and row.get("site") not in (None, site_pk):
            continue
        equipment[int(row["tos_che_id"])] = row

    order_rows = _unwrap_results(_http_get_json(f"{base}/api/orders/", token=oes_token))
    oes_orders: dict[int, dict[str, Any]] = {}
    for row in order_rows:
        if site_pk is not None and row.get("site") not in (None, site_pk):
            continue
        oes_orders[int(row["tos_order_id"])] = row

    db = DbSnapshot(
        enterprise_code=ent,
        site_code=s_code,
        host_id=host_id,
        session_id=str(active_session["id"]) if active_session else None,
        session_active=active_session is not None,
        oes_orders=oes_orders,
        equipment=equipment,
    )
    if minitos_state is not None:
        apply_minitos_state(db, minitos_state, minitos_state_source or "json")
    return db, rebirth_target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UNS Current-State Verification Suite CLI")
    parser.add_argument("--checkpoint", choices=VALID_CHECKPOINTS, default=CHECKPOINT_MID_RUN,
                        help="Lifecycle checkpoint being verified.")
    parser.add_argument("--audit-source-only", action="store_true", help="Run only Pillar (d) static codebase audit.")
    parser.add_argument("--include-source-audit", action="store_true", help="Include Pillar (d) static codebase audit.")
    parser.add_argument("--mqtt-host", default=os.environ.get("E2E_MQTT_HOST", os.environ.get("MQTT_HOST", "127.0.0.1")))
    parser.add_argument("--mqtt-port", type=int, default=int(os.environ.get("MQTT_PORT", "1883")))
    parser.add_argument("--settle-seconds", type=float, default=1.5)
    parser.add_argument(
        "--oes-url",
        default=os.environ.get(
            "E2E_OES_URL",
            os.environ.get("OES_URL", f"http://127.0.0.1:{os.environ.get('OES_HTTP_PORT', '8010')}"),
        ),
    )
    parser.add_argument("--site-code", default=os.environ.get("SCMS_SITE_CODE", "test-terminal"))
    parser.add_argument("--enterprise-code", default=os.environ.get("SCMS_ENTERPRISE_CODE", "terminal-velocity"))
    parser.add_argument("--host-id", default=os.environ.get("SPARKPLUG_HOST_ID", "TERMINAL-OES"))
    parser.add_argument("--minitos-state-json", help="MiniTOS probe JSON file (instead of running the probe).")
    parser.add_argument(
        "--minitos-probe", choices=("compose", "none"), default="compose",
        help="How to load live MiniTOS state: 'compose' runs tests/e2e/probe_minitos_state.py via "
             "docker compose exec (default); 'none' skips it (reported as a warning/error).",
    )
    parser.add_argument("--compose", default=os.environ.get("COMPOSE", "docker compose"))
    parser.add_argument("--request-rebirth", action="store_true", help="Send NCMD Rebirth to active Godot node.")
    parser.add_argument("--rebirth-wait-seconds", type=float, default=3.0)
    parser.add_argument(
        "--require-sparkplug", action="store_true",
        help="Fail if no Sparkplug DBIRTH/DDATA is observed (use at mid-run).",
    )
    parser.add_argument(
        "--strict-retained-state", action="store_true",
        help="Fail (error) if retained scms/v2/.../state topics are missing (UNS Explorer acceptance mode).",
    )
    parser.add_argument("--report-json", help="Write JSON report to this path.")
    parser.add_argument("--report-md", help="Write Markdown report to this path.")
    args = parser.parse_args(argv)

    if args.audit_source_only:
        findings = audit_source_publishers(_REPO_ROOT)
        report = VerificationReport(
            checkpoint=args.checkpoint, findings=findings,
            metadata={"static_audit": getattr(audit_source_publishers, "last_stats", None)},
        )
    else:
        strict = args.strict_retained_state
        extra: list[Finding] = []
        minitos_state: dict[str, Any] | None = None
        source = ""
        try:
            if args.minitos_state_json:
                minitos_state = json.loads(Path(args.minitos_state_json).read_text(encoding="utf-8"))
                source = f"json:{args.minitos_state_json}"
                if minitos_state.get("ok") is False:
                    raise MinitosStateError(f"MiniTOS state file error: {minitos_state.get('error')}")
            elif args.minitos_probe == "compose":
                minitos_state = load_minitos_state_via_compose(site_code=args.site_code, compose=args.compose)
                source = "compose-exec:minitos"
        except (MinitosStateError, OSError, ValueError) as exc:
            minitos_state = None
            extra.append(Finding(
                pillar=PILLAR_A, severity="error", code="minitos_state_load_failed",
                message=f"MiniTOS state could not be loaded: {exc}",
            ))
        if minitos_state is None and not extra:
            extra.append(Finding(
                pillar=PILLAR_A, severity="error" if strict else "warning", code="minitos_state_not_loaded",
                message="MiniTOS state was not loaded (--minitos-probe none); MiniTOS parity and reset_epoch fencing are skipped.",
            ))

        oes_token = os.environ.get("OES_API_TOKEN")
        db, rebirth_target = fetch_live_db_snapshot(
            oes_url=args.oes_url,
            site_code=args.site_code,
            enterprise_code=args.enterprise_code,
            host_id=args.host_id,
            oes_token=oes_token,
            minitos_state=minitos_state,
            minitos_state_source=source,
        )
        if db.minitos_state_loaded and not db.reset_epoch:
            extra.append(Finding(
                pillar=PILLAR_A, severity="warning", code="no_reset_epoch_stored",
                message="MiniTOS has no stored reset epoch (reset without --reset-epoch); epoch fencing is skipped.",
            ))
        send_rebirth = args.request_rebirth and rebirth_target is not None
        try:
            snapshot = collect_broker_snapshot(
                host=args.mqtt_host,
                port=args.mqtt_port,
                settle_seconds=args.settle_seconds,
                rebirth_target=rebirth_target if send_rebirth else None,
                rebirth_wait_seconds=args.rebirth_wait_seconds,
            )
        except RuntimeError as exc:
            print(f"UNS current-state verification failed: {exc}", file=sys.stderr)
            return 1
        report = verify_uns_current_state(
            snapshot,
            db,
            checkpoint=args.checkpoint,
            require_retained_business_state=strict,
            include_source_audit=args.include_source_audit,
            rebirth_requested=args.request_rebirth,
            rebirth_target=rebirth_target if args.request_rebirth else None,
            extra_findings=extra,
        )
        if args.require_sparkplug and not snapshot.che_sparkplug_by_device:
            report.findings.append(Finding(
                pillar=PILLAR_C, severity="error", code="sparkplug_required_not_observed",
                message=f"--require-sparkplug: no Sparkplug DBIRTH/DDATA observed at {args.checkpoint}.",
            ))

    md = report.to_markdown()
    print(md)
    meta = report.metadata
    print(
        "UNS_SUMMARY "
        + json.dumps({
            "checkpoint": report.checkpoint,
            "passed": report.passed,
            "pillars": {k: v["status"] for k, v in report.summary_by_pillar().items()},
            "reset_epoch": meta.get("reset_epoch"),
            "minitos_state_loaded": meta.get("minitos_state_loaded"),
            "minitos_carrier_visits": meta.get("minitos_carrier_visits"),
            "minitos_container_visits": meta.get("minitos_container_visits"),
            "minitos_orders": meta.get("minitos_orders"),
            "session_active": meta.get("session_active"),
            "sparkplug_che_count": meta.get("sparkplug_che_count"),
            "db_equipment_count": meta.get("db_equipment_count"),
            "rebirth_requested": meta.get("rebirth_requested"),
            "rebirth_answered": meta.get("rebirth_answered"),
        }, sort_keys=True)
    )
    if args.report_json:
        Path(args.report_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_json).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    if args.report_md:
        Path(args.report_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_md).write_text(md, encoding="utf-8")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
