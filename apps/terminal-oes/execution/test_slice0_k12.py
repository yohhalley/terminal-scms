"""Slice 0 (K12): sim time on execution events and per-CHE equipment-state events.

Contract (confirmed by TL, Godot and QA, 18 Dec 2026):

* ``scms.execution.event.v1`` carries an optional top-level plain integer
  ``source_sim_time_ms``: the ``Sim/TimeMs`` of the Godot result that caused the
  event (``CommandResultReceipt.sim_time_ms``). The key is omitted when unknown,
  so ``leg_dispatched`` (OES wall clock, no result) stays without it.
* ``scms.equipment.state_changed.v1`` on
  ``scms/v2/{enterprise}/{site}/oes/equipment/{che_id}/state-changed`` is queued
  in the same transaction as an accepted ``CommandResultReceipt`` whose
  ``Work/State`` is present, non-empty and different from the CHE's tracked
  state. ``Work/State`` is passed through unchanged. A missing or empty
  ``Work/State`` is no state change. Duplicate and rejected receipts never emit.
  NBIRTH resets every CHE of the site to ``idle``.
"""

import json
import uuid
from unittest import mock

from django.db import transaction

from .models import (
    CommandResultReceipt,
    EquipmentState,
    OutboxEvent,
    ScenarioResetEpoch,
)
from .services.dispatch import apply_command_event, dispatch_next_operation
from .services.sparkplug_runtime import _apply_command_result, process_sparkplug_message
from .sparkplug import encode_payload
from .test_contract_execution_events import CONTRACTS_DIR, check_schema
from .test_handoffs import START_EPOCH_MS, HandoffTestBase

EXECUTION_SCHEMA = "scms.execution.event.v1"
STATE_SCHEMA = "scms.equipment.state_changed.v1"
STATE_SCHEMA_PATH = CONTRACTS_DIR / "schemas" / "scms.equipment.state_changed.v1.schema.json"
EXECUTION_SCHEMA_PATH = CONTRACTS_DIR / "schemas" / "scms.execution.event.v1.schema.json"


class Slice0Base(HandoffTestBase):
    topic = "spBv1.0/ENTERPRISE_A/{}/SCMS_ENTERPRISE_A_SITE_A{}"

    def nbirth(self):
        process_sparkplug_message(self.topic.format("NBIRTH", ""), encode_payload([
            {"name": "bdSeq", "type": "Int64", "value": 1},
            {"name": "Session/Id", "type": "String", "value": str(self.session.pk)},
            {"name": "Site/Id", "type": "String", "value": str(self.site.source_id)},
            {"name": "Configuration/Revision", "type": "Int64", "value": 1},
            {"name": "Configuration/Checksum", "type": "String", "value": "a" * 64},
        ], sequence=0))
        self.session.refresh_from_db()
        EquipmentState.objects.filter(site=self.site).update(
            device_connected=True, data_valid=True,
        )

    def state_events(self):
        return list(OutboxEvent.objects.filter(schema=STATE_SCHEMA).order_by("created_at", "event_id"))

    def execution_events(self):
        return list(OutboxEvent.objects.filter(schema=EXECUTION_SCHEMA).order_by("created_at", "event_id"))

    def execution_payloads(self, name):
        return [e.payload for e in self.execution_events() if e.payload["data"]["event"] == name]


class SourceSimTimeTests(Slice0Base):
    def test_leg_dispatched_has_no_source_sim_time(self):
        dispatch_next_operation(self.order.pk)
        [payload] = self.execution_payloads("leg_dispatched")[:1]
        self.assertNotIn("source_sim_time_ms", payload)

    def test_result_driven_events_carry_receipt_sim_time_as_plain_int(self):
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        self.result(qc_cmd, "started", 1_500)
        self.result(qc_cmd, "container_picked_up", 2_250, **{"Command/Result/Source": "VESSEL"})
        for name, expected in (("leg_started", 1_500), ("container_picked_up", 2_250)):
            with self.subTest(event=name):
                [payload] = self.execution_payloads(name)
                value = payload.get("source_sim_time_ms")
                self.assertEqual(value, expected)
                self.assertIs(type(value), int)
                receipt = CommandResultReceipt.objects.get(command=qc_cmd, sim_time_ms=expected)
                self.assertEqual(value, receipt.sim_time_ms)

    def test_result_without_sim_time_omits_key_not_null(self):
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        _apply_command_result({
            "Command/Result/Id": str(uuid.uuid4()),
            "Command/Result/CommandId": str(qc_cmd.command_id),
            "Command/Result/Event": "started",
            "Session/Id": str(self.session.pk),
        }, self.session)
        [payload] = self.execution_payloads("leg_started")
        self.assertNotIn("source_sim_time_ms", payload)

    def test_operator_api_event_without_result_omits_key(self):
        dispatch_next_operation(self.order.pk)
        qc_cmd = self.command_for(self.qc)
        apply_command_event(qc_cmd.command_id, "started")
        [payload] = self.execution_payloads("leg_started")
        self.assertNotIn("source_sim_time_ms", payload)

    def test_handoff_transfer_carries_receipt_sim_time(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd, at_ms=20_000)
        transfers = self.execution_payloads("container_transferred")
        self.assertTrue(transfers)
        for payload in transfers:
            self.assertEqual(payload.get("source_sim_time_ms"), 20_000)
        for payload in self.execution_payloads("leg_dispatched"):
            self.assertNotIn("source_sim_time_ms", payload)

    def test_schema_declares_optional_integer_source_sim_time(self):
        if not EXECUTION_SCHEMA_PATH.exists():
            self.skipTest("contracts/ not available")
        schema = json.loads(EXECUTION_SCHEMA_PATH.read_text())
        prop = schema["properties"].get("source_sim_time_ms")
        self.assertIsNotNone(prop, "source_sim_time_ms is not declared in the schema")
        self.assertEqual(prop.get("type"), "integer")
        self.assertNotIn("source_sim_time_ms", schema.get("required", []))
        base = json.loads(
            (CONTRACTS_DIR / "golden" / EXECUTION_SCHEMA / "01_leg_dispatched.json").read_text()
        )["payload"]
        self.assertEqual(check_schema(dict(base, source_sim_time_ms=1_500), schema), [])
        for bad in (1.5, True, "1500", None):
            with self.subTest(bad=bad):
                self.assertNotEqual(check_schema(dict(base, source_sim_time_ms=bad), schema), [])

    def test_produced_events_validate_against_schema(self):
        if not EXECUTION_SCHEMA_PATH.exists():
            self.skipTest("contracts/ not available")
        schema = json.loads(EXECUTION_SCHEMA_PATH.read_text())
        dispatch_next_operation(self.order.pk)
        self.result(self.command_for(self.qc), "started", 1_500)
        for event in self.execution_events():
            self.assertEqual(check_schema(event.payload, schema), [])


class EquipmentStateChangedTests(Slice0Base):
    def setUp(self):
        super().setUp()
        self.nbirth()

    def started_qc(self):
        dispatch_next_operation(self.order.pk)
        return self.command_for(self.qc)

    def states(self):
        return [(e.payload["data"]["previous_state"], e.payload["data"]["state"])
                for e in self.state_events()]

    def test_transition_emits_event_with_contract_fields(self):
        qc_cmd = self.started_qc()
        receipt = self.result(qc_cmd, "started", 1_000, **{"Work/State": "commanded"})
        [event] = self.state_events()
        self.assertEqual(event.topic, "scms/v2/enterprise-a/site-a/oes/equipment/1/state-changed")
        self.assertEqual(event.qos, 1)
        self.assertFalse(event.retain)
        payload = event.payload
        self.assertEqual(payload["schema"], STATE_SCHEMA)
        self.assertEqual(payload["event_id"], str(event.event_id))
        self.assertEqual(payload["enterprise"]["code"], "enterprise-a")
        self.assertEqual(payload["site"]["code"], "site-a")
        self.assertEqual(payload["terminal"], {"id": 1, "code": "site-a"})
        self.assertNotIn("reset_epoch", payload)
        data = payload["data"]
        self.assertEqual(data["che_id"], 1)
        self.assertEqual(data["che_name"], "QC01")
        self.assertEqual(data["previous_state"], "idle")
        self.assertEqual(data["state"], "commanded")
        self.assertEqual(data["sim_time_ms"], 1_000)
        self.assertIs(type(data["sim_time_ms"]), int)
        self.assertEqual(data["event_seq"], receipt.event_seq)
        self.assertEqual(data["result_id"], str(receipt.result_id))
        self.assertEqual(data["command_id"], str(qc_cmd.command_id))
        self.assertEqual(data["order_id"], 41)
        self.assertEqual(data["leg_id"], qc_cmd.assignment.operation.tos_leg_id)
        self.assertEqual(data["session_id"], str(self.session.pk))
        self.assertIn("occurred_at", data)

    def test_full_godot_vocabulary_passes_through_unchanged(self):
        qc_cmd = self.started_qc()
        sequence = ["commanded", "holding", "waiting_for_tt", "done", "idle",
                    "gantry_to_bay", "picking_from_tt", "depositing_to_stack",
                    "driving_to_source", "at_source_waiting", "driving_to_destination",
                    "at_destination_waiting"]
        for index, state in enumerate(sequence):
            self.result(qc_cmd, "started" if index == 0 else "waiting_for_handoff",
                        1_000 * (index + 1), **{"Work/State": state})
        self.assertEqual([s for _, s in self.states()], sequence)
        self.assertEqual([p for p, _ in self.states()], ["idle"] + sequence[:-1])

    def test_waiting_for_tt_on_informational_result_is_published(self):
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "holding"})
        receipt = self.result(qc_cmd, "waiting_for_handoff", 20_000,
                              **{"Work/State": "waiting_for_tt"})
        self.assertEqual(receipt.status, CommandResultReceipt.INFORMATIONAL)
        last = self.state_events()[-1].payload["data"]
        self.assertEqual((last["previous_state"], last["state"]), ("holding", "waiting_for_tt"))
        self.assertEqual(last["sim_time_ms"], 20_000)

    def test_same_state_is_noop(self):
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "holding"})
        before = len(self.state_events())
        self.result(qc_cmd, "waiting_for_handoff", 5_000, **{"Work/State": "holding"})
        self.assertEqual(len(self.state_events()), before)

    def test_missing_work_state_is_no_state_change(self):
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "holding"})
        before = len(self.state_events())
        self.result(qc_cmd, "waiting_for_handoff", 5_000)
        self.assertEqual(len(self.state_events()), before)
        self.result(qc_cmd, "waiting_for_handoff", 6_000, **{"Work/State": "holding"})
        self.assertEqual(len(self.state_events()), before)
        self.result(qc_cmd, "waiting_for_handoff", 7_000, **{"Work/State": "waiting_for_tt"})
        self.assertEqual(self.states()[-1], ("holding", "waiting_for_tt"))

    def test_empty_work_state_is_no_state_change(self):
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "holding"})
        before = len(self.state_events())
        for empty in ("", "   "):
            self.result(qc_cmd, "waiting_for_handoff", 5_000, **{"Work/State": empty})
        self.assertEqual(len(self.state_events()), before)
        self.result(qc_cmd, "waiting_for_handoff", 6_000, **{"Work/State": "holding"})
        self.assertEqual(len(self.state_events()), before)

    def test_rejected_receipt_never_emits(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "waiting_for_handoff", 19_000, **{"Work/State": "holding"})
        before = len(self.state_events())
        receipt = self.result(
            qc_cmd, "handoff_completed", 20_000,
            **{"Command/Result/ContainerNumber": "TGHU0000000", "Work/State": "idle"},
        )
        self.assertEqual(receipt.status, CommandResultReceipt.REJECTED)
        self.assertEqual(len(self.state_events()), before)
        self.result(qc_cmd, "waiting_for_handoff", 21_000, **{"Work/State": "waiting_for_tt"})
        self.assertEqual(self.states()[-1], ("holding", "waiting_for_tt"))

    def test_duplicate_receipt_never_emits(self):
        qc_cmd = self.started_qc()
        receipt = self.result(qc_cmd, "started", 0, **{"Work/State": "commanded"})
        before = len(self.state_events())
        _apply_command_result(receipt.raw_metrics, self.session)
        self.assertEqual(len(self.state_events()), before)

    def test_nbirth_resets_tracked_state_to_idle(self):
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "holding"})
        before = len(self.state_events())
        self.nbirth()
        self.assertEqual(len(self.state_events()), before, "NBIRTH itself publishes nothing")
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "idle")
        self.result(qc_cmd, "waiting_for_handoff", 1_000, **{"Work/State": "idle"})
        self.assertEqual(len(self.state_events()), before)
        self.result(qc_cmd, "waiting_for_handoff", 2_000, **{"Work/State": "holding"})
        self.assertEqual(self.states()[-1], ("idle", "holding"))

    def test_state_is_tracked_per_che(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "waiting_for_handoff", 19_000, **{"Work/State": "holding"})
        self.result(tt_cmd, "arrived_at_destination", 30_000,
                    **{"Work/State": "at_destination_waiting"})
        by_che = {}
        for previous, state, name in [
            (e.payload["data"]["previous_state"], e.payload["data"]["state"],
             e.payload["data"]["che_name"]) for e in self.state_events()
        ]:
            by_che.setdefault(name, []).append((previous, state))
        self.assertIn(("idle", "holding"), by_che.get("QC01", []))
        self.assertEqual(by_che.get(tt.name), [("idle", "at_destination_waiting")])

    def test_reset_epoch_is_stamped_when_stored(self):
        ScenarioResetEpoch.objects.create(epoch="run-42")
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "commanded"})
        [event] = self.state_events()
        self.assertEqual(event.payload.get("reset_epoch"), "run-42")

    def test_outbox_row_is_in_the_receipt_transaction(self):
        qc_cmd = self.started_qc()
        receipt_id = uuid.uuid4()
        metrics = {
            "Command/Result/Id": str(receipt_id),
            "Command/Result/CommandId": str(qc_cmd.command_id),
            "Command/Result/Event": "started",
            "Session/Id": str(self.session.pk),
            "Sim/TimeMs": 100,
            "Event/TimeMs": START_EPOCH_MS + 100,
            "Sim/EventSeq": 99,
            "Work/State": "commanded",
        }
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                _apply_command_result(metrics, self.session)
                self.assertEqual(len(self.state_events()), 1)
                raise RuntimeError("rollback")
        self.assertEqual(len(self.state_events()), 0)
        self.assertFalse(CommandResultReceipt.objects.filter(pk=receipt_id).exists())

    def test_state_event_failure_rolls_back_receipt(self):
        qc_cmd = self.started_qc()
        before = CommandResultReceipt.objects.count()
        with mock.patch(
            "execution.services.equipment_state.OutboxEvent.objects.create",
            side_effect=RuntimeError("outbox down"),
        ):
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    self.result(qc_cmd, "started", 0, **{"Work/State": "commanded"})
        self.assertEqual(CommandResultReceipt.objects.count(), before)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "idle")

    def test_events_validate_against_new_schema(self):
        self.assertTrue(STATE_SCHEMA_PATH.exists(), f"missing {STATE_SCHEMA_PATH.name}")
        schema = json.loads(STATE_SCHEMA_PATH.read_text())
        qc_cmd = self.started_qc()
        self.result(qc_cmd, "started", 0, **{"Work/State": "commanded"})
        self.result(qc_cmd, "waiting_for_handoff", 5_000, **{"Work/State": "waiting_for_tt"})
        events = self.state_events()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(check_schema(event.payload, schema), [])
        bad = json.loads(json.dumps(events[0].payload))
        bad["data"]["state"] = ""
        self.assertNotEqual(check_schema(bad, schema), [])
        bad = json.loads(json.dumps(events[0].payload))
        bad["data"]["sim_time_ms"] = True
        self.assertNotEqual(check_schema(bad, schema), [])
