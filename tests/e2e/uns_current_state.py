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
import json
import math
import os
import re
import sys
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
TERMINAL_ORDER_STATUSES = frozenset({
    "completed",
    "complete",
    "complete_with_exception",
    "cancelled",
    "canceled",
    "failed",
})
TERMINAL_VISIT_STATUSES = frozenset({
    "departed",
    "cancelled",
    "canceled",
    "complete",
    "completed",
})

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
        description="Retained MiniTOS CarrierVisit current state (tombstoned on departure/reset).",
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
            doc = decode_payload(msg.payload)
            metrics = metrics_by_name(doc)
        except Exception:
            return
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

    def summary_by_pillar(self) -> dict[str, dict[str, int | bool]]:
        out: dict[str, dict[str, int | bool]] = {}
        for pillar in ALL_PILLARS:
            errs = sum(1 for f in self.findings if f.pillar == pillar and f.severity == "error")
            warns = sum(1 for f in self.findings if f.pillar == pillar and f.severity == "warning")
            out[pillar] = {"passed": errs == 0, "errors": errs, "warnings": warns}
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
            status = "PASS" if stats["passed"] else "FAIL"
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
        ("tos/carrier-visits", db.carrier_visits, TERMINAL_VISIT_STATUSES, "carrier_visit"),
        ("tos/container-visits", db.container_visits, TERMINAL_VISIT_STATUSES, "container_visit"),
        ("tos/orders", db.minitos_orders, TERMINAL_ORDER_STATUSES, "minitos_order"),
        ("oes/orders", db.oes_orders, TERMINAL_ORDER_STATUSES, "oes_order"),
        ("oes/equipment", db.equipment, frozenset(), "equipment"),
    ]

    missing_severity = "error" if require_retained_business_state else "warning"

    for subpath, entities, terminal_statuses, label in entity_specs:
        for entity_id, entity_row in sorted(entities.items()):
            db_status = str(entity_row.get("status") or "").strip().lower()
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
                        f"Active {label} {entity_id} (status={db_status or 'active'}) in DB has no "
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
        "scms.tos.carrier_visit.state": (db.carrier_visits, TERMINAL_VISIT_STATUSES, "carrier_visit"),
        "scms.tos.container_visit.state": (db.container_visits, TERMINAL_VISIT_STATUSES, "container_visit"),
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

        # Reset-epoch staleness check on any scms/v2 retained state payload
        payload = msg.json_payload()
        if payload is not None and db.reset_epoch:
            msg_epoch = _extract_reset_epoch(payload)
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


def check_che_sparkplug_parity(
    snapshot: BrokerSnapshot,
    db: DbSnapshot,
    *,
    checkpoint: str = CHECKPOINT_MID_RUN,
) -> list[Finding]:
    """Pillar (c): verify per-CHE Sparkplug B DBIRTH/DDATA matches OES EquipmentState."""
    findings: list[Finding] = []
    matched_devices: set[str] = set()

    for che_id, che_row in sorted(db.equipment.items()):
        che_name = str(che_row.get("name") or f"CHE_{che_id}")
        entity_label = f"CHE:{che_id}({che_name})"
        spb = _match_che_sparkplug(che_id, che_row, snapshot.che_sparkplug_by_device)

        if spb is None:
            if db.session_active or bool(che_row.get("device_connected")):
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

        # 6. Current block parity (when both sides report it)
        if "Location/CurrentBlockId" in metrics and che_row.get("current_block_id") is not None:
            try:
                spb_block = int(metrics["Location/CurrentBlockId"])
                db_block = int(che_row["current_block_id"])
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
                        f"but OES current_block_id={db_block}."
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
    """Pillar (d) runtime audit: verify every observed message obeys retain policy."""
    findings: list[Finding] = []
    seen_violations: set[tuple[str, str]] = set()

    all_messages = list(snapshot.retained_messages.values()) + list(snapshot.live_messages)
    for msg in all_messages:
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
            continue

        # Empty-payload tombstone with retain=True is valid ONLY for retained-state topics
        is_tombstone = msg.retain and len(msg.payload) == 0
        if is_tombstone and rule.expected_retain:
            continue

        if msg.retain != rule.expected_retain:
            key = ("retain_flag_violation", msg.topic)
            if key not in seen_violations:
                seen_violations.add(key)
                findings.append(Finding(
                    pillar=PILLAR_D,
                    severity="error",
                    code="retain_flag_violation",
                    topic=msg.topic,
                    message=(
                        f"Topic {msg.topic!r} ({rule.name}) published with retain={msg.retain}, "
                        f"policy requires retain={rule.expected_retain}."
                    ),
                    expected=rule.expected_retain,
                    actual=msg.retain,
                ))

    return findings


def audit_source_publishers(repo_root: Path | str = _REPO_ROOT) -> list[Finding]:
    """Pillar (d) static codebase audit: verify publishers across MiniTOS, OES, and Godot."""
    root = Path(repo_root)
    findings: list[Finding] = []

    def _read_text(rel_path: str) -> str | None:
        path = root / rel_path
        if not path.is_file():
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="source_file_missing",
                entity=rel_path,
                message=f"Expected publisher source file {rel_path} not found.",
            ))
            return None
        return path.read_text(encoding="utf-8")

    # 1. MiniTOS IntegrationOutbox default retain=False + event services never set retain=True
    minitos_models = _read_text("apps/minitos/minitos_core/models.py")
    if minitos_models is not None and not re.search(
        r"retain\s*=\s*models\.BooleanField\(\s*default\s*=\s*False\s*\)", minitos_models
    ):
        findings.append(Finding(
            pillar=PILLAR_D,
            severity="error",
            code="minitos_outbox_default_retain_drift",
            entity="apps/minitos/minitos_core/models.py",
            message="MiniTOS IntegrationOutbox.retain must default to False.",
            expected="default=False",
        ))

    for rel in (
        "apps/minitos/minitos_core/services/order_execution.py",
        "apps/minitos/minitos_core/services/site_sync.py",
        "apps/minitos/minitos_core/services/status_events.py",
    ):
        text = _read_text(rel)
        if text is not None and re.search(r"retain\s*=\s*True", text):
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="minitos_event_publisher_retain_true",
                entity=rel,
                message=f"MiniTOS event service {rel} sets retain=True on a non-retained business event.",
                expected=False,
                actual=True,
            ))

    # 2. OES OutboxEvent default retain=False + event/command producers never set retain=True
    oes_models = _read_text("apps/terminal-oes/execution/models.py")
    if oes_models is not None and not re.search(
        r"retain\s*=\s*models\.BooleanField\(\s*default\s*=\s*False\s*\)", oes_models
    ):
        findings.append(Finding(
            pillar=PILLAR_D,
            severity="error",
            code="oes_outbox_default_retain_drift",
            entity="apps/terminal-oes/execution/models.py",
            message="OES OutboxEvent.retain must default to False.",
            expected="default=False",
        ))

    for rel in (
        "apps/terminal-oes/execution/services/events.py",
        "apps/terminal-oes/execution/services/equipment_state.py",
        "apps/terminal-oes/execution/services/dispatch.py",
    ):
        text = _read_text(rel)
        if text is not None and re.search(r"retain\s*=\s*True", text):
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="oes_event_publisher_retain_true",
                entity=rel,
                message=f"OES event/command service {rel} sets retain=True on a non-retained topic.",
                expected=False,
                actual=True,
            ))

    # 3. OES Sparkplug Host Application STATE topic MUST set retain=True (LWT + ONLINE/OFFLINE)
    for rel in (
        "apps/terminal-oes/execution/mqtt.py",
        "apps/terminal-oes/execution/management/commands/run_mqtt_consumer.py",
    ):
        text = _read_text(rel)
        if text is not None and "spBv1.0/STATE/" in text:
            if not re.search(r"retain\s*=\s*True", text):
                findings.append(Finding(
                    pillar=PILLAR_D,
                    severity="error",
                    code="oes_host_state_missing_retain_true",
                    entity=rel,
                    message=f"OES Host Application STATE publisher {rel} must set retain=True.",
                    expected=True,
                    actual=False,
                ))

    # 4. Godot SparkPlugMQTTManager.gd MUST default retain := false and never pass retain=true
    godot_spb = _read_text("clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd")
    if godot_spb is not None:
        if "retain := false" not in godot_spb:
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="godot_sparkplug_default_retain_drift",
                entity="clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd",
                message="Godot SparkPlugMQTTManager._publish must default retain := false.",
                expected="retain := false",
            ))
        if re.search(r"set_last_will\([^)]*,\s*true\s*,", godot_spb):
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="godot_ndeath_lwt_retained",
                entity="clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd",
                message="Godot Sparkplug NDEATH LWT must have retain=false per Sparkplug 3.0.",
                expected=False,
                actual=True,
            ))
        for msg_type in ("NBIRTH", "NDEATH", "NDATA", "DBIRTH", "DDEATH", "DDATA"):
            if re.search(rf'_publish\("{msg_type}"[^)]*,\s*true\s*\)', godot_spb):
                findings.append(Finding(
                    pillar=PILLAR_D,
                    severity="error",
                    code="godot_sparkplug_message_retained",
                    entity="clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd",
                    message=f"Godot Sparkplug {msg_type} publish must not pass retain=true.",
                    expected=False,
                    actual=True,
                ))

    # 5. MiniTOS mqtt_reset.py MUST protect spBv1.0/STATE/ and publish retain=True tombstones
    mqtt_reset = _read_text("apps/minitos/minitos_core/scenarios/mqtt_reset.py")
    if mqtt_reset is not None:
        if "spBv1.0/STATE/" not in mqtt_reset:
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="mqtt_reset_missing_state_protection",
                entity="apps/minitos/minitos_core/scenarios/mqtt_reset.py",
                message="mqtt_reset.py must protect spBv1.0/STATE/ from retained-topic clearing.",
            ))
        if "retain=True" not in mqtt_reset:
            findings.append(Finding(
                pillar=PILLAR_D,
                severity="error",
                code="mqtt_reset_missing_tombstone_retain",
                entity="apps/minitos/minitos_core/scenarios/mqtt_reset.py",
                message="mqtt_reset.py must publish empty tombstones with retain=True.",
            ))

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
) -> VerificationReport:
    """Run all four UNS current-state verification pillars and return a structured report."""
    findings: list[Finding] = []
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
    findings.extend(check_che_sparkplug_parity(snapshot, db, checkpoint=checkpoint))
    findings.extend(audit_retain_policy(snapshot))
    if include_source_audit:
        findings.extend(audit_source_publishers(repo_root))

    return VerificationReport(
        checkpoint=checkpoint,
        findings=findings,
        metadata={
            "enterprise_code": db.enterprise_code,
            "site_code": db.site_code,
            "reset_epoch": db.reset_epoch,
            "session_id": db.session_id,
            "retained_topic_count": len(snapshot.retained_messages),
            "sparkplug_che_count": len(snapshot.che_sparkplug_by_device),
            "db_equipment_count": len(db.equipment),
            "require_retained_business_state": require_retained_business_state,
        },
    )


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
) -> BrokerSnapshot:
    """Connect as a fresh cold subscriber, collect retained state + optional Sparkplug rebirth."""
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
    client.connect(host, port, keepalive=30)
    for topic_filter in filters:
        client.subscribe(topic_filter, qos=1)
    client.loop_start()
    try:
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


def fetch_live_db_snapshot(
    *,
    oes_url: str,
    site_code: str = "test-terminal",
    enterprise_code: str = "terminal-velocity",
    host_id: str = "TERMINAL-OES",
    oes_token: str | None = None,
    minitos_state: dict[str, Any] | None = None,
) -> tuple[DbSnapshot, tuple[str, str] | None]:
    """Build a DbSnapshot from live OES REST API + optional MiniTOS probe JSON."""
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
        che_id = int(row["tos_che_id"])
        equipment[che_id] = row

    order_rows = _unwrap_results(_http_get_json(f"{base}/api/orders/", token=oes_token))
    oes_orders: dict[int, dict[str, Any]] = {}
    for row in order_rows:
        if site_pk is not None and row.get("site") not in (None, site_pk):
            continue
        oes_orders[int(row["tos_order_id"])] = row

    carrier_visits: dict[int, dict[str, Any]] = {}
    container_visits: dict[int, dict[str, Any]] = {}
    minitos_orders: dict[int, dict[str, Any]] = {}
    reset_epoch: str | None = None

    if minitos_state:
        reset_epoch = minitos_state.get("reset_epoch")
        visit = minitos_state.get("visit")
        if isinstance(visit, dict) and visit.get("id") is not None:
            carrier_visits[int(visit["id"])] = visit
        for cv in minitos_state.get("containers", []):
            if isinstance(cv, dict) and cv.get("id") is not None:
                container_visits[int(cv["id"])] = cv
        for order in minitos_state.get("orders", []):
            if isinstance(order, dict) and order.get("id") is not None:
                minitos_orders[int(order["id"])] = order

    db = DbSnapshot(
        enterprise_code=ent,
        site_code=s_code,
        host_id=host_id,
        reset_epoch=reset_epoch,
        session_id=str(active_session["id"]) if active_session else None,
        session_active=active_session is not None,
        carrier_visits=carrier_visits,
        container_visits=container_visits,
        minitos_orders=minitos_orders,
        oes_orders=oes_orders,
        equipment=equipment,
    )
    return db, rebirth_target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UNS Current-State Verification Suite CLI")
    parser.add_argument(
        "--checkpoint",
        choices=VALID_CHECKPOINTS,
        default=CHECKPOINT_MID_RUN,
        help="Lifecycle checkpoint being verified.",
    )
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
    parser.add_argument("--minitos-state-json", help="Optional path to MiniTOS probe JSON file.")
    parser.add_argument("--request-rebirth", action="store_true", help="Send NCMD Rebirth to active Godot node.")
    parser.add_argument("--rebirth-wait-seconds", type=float, default=3.0)
    parser.add_argument(
        "--strict-retained-state",
        action="store_true",
        help="Fail (error) if retained scms/v2/.../state topics are missing (UNS Explorer acceptance mode).",
    )
    parser.add_argument("--report-json", help="Write JSON report to this path.")
    parser.add_argument("--report-md", help="Write Markdown report to this path.")
    args = parser.parse_args(argv)

    if args.audit_source_only:
        findings = audit_source_publishers(_REPO_ROOT)
        report = VerificationReport(checkpoint=args.checkpoint, findings=findings)
    else:
        minitos_state = None
        if args.minitos_state_json:
            minitos_state = json.loads(Path(args.minitos_state_json).read_text(encoding="utf-8"))
        oes_token = os.environ.get("OES_API_TOKEN")
        db, rebirth_target = fetch_live_db_snapshot(
            oes_url=args.oes_url,
            site_code=args.site_code,
            enterprise_code=args.enterprise_code,
            host_id=args.host_id,
            oes_token=oes_token,
            minitos_state=minitos_state,
        )
        snapshot = collect_broker_snapshot(
            host=args.mqtt_host,
            port=args.mqtt_port,
            settle_seconds=args.settle_seconds,
            rebirth_target=rebirth_target if args.request_rebirth else None,
            rebirth_wait_seconds=args.rebirth_wait_seconds,
        )
        report = verify_uns_current_state(
            snapshot,
            db,
            checkpoint=args.checkpoint,
            require_retained_business_state=args.strict_retained_state,
            include_source_audit=args.include_source_audit,
        )

    md = report.to_markdown()
    print(md)
    if args.report_json:
        Path(args.report_json).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    if args.report_md:
        Path(args.report_md).write_text(md, encoding="utf-8")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
