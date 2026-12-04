"""D-056 BE-0: the OES contract version gate (design note §3.1, Archer C6).

``tcl-002.4`` stays supported; ``tcl-002.5`` means "Godot applies D-056 skips".
Below 002.5 a result that carries any skip-only metric is rejected with the
receipt reason ``synthetic_unsupported_version``. The suite has no known-bug
markers, so it passes the same with and without ``SCMS_CONTRACT_STRICT=1``.
"""

import uuid

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from .models import (
    CommandResultReceipt,
    EquipmentState,
    OutboxEvent,
    SimulationSession,
)
from .services.contract_version import (
    LEGACY_VERSION,
    SKIP_ONLY_METRICS,
    SUPPORTED_MAJORS,
    UNSUPPORTED_VERSION_REASON,
    effective_version,
    parse_contract_version,
    skip_only_metrics_in,
    supports_skip_results,
)
from .services.sparkplug_runtime import process_sparkplug_message
from .sparkplug import encode_payload
from .test_handoffs import HandoffTestBase

LOGGER = "execution.services.sparkplug_runtime"

SKIP_METRICS = {
    "Command/Result/Synthetic": True,
    "Command/Result/SkipReason": "SIMULATOR_FAILURE",
    "Command/Result/SkipDetail": "no RTG within 300 s",
    "Command/Result/SkipWait": "W3",
    "Command/Result/SkippedStep": "rtg_positioning",
    "Command/Result/SkipId": "5b0e2a4c-0000-5000-8000-000000000001",
    "Command/Result/SkippedCommandId": "5b0e2a4c-0000-4000-8000-000000000002",
    "Command/Result/StuckSinceMs": 12_000,
}


class ParseContractVersionTests(SimpleTestCase):
    def test_parse_table(self):
        cases = {
            "tcl-002.4": (2, 4),
            "tcl-002.5": (2, 5),
            "tcl-002.10": (2, 10),
            "tcl-002.05": (2, 5),  # integers: the zero padding is not significant
            "tcl-2.5": (2, 5),
            "tcl-3.0": (3, 0),
            " tcl-002.5 ": (2, 5),  # §3.1 parses the stripped value
            "TCL-002.5": None,
            "tcl-002": None,
            "tcl-002.5-rc1": None,
            "tcl-002.5.1": None,
            "tcl-002.5\nx": None,
            "tcl-٠٠٢.٥": None,  # non-ASCII digits
            "": None,
            "   ": None,
            None: None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_contract_version(raw), expected)

    def test_minor_is_compared_as_an_integer(self):
        self.assertGreater(parse_contract_version("tcl-002.10"), parse_contract_version("tcl-002.5"))
        self.assertTrue(supports_skip_results(SimulationSession(contract_version="tcl-002.10")))

    def test_missing_or_unparseable_counts_as_002_4(self):
        for raw in (None, "", "TCL-002.5", "tcl-002.5-rc1", "garbage"):
            with self.subTest(raw=raw):
                self.assertEqual(effective_version(raw), LEGACY_VERSION)
                self.assertFalse(supports_skip_results(SimulationSession(contract_version=raw)))

    def test_no_session_counts_as_002_4(self):
        self.assertFalse(supports_skip_results(None))

    def test_the_skip_only_list_is_complete(self):
        self.assertEqual(set(SKIP_ONLY_METRICS), set(SKIP_METRICS))
        self.assertEqual(SUPPORTED_MAJORS, {2})


class VersionGateTestBase(HandoffTestBase):
    topic = "spBv1.0/ENTERPRISE_A/{}/SCMS_ENTERPRISE_A_SITE_A{}"

    def nbirth(self, version="absent", *, session=None, sequence=0):
        session = session or self.session
        metrics = [
            {"name": "bdSeq", "type": "Int64", "value": 1},
            {"name": "Session/Id", "type": "String", "value": str(session.pk)},
            {"name": "Site/Id", "type": "String", "value": str(self.site.source_id)},
            {"name": "Configuration/Revision", "type": "Int64", "value": 1},
            {"name": "Configuration/Checksum", "type": "String", "value": "a" * 64},
        ]
        if version != "absent":
            metrics.append({"name": "Contract/Version", "type": "String", "value": version})
        process_sparkplug_message(
            self.topic.format("NBIRTH", ""), encode_payload(metrics, sequence=sequence),
        )
        session.refresh_from_db()
        return session

    def first_command(self):
        from .services.dispatch import dispatch_next_operation

        dispatch_next_operation(self.order.pk)
        return self.command_for(self.qc)

    def send_result(self, command, event="acknowledged", **extra):
        """Apply one result through the real ingest path (session locked, NDATA)."""
        self.seq += 1
        result_id = uuid.uuid4()
        metrics = [
            {"name": "Session/Id", "type": "String", "value": str(self.session.pk)},
            {"name": "Sim/TimeMs", "type": "Int64", "value": 1_000},
            {"name": "Command/Result/Id", "type": "String", "value": str(result_id)},
            {"name": "Command/Result/CommandId", "type": "String", "value": str(command.command_id)},
            {"name": "Command/Result/Event", "type": "String", "value": event},
        ]
        for name, value in extra.items():
            kind = "Boolean" if isinstance(value, bool) else "Int64" if isinstance(value, int) else "String"
            metrics.append({"name": name, "type": kind, "value": value})
        process_sparkplug_message(
            self.topic.format("NDATA", ""), encode_payload(metrics, sequence=self.seq),
        )
        return CommandResultReceipt.objects.get(pk=result_id)


class NbirthVersionTests(VersionGateTestBase):
    def setUp(self):
        super().setUp()
        self.session.node_connected = False
        self.session.save(update_fields=["node_connected"])

    def test_nbirth_accepts_002_4_and_002_5_and_stores_the_raw_string(self):
        for version in ("tcl-002.4", "tcl-002.5", "tcl-002.10", "tcl-2.5"):
            with self.subTest(version=version):
                self.assertEqual(self.nbirth(version).contract_version, version)
                self.assertTrue(self.session.node_connected)

    def test_nbirth_without_a_version_is_stored_as_null_and_warns_once(self):
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            session = self.nbirth()
        self.assertIsNone(session.contract_version)
        self.assertTrue(session.node_connected)
        warnings = [r for r in logs.records if "tcl-002.4" in r.getMessage()]
        self.assertEqual(len(warnings), 1)
        # Results after the NBIRTH do not repeat it. (NBIRTH invalidates devices
        # until their DBIRTH; re-bind them for dispatch.)
        EquipmentState.objects.filter(site=self.site).update(
            device_connected=True, data_valid=True,
        )
        command = self.first_command()
        with self.assertNoLogs(LOGGER, level="WARNING"):
            self.send_result(command)

    def test_unparseable_versions_count_as_002_4_with_a_warning(self):
        for version in ("", "TCL-002.5", "tcl-002.5-rc1", "tcl-002", "latest"):
            with self.subTest(version=version):
                with self.assertLogs(LOGGER, level="WARNING") as logs:
                    session = self.nbirth(version)
                self.assertEqual(session.contract_version, version)
                self.assertFalse(supports_skip_results(session))
                self.assertTrue(any("unparseable" in r.getMessage() for r in logs.records))

    def test_unknown_major_is_refused_before_any_session_mutation(self):
        before = SimulationSession.objects.values().get(pk=self.session.pk)
        for version in ("tcl-003.0", "tcl-1.9", "tcl-0.1"):
            with self.subTest(version=version):
                with self.assertLogs(LOGGER, level="ERROR"):
                    with self.assertRaisesMessage(ValidationError, "major version"):
                        self.nbirth(version)
                self.assertEqual(SimulationSession.objects.values().get(pk=self.session.pk), before)
        self.assertFalse(self.session.node_connected)

    def test_unknown_major_on_a_rebirth_keeps_the_stored_version(self):
        self.nbirth("tcl-002.5")
        with self.assertLogs(LOGGER, level="ERROR"):
            with self.assertRaises(ValidationError):
                self.nbirth("tcl-003.0", sequence=0)
        self.session.refresh_from_db()
        self.assertEqual(self.session.contract_version, "tcl-002.5")

    def test_rebirth_overwrites_the_version(self):
        self.nbirth("tcl-002.4")
        self.assertEqual(self.nbirth("tcl-002.5").contract_version, "tcl-002.5")
        self.assertEqual(self.nbirth("tcl-002.10").contract_version, "tcl-002.10")

    def test_rebirth_that_raises_or_keeps_the_version_does_not_log_error(self):
        self.nbirth("tcl-002.4")
        with self.assertNoLogs(LOGGER, level="ERROR"):
            self.nbirth("tcl-002.5")
            self.nbirth("tcl-002.5")
            self.nbirth("tcl-002.10")

    def test_rebirth_that_lowers_the_version_logs_error(self):
        self.nbirth("tcl-002.5")
        with self.assertLogs(LOGGER, level="ERROR") as logs:
            session = self.nbirth("tcl-002.4")
        self.assertEqual(session.contract_version, "tcl-002.4")
        self.assertIn("lowers the contract version", logs.output[0])
        self.assertIn("tcl-002.5", logs.output[0])
        self.assertIn("tcl-002.4", logs.output[0])

    def test_rebirth_that_drops_the_metric_also_logs_error(self):
        self.nbirth("tcl-002.10")
        with self.assertLogs(LOGGER, level="ERROR"):
            session = self.nbirth()
        self.assertIsNone(session.contract_version)
        self.assertFalse(supports_skip_results(session))

    def test_the_stored_version_is_cut_to_the_column_width(self):
        limit = SimulationSession._meta.get_field("contract_version").max_length
        session = self.nbirth("tcl-002.5-" + "x" * 100)
        self.assertEqual(len(session.contract_version), limit)
        self.assertFalse(supports_skip_results(session))


class SkipMetricGateTests(VersionGateTestBase):
    def set_version(self, value):
        SimulationSession.objects.filter(pk=self.session.pk).update(contract_version=value)
        self.session.refresh_from_db()

    def assert_gated(self, receipt):
        self.assertEqual(receipt.status, CommandResultReceipt.REJECTED)
        self.assertEqual(receipt.reason, UNSUPPORTED_VERSION_REASON)

    def assert_not_gated(self, receipt):
        """The version gate let the result through.

        D-056 BE-1: from 002.5 a result with skip metrics goes on to the skip
        validation (``execution.services.skips``), which rejects a partial skip
        result as ``skip_metrics_invalid``; that is not the version gate. A
        result without skip metrics must still apply.
        """
        self.assertNotEqual(receipt.reason, UNSUPPORTED_VERSION_REASON)
        if receipt.status == CommandResultReceipt.REJECTED:
            self.assertEqual(receipt.reason, "skip_metrics_invalid")
            self.assertTrue(skip_only_metrics_in(receipt.raw_metrics))

    def test_every_skip_only_metric_is_gated_below_002_5(self):
        command = self.first_command()
        for version in ("tcl-002.4", None, "", "tcl-002.5-rc1", "TCL-002.5", "tcl-2.4", "tcl-002.0"):
            self.set_version(version)
            for name, value in SKIP_METRICS.items():
                with self.subTest(version=version, metric=name):
                    self.assert_gated(self.send_result(command, **{name: value}))

    def test_synthetic_false_with_a_skip_id_is_gated(self):
        """C6: ``Synthetic=false`` must not let a ``SkipId`` through."""
        self.set_version("tcl-002.4")
        receipt = self.send_result(self.first_command(), **{
            "Command/Result/Synthetic": False,
            "Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"],
        })
        self.assert_gated(receipt)

    def test_a_whole_skip_result_is_gated_and_nothing_is_applied(self):
        self.set_version("tcl-002.4")
        command = self.first_command()
        events_before = OutboxEvent.objects.count()
        receipt = self.send_result(command, "completed", **SKIP_METRICS)
        self.assert_gated(receipt)
        command.refresh_from_db()
        self.assertNotEqual(command.status, "completed")
        self.assertEqual(OutboxEvent.objects.count(), events_before)

    def test_informational_and_cancel_results_are_gated_too(self):
        self.set_version("tcl-002.4")
        command = self.first_command()
        for event in ("arrived_at_source", "waiting_for_handoff", "failed", "handoff_timed_out"):
            with self.subTest(event=event):
                self.assert_gated(self.send_result(command, event, **{
                    "Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"],
                }))

    def test_002_4_results_without_skip_metrics_are_unchanged(self):
        self.set_version("tcl-002.4")
        command = self.first_command()
        self.assert_not_gated(self.send_result(command, "acknowledged"))
        self.assert_not_gated(self.send_result(command, "started"))

    def test_null_session_version_results_without_skip_metrics_are_unchanged(self):
        self.set_version(None)
        self.assert_not_gated(self.send_result(self.first_command(), "acknowledged"))

    def test_the_gate_is_open_from_002_5(self):
        command = self.first_command()
        for version in ("tcl-002.5", "tcl-002.10", "tcl-2.5", " tcl-002.5 "):
            self.set_version(version)
            for name, value in SKIP_METRICS.items():
                with self.subTest(version=version, metric=name):
                    self.assert_not_gated(self.send_result(command, **{name: value}))

    def test_the_gate_reads_the_results_own_session(self):
        """Two sessions of one site with different versions (reset and rerun, D-016)."""
        old = SimulationSession.objects.create(
            site=self.site, configuration_revision=1, configuration_checksum="a" * 64,
            sparkplug_group_id="ENTERPRISE_A", sparkplug_node_id="SCMS_ENTERPRISE_A_SITE_A",
            actual_state=SimulationSession.STOPPED, contract_version="tcl-002.4",
        )
        self.set_version("tcl-002.5")
        command = self.first_command()
        # The latest session (by NBIRTH or created_at) is irrelevant: the lock-holding
        # session of the message decides, so the 002.5 session is not gated by the 002.4 one.
        self.assertGreater(old.created_at, self.session.created_at)
        self.assert_not_gated(self.send_result(
            command, **{"Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"]},
        ))
        # And the other way round: lowering only this session gates only this session.
        old.contract_version = "tcl-002.5"
        old.save(update_fields=["contract_version"])
        self.set_version("tcl-002.4")
        self.assert_gated(self.send_result(
            command, **{"Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"]},
        ))

    def test_a_result_with_no_session_counts_as_002_4(self):
        from .services.sparkplug_runtime import _apply_command_result

        command = self.first_command()
        command.simulation_session = None
        command.save(update_fields=["simulation_session"])
        result_id = uuid.uuid4()
        receipt = _apply_command_result({
            "Command/Result/Id": str(result_id),
            "Command/Result/CommandId": str(command.command_id),
            "Command/Result/Event": "acknowledged",
            "Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"],
        })
        self.assert_gated(receipt)

    def test_a_mid_session_version_drop_rejects_skip_results_after_the_rebirth(self):
        self.set_version("tcl-002.5")
        command = self.first_command()
        skip_id = {"Command/Result/SkipId": SKIP_METRICS["Command/Result/SkipId"]}
        self.assert_not_gated(self.send_result(command, **skip_id))
        with self.assertLogs(LOGGER, level="ERROR") as logs:
            self.nbirth("tcl-002.4")
        self.assertIn("lowers the contract version", logs.output[0])
        # Seq resets on NBIRTH.
        self.seq = 0
        self.assert_gated(self.send_result(command, **skip_id))
