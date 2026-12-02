"""OES operator API: ``apply_command_event`` takes the session lock first.

QA review of #69 (S1) reproduced a second ABBA on the same order. The operator
``POST /api/commands/<id>/event/`` calls ``apply_command_event`` directly, which
took no session lock and locked ``EquipmentCommand`` with ``select_related``
(Postgres ``FOR UPDATE`` also locks the joined assignment, operation, order and
CHE rows, operation before order). ``dispatch_next_operation`` locks the session,
then the order, then the operations. An operator event on a leg of an order that
is being dispatched could therefore deadlock (the operator call would 500).

Lock hierarchy for every OES path that writes order, operation, command or CHE
rows: the ``SimulationSession`` row first, everything below it second. The
session lock serialises the paths, so the order of rows below it cannot cycle.

* ``CommandEventLockOrderTests``: lock-request order on any database.
* ``OperatorEventVersusDispatchRaceTests``: the real operator endpoint against
  the real dispatch on Postgres (skipped elsewhere, like CI's SQLite unit run).
"""

import threading
import time
import uuid
from unittest import mock

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from rest_framework.test import APIClient

from . import test_dispatch_lock_order as dispatch_lock_tests
from .models import EquipmentCommand, SimulationSession
from .services import dispatch as dispatch_module
from .services.dispatch import apply_command_event, dispatch_next_operation
from .test_handoffs import HandoffTestBase

TOKEN = "t"


class CommandEventLockOrderTests(HandoffTestBase):
    def test_operator_event_locks_the_session_before_the_command_and_order(self):
        _qc_cmd, _tt, tt_cmd = self.run_h1()
        with dispatch_lock_tests.RecordedLocks() as locks:
            apply_command_event(tt_cmd.pk, "cancelled", notify_che=True)
        self.assertEqual(locks.models[0], SimulationSession)
        self.assertIn(EquipmentCommand, locks.models)
        self.assertLess(
            locks.first_index(SimulationSession), locks.first_index(EquipmentCommand),
        )

    def test_a_command_without_a_session_is_still_applied(self):
        # ``simulation_session`` is nullable; there is then no session lock to take.
        _qc_cmd, _tt, tt_cmd = self.run_h1()
        EquipmentCommand.objects.filter(pk=tt_cmd.pk).update(simulation_session=None)
        with dispatch_lock_tests.RecordedLocks() as locks:
            command = apply_command_event(tt_cmd.pk, "cancelled", notify_che=True)
        self.assertEqual(command.status, EquipmentCommand.CANCELLED)
        self.assertNotIn(SimulationSession, locks.models[:1])

    def test_unknown_command_is_still_does_not_exist(self):
        with self.assertRaises(EquipmentCommand.DoesNotExist):
            apply_command_event(uuid.uuid4(), "completed")


@skipUnlessDBFeature("has_select_for_update")
class OperatorEventVersusDispatchRaceTests(TransactionTestCase):
    """Real concurrency on Postgres: the operator event endpoint vs a Q18 dispatch."""

    tt_ids = HandoffTestBase.tt_ids
    setUp = HandoffTestBase.setUp
    che = HandoffTestBase.che
    release = HandoffTestBase.release
    result = HandoffTestBase.result
    command_for = HandoffTestBase.command_for
    chosen_tt = HandoffTestBase.chosen_tt
    run_h1 = HandoffTestBase.run_h1
    transfer_h1 = HandoffTestBase.transfer_h1
    waiting_on_a_lock = dispatch_lock_tests.DispatchVersusResultIngestRaceTests.waiting_on_a_lock

    def wait_for_a_waiter(self, label):
        deadline = time.monotonic() + 10
        while not self.waiting_on_a_lock():
            if time.monotonic() > deadline:
                raise AssertionError(f"{label}: nobody ever waited on a lock")
            time.sleep(0.05)

    def test_operator_event_endpoint_and_q18_dispatch_do_not_deadlock(self):
        if connection.vendor != "postgresql":
            self.skipTest("needs Postgres row locks to interleave two transactions")
        with transaction.atomic():  # results are applied inside process_sparkplug_message
            qc_cmd, _tt, tt_cmd = self.run_h1()
            self.transfer_h1(qc_cmd, tt_cmd)
        errors, responses = {}, {}
        dispatch_holds_the_order = threading.Event()
        original_plan = dispatch_module._plan_dispatch

        def paused_plan(order):
            # The dispatch holds whatever it takes first (the order, or the session
            # and the order); wait until the operator call is queued behind it.
            dispatch_holds_the_order.set()
            self.wait_for_a_waiter("dispatch")
            return original_plan(order)

        def dispatch():
            try:
                with mock.patch.object(dispatch_module, "_plan_dispatch", paused_plan):
                    dispatch_next_operation(self.order.pk)
            except Exception as exc:  # noqa: BLE001 - reported by the assertion below
                errors["dispatch"] = exc
            finally:
                connections.close_all()

        def operator_event():
            try:
                dispatch_holds_the_order.wait(10)
                # D-049 / D-056 BE-3: after transfer_h1 the box is on the TT, so
                # a cancel is refused (409). failed is still accepted.
                responses["event"] = APIClient().post(
                    reverse("equipment-command-event", args=[tt_cmd.pk]),
                    {"event": "failed", "reason": "operator_abort"}, format="json", HTTP_X_OES_TOKEN=TOKEN,
                )
            except Exception as exc:  # noqa: BLE001
                errors["operator_event"] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=dispatch), threading.Thread(target=operator_event)]
        with self.settings(OES_API_TOKEN=TOKEN):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads), "a thread hung")
        self.assertEqual(errors, {}, errors)
        self.assertEqual(responses["event"].status_code, 200, responses["event"].content)
        self.assertEqual(
            EquipmentCommand.objects.get(pk=tt_cmd.pk).status, EquipmentCommand.FAILED,
        )
        # The dispatch went first and was not disturbed: the RTG leg is commanded.
        self.assertTrue(
            EquipmentCommand.objects.filter(assignment__equipment=self.rtg).exists(),
        )
