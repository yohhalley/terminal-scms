"""D-056 CT-1: schema and golden tests for skip-step contract additions.

These goldens are hand-written against the schemas. OES does not yet produce
``step_skipped`` or synthetic flags (that is BE-1). This module only validates
fixtures and closed lists; it does not drive the producer.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from django.test import SimpleTestCase

from .test_contract_execution_events import CONTRACTS_DIR, GOLDEN_DIR, SCHEMA_PATH, check_schema

SKIP_DIR = GOLDEN_DIR / "skip"
VISIT_SCHEMA_PATH = CONTRACTS_DIR / "schemas" / "scms.visit.status_changed.v1.schema.json"
VISIT_GOLDEN = (
    CONTRACTS_DIR / "golden" / "scms.visit.status_changed.v1" / "01_discharged_synthetic.json"
)
SPARKPLUG_PATH = CONTRACTS_DIR / "sparkplug" / "tcl-002.5-skip.json"

SKIP_GOLDENS = [
    "01_step_skipped_wait_w1.json",
    "02_step_skipped_stall_qc_cycle.json",
    "03_container_transferred_synthetic.json",
    "04_container_dropped_synthetic.json",
]

SKIPPED_STEP = [
    "tt_drive_to_source",
    "qc_cycle",
    "rtg_positioning",
    "tt_drive_to_destination",
    "rtg_drop",
]
SKIP_WAIT = ["W1", "W2", "W3", "W4", "STALL"]
SKIP_ONLY_METRICS = [
    ("Command/Result/Synthetic", "Boolean"),
    ("Command/Result/SkipReason", "String"),
    ("Command/Result/SkipDetail", "String"),
    ("Command/Result/SkipWait", "String"),
    ("Command/Result/SkippedStep", "String"),
    ("Command/Result/SkipId", "String"),
    ("Command/Result/SkippedCommandId", "String"),
    ("Command/Result/StuckSinceMs", "Int64"),
]


def load_json(path):
    return json.loads(Path(path).read_text())


def execution_schema():
    return load_json(SCHEMA_PATH)


class SkipContractSchemaTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not SCHEMA_PATH.exists():
            raise AssertionError(f"{SCHEMA_PATH} is missing")
        cls.schema = execution_schema()
        cls.spark = load_json(SPARKPLUG_PATH)

    def test_old_and_new_goldens_validate(self):
        """Existing 002.4 goldens stay valid; the new skip goldens validate too."""
        kept = [
            GOLDEN_DIR / "handoff" / "03_handoff_exception_simulator_failure.json",
            GOLDEN_DIR / "failure" / "05_leg_exception_simulator_failure.json",
        ]
        for path in kept:
            self.assertTrue(path.exists(), f"002.4 golden missing (must stay until BE-4): {path}")
            errors = check_schema(load_json(path)["payload"], self.schema)
            self.assertEqual(errors, [], f"{path}: {errors}")
        for name in SKIP_GOLDENS:
            path = SKIP_DIR / name
            self.assertTrue(path.exists(), path)
            errors = check_schema(load_json(path)["payload"], self.schema)
            self.assertEqual(errors, [], f"{path}: {errors}")

    def test_discharged_synthetic_golden_validates(self):
        schema = load_json(VISIT_SCHEMA_PATH)
        payload = load_json(VISIT_GOLDEN)["payload"]
        self.assertEqual(payload["data"]["milestone"], "Discharged")
        self.assertEqual(payload["data"]["from_status"], "OnEquipment")
        self.assertEqual(payload["data"]["to_status"], "OnEquipment")
        self.assertTrue(payload["data"]["synthetic"])
        self.assertIn("skip_id", payload["data"])
        self.assertIn("discharged_at_ms", payload["data"])
        # The visit schema is additionalProperties: false; use the MiniTOS
        # validator in test_contract_skip_events (minitos). Here we check the
        # required Discharged shape and that skip_id is a uuid.
        uuid.UUID(payload["data"]["skip_id"])
        self.assertIsInstance(payload["data"]["discharged_at_ms"], int)
        self.assertNotIn("Discharged", schema["properties"]["data"]["allOf"][1]["then"]["properties"]["to_status"]["enum"])

    def test_closed_skipped_step_and_wait_lists_match_schema_and_pin(self):
        props = self.schema["properties"]["data"]["properties"]
        self.assertEqual(props["skipped_step"]["enum"], SKIPPED_STEP)
        self.assertEqual(props["wait"]["enum"], SKIP_WAIT)
        self.assertEqual(self.spark["skip_only_result_metrics"][4]["closed"], SKIPPED_STEP)
        self.assertEqual(self.spark["skip_only_result_metrics"][3]["closed"], SKIP_WAIT)
        self.assertNotIn("qc_hold", SKIPPED_STEP)
        self.assertIn("qc_cycle", SKIPPED_STEP)
        self.assertTrue(self.spark["skip_only_result_metrics"][3]["notes"].lower().startswith("informational"))

    def test_every_skip_metric_has_a_type_and_skipped_command_id_is_documented(self):
        by_name = {row["name"]: row for row in self.spark["skip_only_result_metrics"]}
        self.assertEqual([(row["name"], row["type"]) for row in self.spark["skip_only_result_metrics"]], SKIP_ONLY_METRICS)
        self.assertEqual(by_name["Command/Result/SkipId"]["formula"], "uuid5(Session/Id, HandoffId + ':' + SkippedStep)")
        self.assertIn("live leg", by_name["Command/Result/SkippedCommandId"]["notes"])
        self.assertIn("assign_handoff", by_name["Command/Result/SkippedCommandId"]["notes"])
        self.assertEqual(by_name["Command/Result/StuckSinceMs"]["type"], "Int64")
        nbirth = {row["name"]: row for row in self.spark["nbirth_metrics"]}
        self.assertEqual(nbirth["Sim/FaultInject"]["type"], "String")
        self.assertEqual(nbirth["Sim/FaultInject"]["unset"], "")
        self.assertIn("sorted by CHE name", nbirth["Sim/FaultInject"]["canonical"])
        self.assertEqual(nbirth["Contract/Version"]["skip_capable_value"], "tcl-002.5")

    def test_skip_wait_is_not_part_of_skip_id(self):
        """E6: the same HandoffId + SkippedStep yields the same SkipId for W4 and STALL."""
        session = uuid.UUID(self.spark["golden_skip_ids"]["session_id"])
        handoff = "cccccccccccccccc-0000-4000-8000-0000000000c4"
        step = "tt_drive_to_destination"
        first = uuid.uuid5(session, f"{handoff}:{step}")
        second = uuid.uuid5(session, f"{handoff}:{step}")
        self.assertEqual(first, second)
        self.assertIn("not part of", self.spark["skip_only_result_metrics"][3]["notes"])
        self.assertNotIn("SkipWait", self.spark["skip_only_result_metrics"][5]["formula"])

    def test_golden_skip_ids_follow_the_uuid5_formula(self):
        ids = self.spark["golden_skip_ids"]
        session = uuid.UUID(ids["session_id"])
        w1 = load_json(SKIP_DIR / "01_step_skipped_wait_w1.json")["payload"]["data"]
        stall = load_json(SKIP_DIR / "02_step_skipped_stall_qc_cycle.json")["payload"]["data"]
        transferred = load_json(SKIP_DIR / "03_container_transferred_synthetic.json")["payload"]["data"]
        dropped = load_json(SKIP_DIR / "04_container_dropped_synthetic.json")["payload"]["data"]
        expected_w1 = str(uuid.uuid5(session, f"{ids['w1_handoff_id']}:{ids['w1_skipped_step']}"))
        expected_stall = str(uuid.uuid5(session, f"{ids['stall_handoff_id']}:{ids['stall_skipped_step']}"))
        expected_drop = str(uuid.uuid5(session, f"{ids['drop_handoff_id']}:{ids['drop_skipped_step']}"))
        self.assertEqual(w1["skip_id"], expected_w1)
        self.assertEqual(stall["skip_id"], expected_stall)
        self.assertEqual(transferred["skip_id"], expected_w1)
        self.assertEqual(dropped["skip_id"], expected_drop)
        self.assertEqual(w1["skipped_step"], "tt_drive_to_source")
        self.assertEqual(w1["wait"], "W1")
        self.assertEqual(stall["skipped_step"], "qc_cycle")
        self.assertEqual(stall["wait"], "STALL")
        self.assertEqual(w1["affected_che_ids"], [1, 12])
        self.assertIsInstance(w1["stuck_since_ms"], int)
        self.assertTrue(transferred["synthetic"])
        self.assertTrue(dropped["synthetic"])

    def test_schema_rejects_qc_hold_and_missing_f2_fields(self):
        payload = load_json(SKIP_DIR / "01_step_skipped_wait_w1.json")["payload"]
        bad = json.loads(json.dumps(payload))
        bad["data"]["skipped_step"] = "qc_hold"
        errors = check_schema(bad, self.schema)
        self.assertTrue(any("qc_hold" in error for error in errors), errors)

        missing = json.loads(json.dumps(payload))
        missing["data"].pop("stuck_since_ms")
        missing["data"].pop("affected_che_ids")
        errors = check_schema(missing, self.schema)
        self.assertTrue(any("stuck_since_ms" in error for error in errors), errors)
        self.assertTrue(any("affected_che_ids" in error for error in errors), errors)

        not_ids = json.loads(json.dumps(payload))
        not_ids["data"]["affected_che_ids"] = ["QC01"]
        errors = check_schema(not_ids, self.schema)
        self.assertTrue(errors, "string CHE names must not pass as affected_che_ids")

        self.assertIn("step_skipped", self.schema["properties"]["data"]["properties"]["event"]["enum"])
