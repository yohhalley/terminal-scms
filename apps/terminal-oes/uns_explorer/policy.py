"""Plan 1 UNS Explorer: retain-flag policy matrix (design v0.2 §3.4).

Verbatim copy of `RETAIN_POLICY_RULES` and `classify_topic` from
`tests/e2e/uns_current_state.py` (the OES image has no `tests/` or
`contracts/`). `execution/test_uns_policy_drift.py` fails in CI when the two
drift. Change the QA suite first, then copy the block here unchanged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

POLICY_RETAINED = "retained_expected"
POLICY_NOT_RETAINED = "not_retained_expected"
POLICY_UNKNOWN = "unknown"


# ---- copied from tests/e2e/uns_current_state.py (keep in sync) ----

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


# ---- end of copied block ----


def policy_for(topic: str) -> tuple[str, str | None]:
    """Return (policy, rule name) for a topic; unclassified is `unknown`."""
    rule, _ = classify_topic(topic)
    if rule is None:
        return POLICY_UNKNOWN, None
    return (POLICY_RETAINED if rule.expected_retain else POLICY_NOT_RETAINED), rule.name
