"""D-128 B (Yael, 14 Dec 2026): the RTG block-check pass metric, tcl-002.6.

Godot publishes ``Command/Result/BlockCheck`` (String, ``<RTG block>=<move
block>``, e.g. ``BLOCK01=BLOCK01``) on the RTG receiver leg's ``started`` result
when the D-011 block check passed. It is optional and informational: OES
applies the result as before, keeps the value on the receipt
(``CommandResultReceipt.raw_metrics``) and reads it with ``block_check_of`` so
QA and e2e can tell "check passed" from "check never ran". A refusal stays the
existing ``failed`` / ``rtg_block_mismatch`` result.
Pin: ``contracts/sparkplug/tcl-002.6-block-check.json``.
"""

import json

from django.test import SimpleTestCase

from .models import CommandResultReceipt, ExecutionOrder, Handoff, OutboxEvent, SimulationSession
from .services import contract_version
from .services.dispatch import dispatch_next_operation
from .test_contract_execution_events import CONTRACTS_DIR
from .test_contract_version import VersionGateTestBase
from .test_handoffs import HandoffTestBase

PIN_PATH = CONTRACTS_DIR / "sparkplug" / "tcl-002.6-block-check.json"
METRIC = "Command/Result/BlockCheck"


class BlockCheckContractPinTests(SimpleTestCase):
    def setUp(self):
        if not CONTRACTS_DIR.exists():
            self.skipTest("contracts/ is not in this image (run from a full checkout)")
        self.assertTrue(PIN_PATH.exists(), f"{PIN_PATH} is missing")
        self.pin = json.loads(PIN_PATH.read_text())

    def test_pin_is_tcl_002_6_after_002_5(self):
        self.assertEqual(self.pin["contract_version"], "tcl-002.6")
        self.assertEqual(self.pin["previous_version"], "tcl-002.5")
        self.assertEqual(self.pin["decision"], "D-128")

    def test_pin_names_the_metric_type_event_and_format(self):
        rows = {row["name"]: row for row in self.pin["result_metrics"]}
        self.assertEqual(set(rows), {METRIC})
        row = rows[METRIC]
        self.assertEqual(row["type"], "String")
        self.assertEqual(row["event"], "started")
        self.assertEqual(row["format"], "<RTG block>=<move block>")
        self.assertEqual(row["example"], "BLOCK01=BLOCK01")
        self.assertFalse(row["required"])

    def test_pin_separates_mismatch_from_unknown(self):
        refusals = self.pin["refusals"]
        self.assertEqual(refusals["event"], "failed")
        self.assertEqual(refusals["mismatch"]["reason"], "rtg_block_mismatch")
        self.assertEqual(refusals["unknown"]["reason"], "rtg_block_unknown")
        self.assertEqual(refusals["unknown"]["details"], ["RTG block is unknown", "Block of the move is unknown", "Lane of the move is unknown"])

    def test_oes_constants_match_the_pin(self):
        self.assertEqual(contract_version.BLOCK_CHECK_METRIC, METRIC)
        self.assertEqual(
            contract_version.BLOCK_CHECK_MIN_VERSION,
            contract_version.parse_contract_version(self.pin["contract_version"]),
        )


class BlockCheckVersionTests(SimpleTestCase):
    def test_002_6_parses_and_still_supports_skips(self):
        self.assertEqual(contract_version.parse_contract_version("tcl-002.6"), (2, 6))
        self.assertTrue(contract_version.supports_skip_results(SimulationSession(contract_version="tcl-002.6")))

    def test_block_check_is_not_a_skip_only_metric(self):
        self.assertNotIn(METRIC, contract_version.SKIP_ONLY_METRICS)


class BlockCheckConsumerTests(VersionGateTestBase):
    def set_version(self, value):
        SimulationSession.objects.filter(pk=self.session.pk).update(contract_version=value)
        self.session.refresh_from_db()

    def test_nbirth_002_6_is_stored(self):
        self.session.node_connected = False
        self.session.save(update_fields=["node_connected"])
        self.assertEqual(self.nbirth("tcl-002.6").contract_version, "tcl-002.6")

    def test_started_with_block_check_applies_and_is_recorded(self):
        self.set_version("tcl-002.6")
        command = self.first_command()
        self.send_result(command, "acknowledged")
        receipt = self.send_result(command, "started", **{METRIC: "BLOCK01=BLOCK01"})
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED, receipt.reason)
        self.assertEqual(receipt.raw_metrics.get(METRIC), "BLOCK01=BLOCK01")
        self.assertEqual(contract_version.block_check_of(receipt), "BLOCK01=BLOCK01")

    def test_a_result_without_the_metric_reads_none(self):
        self.set_version("tcl-002.6")
        receipt = self.send_result(self.first_command(), "acknowledged")
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED, receipt.reason)
        self.assertIsNone(contract_version.block_check_of(receipt))
        self.assertIsNone(contract_version.block_check_of(None))

    def test_older_sessions_are_not_gated_on_the_metric(self):
        """Informational and optional: no version gate (unlike the skip-only metrics)."""
        command = self.first_command()
        for version in ("tcl-002.5", "tcl-002.4", None):
            with self.subTest(version=version):
                self.set_version(version)
                receipt = self.send_result(command, "acknowledged", **{METRIC: "BLOCK01=BLOCK01"})
                self.assertNotEqual(receipt.reason, contract_version.UNSUPPORTED_VERSION_REASON)
                self.assertEqual(receipt.status, CommandResultReceipt.APPLIED, receipt.reason)


class BlockUnknownReasonTests(HandoffTestBase):
    """D-128 C: OES does not map Godot reasons; rtg_block_unknown passes through like rtg_block_mismatch."""

    tt_ids = (11,)

    def test_rtg_block_unknown_fails_the_order_with_its_reason(self):
        for_events = OutboxEvent.objects.filter(schema="scms.execution.event.v1")
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        dispatch_next_operation(self.order.pk)
        rtg_cmd = self.command_for(self.rtg)
        self.assertEqual(Handoff.objects.order_by("created_at").first().status, Handoff.TRANSFERRED)
        mark = for_events.count()
        receipt = self.result(rtg_cmd, "failed", 20_000, **{
            "Command/Result/Reason": "rtg_block_unknown",
            "Command/Result/Detail": "RTG block is unknown",
        })
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED, receipt.reason)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.FAILED)
        self.assertEqual(self.order.failure_reason, "rtg_block_unknown")
        self.assertEqual(self.order.operations.get(sequence=3).failure_detail, "RTG block is unknown")
        events = [
            (e.payload["data"]["event"], e.payload["data"].get("reason"))
            for e in for_events.order_by("created_at", "event_id")[mark:]
        ]
        self.assertEqual(events, [("leg_failed", "rtg_block_unknown")])
