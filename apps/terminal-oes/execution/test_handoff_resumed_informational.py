"""OES accepts `handoff_resumed` as an informational result (D-152 T-QC).

Godot's T-QC change (#229) emits `Command/Result/Event = handoff_resumed` with
`Work/State = holding` when the QC leaves `waiting_for_tt` because a late
truck arrived, on legacy and new `qc_discharge` commands alike. Before this
change OES did not list the event in `INFORMATIONAL_EVENTS`, so it reached
`apply_command_event`, was stored as a rejected receipt, and its
`Work/State` was not recorded: the QC stayed `waiting_for_tt` and the
lowering and unlocking time counted as wait.
"""
from .models import (
    CommandResultReceipt,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    OutboxEvent,
)
from .services.sparkplug_runtime import _apply_command_result
from .sparkplug import decode_payload, encode_payload, metrics_by_name
from .test_handoffs import HandoffTestBase

STATE_CHANGED_SCHEMA = "scms.equipment.state_changed.v1"
NEW_GEOMETRY_METRICS = {
    "Command/PickHeightM": 16.59,
    "Command/TrolleyOffsetM": 40.85,
    "Command/BelowDeck": False,
    "Command/CoamingTopM": 14.0,
    "Command/NeighbourTopM": 32.13,
}


class HandoffResumedInformationalTests(HandoffTestBase):
    def leg_state(self):
        """Leg, order, hand-off and equipment flags; work_state is checked apart."""
        def rows(model, fields):
            return list(model.objects.order_by("pk").values_list(*fields))

        return {
            "commands": rows(EquipmentCommand, ["pk", "status", "acknowledged_at", "completed_at"]),
            "operations": rows(ExecutionOperation, ["pk", "status", "actual_start", "actual_end"]),
            "orders": rows(ExecutionOrder, ["pk", "status"]),
            "equipment": rows(EquipmentState, ["pk", "working", "is_dispatched", "is_available"]),
            "handoffs": rows(Handoff, ["pk", "status"]),
            "execution_events": list(
                OutboxEvent.objects.filter(schema="scms.execution.event.v1")
                .order_by("created_at", "event_id")
                .values_list("event_id", flat=True)
            ),
        }

    def state_events(self):
        return [
            e.payload["data"]
            for e in OutboxEvent.objects.filter(schema=STATE_CHANGED_SCHEMA).order_by("created_at", "event_id")
        ]

    def rewrite_geometry(self, qc_cmd, values):
        """Rewrite the stored DCMD without the geometry that S6 dispatch sent."""
        outbox = OutboxEvent.objects.get(event_id=qc_cmd.command_id)
        geometry = set(NEW_GEOMETRY_METRICS) | {"Command/QcGeometryFallback"}
        metrics = [
            m for m in decode_payload(bytes(outbox.payload_bytes))["metrics"]
            if m["name"] not in geometry
        ]
        for name, value in values.items():
            kind = "Boolean" if isinstance(value, bool) else "Double"
            metrics.append({"name": name, "type": kind, "value": value})
        outbox.payload_bytes = encode_payload(metrics, sequence=0)
        outbox.save(update_fields=["payload_bytes"])

    def make_new_style(self, qc_cmd):
        """Give the stored DCMD the S6 real-geometry metrics."""
        self.rewrite_geometry(qc_cmd, NEW_GEOMETRY_METRICS)
        stored = metrics_by_name(decode_payload(bytes(
            OutboxEvent.objects.get(event_id=qc_cmd.command_id).payload_bytes
        )))
        self.assertIs(stored["Command/BelowDeck"], False)
        self.assertNotIn("Command/QcGeometryFallback", stored)
        for name, value in NEW_GEOMETRY_METRICS.items():
            self.assertEqual(stored[name], value)

    def make_legacy(self, qc_cmd):
        """Turn the command into one issued by an OES before S6."""
        stored = metrics_by_name(decode_payload(bytes(
            OutboxEvent.objects.get(event_id=qc_cmd.command_id).payload_bytes
        )))
        # S6: every newly dispatched qc_discharge carries geometry.
        self.assertIn("Command/PickHeightM", stored)
        self.assertIn("Command/TrolleyOffsetM", stored)
        self.rewrite_geometry(qc_cmd, {})
        qc_cmd.refresh_from_db()
        qc_cmd.payload["data"].pop("qc_geometry", None)
        qc_cmd.save(update_fields=["payload"])
        self.assert_legacy(qc_cmd)

    def assert_legacy(self, qc_cmd):
        stored = metrics_by_name(decode_payload(bytes(
            OutboxEvent.objects.get(event_id=qc_cmd.command_id).payload_bytes
        )))
        for name in set(NEW_GEOMETRY_METRICS) | {"Command/QcGeometryFallback"}:
            self.assertNotIn(name, stored)
        self.assertNotIn("qc_geometry", qc_cmd.payload["data"])

    def run_case(self, *, new_style):
        qc_cmd, tt, tt_cmd = self.run_h1()
        if new_style:
            self.make_new_style(qc_cmd)
        else:
            self.make_legacy(qc_cmd)

        # The QC picked the box and waits over the lane for a late truck.
        waiting = self.result(qc_cmd, "waiting_for_handoff", 15_000, **{"Work/State": "waiting_for_tt"})
        self.assertEqual(waiting.status, CommandResultReceipt.INFORMATIONAL)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "waiting_for_tt")
        before = self.leg_state()
        state_events_before = len(self.state_events())

        # The truck arrives late: Godot reports handoff_resumed, holding.
        receipt = self.result(qc_cmd, "handoff_resumed", 18_000, **{"Work/State": "holding"})

        self.assertIsNotNone(receipt)
        self.assertEqual(receipt.event, "handoff_resumed")
        self.assertEqual(receipt.status, CommandResultReceipt.INFORMATIONAL, receipt.reason)
        self.assertFalse(
            CommandResultReceipt.objects.filter(status=CommandResultReceipt.REJECTED).exists(),
            "handoff_resumed must not leave a rejected receipt (AC3.7)",
        )
        # Its Work/State is recorded and ends the waiting_for_tt span.
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "holding")
        events = self.state_events()
        self.assertEqual(len(events), state_events_before + 1)
        self.assertEqual(events[-1]["previous_state"], "waiting_for_tt")
        self.assertEqual(events[-1]["state"], "holding")
        self.assertEqual(events[-1]["sim_time_ms"], 18_000)
        # Nothing else about the leg changes.
        self.assertEqual(self.leg_state(), before)
        self.assertEqual(Handoff.objects.get().status, Handoff.PENDING)

        # A QoS 1 redelivery is a no-op.
        count = CommandResultReceipt.objects.count()
        again = _apply_command_result(receipt.raw_metrics, self.session)
        self.assertEqual(again.pk, receipt.pk)
        self.assertEqual(CommandResultReceipt.objects.count(), count)
        self.assertEqual(len(self.state_events()), state_events_before + 1)

        # The leg finishes normally: transfer, completion, no lost leg.
        self.assertEqual(
            self.result(qc_cmd, "handoff_completed", 40_000, **{"Work/State": "holding"}).status,
            CommandResultReceipt.APPLIED,
        )
        self.assertEqual(self.result(qc_cmd, "completed", 46_000).status, CommandResultReceipt.APPLIED)
        self.result(tt_cmd, "container_picked_up", 40_000)
        self.result(tt_cmd, "handoff_completed", 40_000)

        qc_cmd.refresh_from_db()
        self.assertEqual(qc_cmd.status, EquipmentCommand.COMPLETE)
        operation = qc_cmd.assignment.operation
        operation.refresh_from_db()
        self.assertEqual(operation.status, ExecutionOperation.COMPLETE)
        self.assertEqual(Handoff.objects.get().status, Handoff.TRANSFERRED)
        self.assertEqual(self.business_events().count("leg_completed"), 1)
        self.assertFalse(
            CommandResultReceipt.objects.filter(status=CommandResultReceipt.REJECTED).exists()
        )

    def test_handoff_resumed_on_a_legacy_qc_command(self):
        self.run_case(new_style=False)

    def test_handoff_resumed_on_a_new_qc_command_with_geometry_metrics(self):
        self.run_case(new_style=True)

    def test_unknown_event_is_still_rejected(self):
        """QA #230 m-1: kill H07 (events starting with ``unknown`` made informational).

        Only the listed informational events are informational; an unknown
        event is still stored as a rejected receipt and changes nothing.
        """
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.result(qc_cmd, "waiting_for_handoff", 15_000, **{"Work/State": "waiting_for_tt"})
        before = self.leg_state()
        state_events_before = len(self.state_events())
        for event in ("unknown_event", "unknown", "handoff_resumed_later"):
            with self.subTest(event=event):
                receipt = self.result(qc_cmd, event, 18_000, **{"Work/State": "holding"})
                self.assertIsNotNone(receipt)
                self.assertEqual(receipt.status, CommandResultReceipt.REJECTED)
                self.assertIn("Unsupported command event", receipt.reason)
        self.qc.refresh_from_db()
        self.assertEqual(self.qc.work_state, "waiting_for_tt")
        self.assertEqual(len(self.state_events()), state_events_before)
        self.assertEqual(self.leg_state(), before)
        # The later handoff_resumed and completion are still processed normally.
        self.assertEqual(
            self.result(qc_cmd, "handoff_resumed", 19_000, **{"Work/State": "holding"}).status,
            CommandResultReceipt.INFORMATIONAL,
        )
        self.assertEqual(self.result(qc_cmd, "handoff_completed", 40_000).status, CommandResultReceipt.APPLIED)
        self.assertEqual(self.result(qc_cmd, "completed", 46_000).status, CommandResultReceipt.APPLIED)
