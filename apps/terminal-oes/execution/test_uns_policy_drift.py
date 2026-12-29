"""Plan 1 UNS Explorer: the OES copy of RETAIN_POLICY_RULES must not drift.

The OES image has no `tests/` or `contracts/`, so `uns_explorer/policy.py`
carries a copy of the QA suite's matrix (`tests/e2e/uns_current_state.py`).
This test runs in both OES CI jobs (SQLite and PostgreSQL) via
`python manage.py test`, like `apps/historian/tests/test_sparkplug_codec_drift.py`.
"""
import importlib.util
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SUITE_PATH = REPO_ROOT / "tests" / "e2e" / "uns_current_state.py"

SAMPLE_TOPICS = (
    "spBv1.0/STATE/TERMINAL-OES",
    "spBv1.0/MINI-TERMINAL/NBIRTH/GODOT-SANDBOX",
    "spBv1.0/MINI-TERMINAL/NDEATH/GODOT-SANDBOX",
    "spBv1.0/MINI-TERMINAL/DBIRTH/GODOT-SANDBOX/QC01",
    "spBv1.0/MINI-TERMINAL/DDATA/GODOT-SANDBOX/TT01",
    "spBv1.0/MINI-TERMINAL/DCMD/GODOT-SANDBOX/TT01",
    "spBv1.0/MINI-TERMINAL/XDATA/GODOT-SANDBOX",
    "scms/v2/ent/site/tos/site/state",
    "scms/v2/ent/site/tos/site/created",
    "scms/v2/ent/site/tos/configuration/published",
    "scms/v2/ent/site/tos/execution-context",
    "scms/v2/ent/site/tos/carrier-visits/3/state",
    "scms/v2/ent/site/tos/carrier-visits/3/status-changed",
    "scms/v2/ent/site/tos/container-visits/9/state",
    "scms/v2/ent/site/tos/container-visits/9/status-changed",
    "scms/v2/ent/site/tos/orders/12/state",
    "scms/v2/ent/site/tos/orders/12/released",
    "scms/v2/ent/site/oes/orders/12/state",
    "scms/v2/ent/site/oes/orders/12/execution",
    "scms/v2/ent/site/oes/equipment/4/state",
    "scms/v2/ent/site/oes/equipment/4/state-changed",
    "scms/v2/ent/site/oes/equipment/abc/state",
    "scms/v1/ent/site/tos/orders/12/released",
    "scms/v2/ent/site/unknown/thing",
)


def _load_suite():
    spec = importlib.util.spec_from_file_location("_uns_current_state_drift", SUITE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


def _rule_tuple(rule):
    return (rule.name, rule.pattern.pattern, rule.expected_retain, rule.category, rule.description)


class RetainPolicyDriftTests(unittest.TestCase):
    def setUp(self):
        if not SUITE_PATH.is_file():
            if os.getenv("CI"):
                self.fail(f"Missing {SUITE_PATH}: the policy drift test cannot run in CI.")
            self.skipTest("tests/e2e is not in this checkout (OES image).")
        self.suite = _load_suite()
        from uns_explorer import policy

        self.policy = policy

    def test_rules_match_the_qa_suite_exactly(self):
        suite_rules = [_rule_tuple(rule) for rule in self.suite.RETAIN_POLICY_RULES]
        oes_rules = [_rule_tuple(rule) for rule in self.policy.RETAIN_POLICY_RULES]
        self.assertEqual(oes_rules, suite_rules)

    def test_full_matrix_includes_the_six_planned_state_rows(self):
        names = {rule.name for rule in self.policy.RETAIN_POLICY_RULES if rule.expected_retain}
        self.assertEqual(names, {
            "sparkplug.host_state",
            "scms.tos.site.state",
            "scms.tos.execution_context",
            "scms.tos.carrier_visit.state",
            "scms.tos.container_visit.state",
            "scms.tos.order.state",
            "scms.oes.order.state",
            "scms.oes.equipment.state",
        })
        self.assertEqual(len(self.policy.RETAIN_POLICY_RULES), 17)

    def test_classification_matches_on_sample_topics(self):
        for topic in SAMPLE_TOPICS:
            with self.subTest(topic=topic):
                suite_rule, suite_groups = self.suite.classify_topic(topic)
                oes_rule, oes_groups = self.policy.classify_topic(topic)
                self.assertEqual(
                    suite_rule.name if suite_rule else None,
                    oes_rule.name if oes_rule else None,
                )
                self.assertEqual(suite_groups, oes_groups)
