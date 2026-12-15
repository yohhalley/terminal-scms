"""TCL-009 (#4): vessel-visit admin panel.

The panel at ``/terminals/<id>/vessel-visits/`` lists a terminal's vessel
visits with status, eta/etd and ata/atd, and offers one POST button per status
that D-025 allows next (``CarrierVisit.allowed_next_statuses``). The POST
re-checks D-025 on the server and saves through ``CarrierVisit.save()``, so
save hooks on InOperation (TCL-010 discharge planning) run, and any
``ValidationError`` they raise rolls the change back and is shown.
"""

import re
import uuid
from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from minitos_core.models import CarrierVisit, ContainerVisit, ExecutionSkip, Location, Order, WorkQueue
from minitos_core.services import visit_completion
from minitos_core.services.visit_completion import OPEN_WORK_INSTRUCTIONS
from minitos_core.scenarios import reset_scenario

ORDER = list(CarrierVisit.STATUS_ORDER)
FORM_RE = re.compile(
    r'<form method="post" action="(?P<action>[^"]+)"[^>]*>.*?name="status" value="(?P<status>[^"]+)"',
    re.DOTALL,
)
BUTTON_RE = re.compile(
    r'<button type="submit" class="button primary"(?P<attrs>[^>]*)>(?P<label>[^<]*)</button>',
)


def make_location(name):
    return Location.objects.create(
        name=name, location_type="TL", latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone="UTC",
    )


def panel_url(location):
    return reverse("vessel_visit_panel", args=[location.pk])


def transition_url(location, visit):
    return reverse("vessel_visit_transition", args=[location.pk, visit.pk])


def row_html(html, visit_name):
    """The panel row for one visit (from its data-visit marker to the next row)."""
    start = html.index(f'data-visit="{visit_name}"')
    following = html.find('class="visit-row"', start)
    return html[start:following] if following != -1 else html[start:]


def offered_statuses(html, visit_name):
    return [match["status"] for match in FORM_RE.finditer(row_html(html, visit_name))]


class PanelTestCase(TestCase):
    def setUp(self):
        self.location = make_location("TCL-009 Terminal")
        self.user = User.objects.create_user(username="tcl009", password="test-password")
        self.client.force_login(self.user)

    def make_visit(self, name, status=CarrierVisit.PLANNED, **extra):
        return CarrierVisit.objects.create(
            name=name, status=status, location=extra.pop("location", self.location), **extra,
        )

    def add_discharge_order(self, visit, status=Order.PLANNED):
        container_visit = ContainerVisit.objects.create(
            ib_carrier=visit, location=visit.location,
        )
        return Order.objects.create(
            order_type=Order.MOVE_IN, status=status, container_number=container_visit,
        )


class PanelListTests(PanelTestCase):
    def test_lists_vessel_visits_with_status_and_actual_times(self):
        self.make_visit(
            "TCL009-A", status=CarrierVisit.ARRIVED, vessel_name="MSC Demo",
            ata=datetime(2026, 11, 2, 8, 30, tzinfo=UTC),
        )
        self.make_visit(
            "TCL009-D", status=CarrierVisit.DEPARTED,
            ata=datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
            atd=datetime(2026, 11, 1, 18, 45, tzinfo=UTC),
        )
        response = self.client.get(panel_url(self.location))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        arrived = row_html(html, "TCL009-A")
        self.assertIn('data-status="Arrived"', arrived)
        self.assertIn("MSC Demo", arrived)
        self.assertIn('<span data-field="ata">2026-11-02 08:30</span>', arrived)
        self.assertIn('<span data-field="atd">-</span>', arrived)
        departed = row_html(html, "TCL009-D")
        self.assertIn('data-status="Departed"', departed)
        self.assertIn('<span data-field="atd">2026-11-01 18:45</span>', departed)
        self.assertIn("Final status", departed)

    def test_times_are_shown_in_the_terminal_timezone(self):
        self.location.timezone = "Europe/Madrid"
        self.location.save()
        self.make_visit(
            "TCL009-TZ", status=CarrierVisit.ARRIVED,
            ata=datetime(2026, 11, 2, 8, 30, tzinfo=UTC),
        )
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn("times in Europe/Madrid", html)
        self.assertIn('<span data-field="ata">2026-11-02 09:30</span>', row_html(html, "TCL009-TZ"))

    def test_only_this_terminals_vessel_visits_are_listed(self):
        other = make_location("TCL-009 Other Terminal")
        self.make_visit("TCL009-MINE")
        self.make_visit("TCL009-TRUCK", visit_type=CarrierVisit.TRUCK)
        self.make_visit("TCL009-OTHER", location=other)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn('data-visit="TCL009-MINE"', html)
        self.assertNotIn("TCL009-TRUCK", html)
        self.assertNotIn("TCL009-OTHER", html)

    def test_empty_terminal(self):
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn("No vessel visits at this terminal.", html)

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(panel_url(self.location))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response["Location"])

    def test_unknown_terminal_is_404(self):
        self.assertEqual(self.client.get(reverse("vessel_visit_panel", args=[999999])).status_code, 404)

    def test_terminal_browser_links_to_the_panel(self):
        html = self.client.get(reverse("terminal_browser")).content.decode()
        self.assertIn(f'href="{panel_url(self.location)}"', html)


class PanelButtonTests(PanelTestCase):
    def test_buttons_are_exactly_the_d025_allowed_next_statuses(self):
        for current in ORDER:
            self.make_visit(f"TCL009-{current}", status=current)
        html = self.client.get(panel_url(self.location)).content.decode()
        for current in ORDER:
            with self.subTest(current=current):
                self.assertEqual(
                    offered_statuses(html, f"TCL009-{current}"),
                    CarrierVisit.allowed_next_statuses(current),
                )

    def test_buttons_follow_the_skip_switch(self):
        # The panel reads D-025 from the model, so turning the skip rule off
        # (pending E4) offers every later status without a panel change.
        self.make_visit("TCL009-SW", status=CarrierVisit.ARRIVED)
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            html = self.client.get(panel_url(self.location)).content.decode()
        self.assertEqual(offered_statuses(html, "TCL009-SW"), ["InOperation", "Complete", "Departed"])

    def test_buttons_post_to_the_visit_transition_url_with_a_csrf_token(self):
        visit = self.make_visit("TCL009-CSRF", status=CarrierVisit.ARRIVED)
        html = self.client.get(panel_url(self.location)).content.decode()
        row = row_html(html, "TCL009-CSRF")
        self.assertIn(f'action="{transition_url(self.location, visit)}"', row)
        self.assertIn('name="csrfmiddlewaretoken"', row)
        self.assertIn(">In Operation</button>", row)


class PanelTransitionTests(PanelTestCase):
    def test_valid_transition_saves_and_redirects_with_a_message(self):
        visit = self.make_visit("TCL009-OK", status=CarrierVisit.ARRIVED)
        response = self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
        self.assertRedirects(response, panel_url(self.location), fetch_redirect_response=False)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.IN_OPERATION)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn("Visit TCL009-OK status changed from Arrived to In Operation.", html)
        self.assertEqual(offered_statuses(html, "TCL009-OK"), CarrierVisit.allowed_next_statuses("InOperation"))

    def test_every_forward_step_through_the_panel(self):
        visit = self.make_visit("TCL009-WALK")
        for target in ORDER[1:]:
            response = self.client.post(transition_url(self.location, visit), {"status": target})
            self.assertEqual(response.status_code, 302, (target, response.content[:500]))
            visit.refresh_from_db()
            self.assertEqual(visit.status, target)

    def test_backward_transition_is_refused_with_a_message(self):
        visit = self.make_visit("TCL009-BACK", status=CarrierVisit.ARRIVED)
        response = self.client.post(transition_url(self.location, visit), {"status": "Created"})
        self.assertEqual(response.status_code, 409)
        html = response.content.decode()
        self.assertIn('role="alert"', html)
        self.assertIn("Visit TCL009-BACK cannot go back from Arrived to Created", html)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_skipped_transition_is_refused_while_the_skip_rule_is_on(self):
        if not CarrierVisit.REFUSE_SKIPPED_STEPS:
            self.skipTest("REFUSE_SKIPPED_STEPS is off (E4): skips are allowed")
        visit = self.make_visit("TCL009-SKIP", status=CarrierVisit.ARRIVED)
        response = self.client.post(transition_url(self.location, visit), {"status": "Departed"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("cannot skip from Arrived to Departed", response.content.decode())
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_unknown_or_missing_status_is_400(self):
        visit = self.make_visit("TCL009-BAD", status=CarrierVisit.ARRIVED)
        response = self.client.post(transition_url(self.location, visit), {"status": "Sunk"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("is not a vessel-visit status", response.content.decode())
        response = self.client.post(transition_url(self.location, visit), {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("No status was chosen.", response.content.decode())
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_same_status_is_a_no_op(self):
        visit = self.make_visit("TCL009-SAME", status=CarrierVisit.ARRIVED)
        before = CarrierVisit.objects.get(pk=visit.pk).last_updated
        response = self.client.post(transition_url(self.location, visit), {"status": "Arrived"}, follow=True)
        self.assertContains(response, "Visit TCL009-SAME is already Arrived; no change.")
        self.assertEqual(CarrierVisit.objects.get(pk=visit.pk).last_updated, before)

    def test_ata_and_atd_are_not_changed_by_a_transition(self):
        # D-025 / PR #27 change the status only (PR #21 Q2 on ata/atd is open).
        ata = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)
        visit = self.make_visit("TCL009-TIMES", status=CarrierVisit.ARRIVED, ata=ata)
        self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
        visit.refresh_from_db()
        self.assertEqual((visit.ata, visit.atd), (ata, None))

    def test_visit_of_another_terminal_or_type_is_404(self):
        other = make_location("TCL-009 Other Terminal")
        foreign = self.make_visit("TCL009-FOREIGN", status=CarrierVisit.ARRIVED, location=other)
        truck = self.make_visit("TCL009-TT", status=CarrierVisit.ARRIVED, visit_type=CarrierVisit.TRUCK)
        for visit in (foreign, truck):
            response = self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
            self.assertEqual(response.status_code, 404)
            visit.refresh_from_db()
            self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_get_is_not_allowed(self):
        visit = self.make_visit("TCL009-GET", status=CarrierVisit.ARRIVED)
        self.assertEqual(self.client.get(transition_url(self.location, visit)).status_code, 405)

    def test_post_without_csrf_token_is_refused(self):
        visit = self.make_visit("TCL009-NOCSRF", status=CarrierVisit.ARRIVED)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(transition_url(self.location, visit), {"status": "InOperation"})
        self.assertEqual(response.status_code, 403)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_post_with_the_page_csrf_token_is_accepted(self):
        visit = self.make_visit("TCL009-WITHCSRF", status=CarrierVisit.ARRIVED)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        html = client.get(panel_url(self.location)).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', row_html(html, "TCL009-WITHCSRF"))[1]
        response = client.post(
            transition_url(self.location, visit), {"status": "InOperation", "csrfmiddlewaretoken": token},
        )
        self.assertEqual(response.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.IN_OPERATION)


class InOperationHookTests(PanelTestCase):
    """InOperation goes through CarrierVisit.save(), the hook point TCL-010
    discharge planning uses; a refusal from that hook is shown and rolled back."""

    def test_in_operation_is_saved_through_carrier_visit_save(self):
        visit = self.make_visit("TCL009-HOOK", status=CarrierVisit.ARRIVED)
        real_save = CarrierVisit.save
        seen = []

        def recording_save(instance, *args, **kwargs):
            seen.append((instance.pk, instance.status, kwargs.get("update_fields")))
            return real_save(instance, *args, **kwargs)

        with mock.patch.object(CarrierVisit, "save", autospec=True, side_effect=recording_save):
            response = self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(seen, [(visit.pk, CarrierVisit.IN_OPERATION, None)])

    def test_a_refusal_from_the_save_hook_rolls_back_and_is_shown(self):
        # Stand-in for TCL-010's DischargePlanningError (a ValidationError on
        # ``status``) raised after the row was written: the change is undone.
        visit = self.make_visit("TCL009-HOOKFAIL", status=CarrierVisit.ARRIVED)
        real_save = CarrierVisit.save

        def failing_save(instance, *args, **kwargs):
            real_save(instance, *args, **kwargs)
            if instance.status == CarrierVisit.IN_OPERATION:
                raise ValidationError(
                    {"status": ValidationError("Visit TCL009-HOOKFAIL cannot go to InOperation: no layout.")},
                )

        with mock.patch.object(CarrierVisit, "save", autospec=True, side_effect=failing_save):
            response = self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("cannot go to InOperation: no layout.", response.content.decode())
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)

    def test_other_transitions_do_not_hit_the_hook_path_twice(self):
        visit = self.make_visit("TCL009-ONCE", status=CarrierVisit.PLANNED)
        with mock.patch.object(CarrierVisit, "save", autospec=True) as save:
            self.client.post(transition_url(self.location, visit), {"status": "Announced"})
        self.assertEqual(save.call_count, 1)


class SeededDemoPanelTests(TestCase):
    """Demo script steps 2-4 on the import_v1 seed (D-018: the visit is Arrived)."""

    def setUp(self):
        reset_scenario("import_v1")
        self.visit = CarrierVisit.objects.get()
        self.location = self.visit.location
        self.user = User.objects.create_user(username="tcl009-seed", password="test-password")
        self.client.force_login(self.user)

    def test_seeded_visit_is_arrived_with_its_container_and_offers_in_operation(self):
        html = self.client.get(panel_url(self.location)).content.decode()
        row = row_html(html, self.visit.name)
        self.assertIn('data-status="Arrived"', row)
        self.assertNotIn('<span data-field="ata">-</span>', row)
        self.assertIn("1 inbound", row)
        self.assertEqual(offered_statuses(html, self.visit.name), ["InOperation"])

    def test_demo_refusal_then_in_operation(self):
        url = transition_url(self.location, self.visit)
        refused = self.client.post(url, {"status": "Created"})
        self.assertEqual(refused.status_code, 409)
        self.assertIn("cannot go back from Arrived to Created", refused.content.decode())
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)
        # TCL-010b: no order before InOperation (D-048); the panel's
        # InOperation creates exactly one MOVE_IN order (TCL-010 planning).
        self.assertFalse(Order.objects.filter(container_number__ib_carrier=self.visit).exists())
        response = self.client.post(url, {"status": "InOperation"})
        self.assertEqual(response.status_code, 302)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        self.assertEqual(
            Order.objects.filter(container_number__ib_carrier=self.visit, order_type=Order.MOVE_IN).count(), 1,
        )


def confirm_text(html, visit_name):
    """The confirm() message on the visit row, with escapejs undone."""
    row = row_html(html, visit_name)
    match = re.search(r"onsubmit=\"return confirm\('(.*?)'\);\"", row)
    if not match:
        return None
    return match.group(1).encode("utf-8").decode("unicode_escape")


def complete_button(html, visit_name):
    """The Complete submit button in one visit row, or None."""
    row = row_html(html, visit_name)
    for match in BUTTON_RE.finditer(row):
        # Match the hidden status input that belongs to the same form.
        start = row.rfind("<form", 0, match.start())
        chunk = row[start:match.end()]
        if 'name="status" value="Complete"' in chunk:
            return match
    return None


class CompleteGuardTests(PanelTestCase):
    """Refuse In Operation -> Complete while an order tied to the visit is open, failed or skipped."""

    def test_complete_is_disabled_while_orders_are_not_done(self):
        visit = self.make_visit("TCL009-OPEN", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.PLANNED)
        self.add_discharge_order(visit, Order.RELEASED)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-OPEN")
        self.assertIsNotNone(button)
        self.assertIn(" disabled", button["attrs"])
        self.assertIn('aria-disabled="true"', button["attrs"])
        self.assertEqual(button["label"], "Record work complete")
        self.assertIn("Cannot record work complete while 2 work instructions are not Done (2 open).", html)
        # The same guard is in the live-refresh fragment.
        live = self.client.get(reverse("vessel_visit_panel_live", args=[self.location.pk])).content.decode()
        live_button = complete_button(live, "TCL009-OPEN")
        self.assertIsNotNone(live_button)
        self.assertIn(" disabled", live_button["attrs"])
        self.assertIn("Cannot record work complete while 2 work instructions are not Done (2 open).", live)

    def test_complete_is_enabled_when_every_discharge_order_is_done(self):
        visit = self.make_visit("TCL009-DONE", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.COMPLETE)
        self.add_discharge_order(visit, Order.COMPLETE)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-DONE")
        self.assertIsNotNone(button)
        self.assertNotIn("disabled", button["attrs"])
        self.assertEqual(button["label"], "Record work complete")
        self.assertNotIn("Cannot record work complete", row_html(html, "TCL009-DONE"))
        self.assertEqual(
            confirm_text(html, "TCL009-DONE"),
            "Record work complete for TCL009-DONE? Open work instructions: 0.",
        )

    def test_cancelled_orders_are_closed(self):
        visit = self.make_visit("TCL009-CANC", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.CANCELLED)
        self.add_discharge_order(visit, Order.COMPLETE)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-CANC")
        self.assertIsNotNone(button)
        self.assertNotIn("disabled", button["attrs"])

    def test_failed_and_skipped_orders_disable_complete_with_a_reason_count(self):
        visit = self.make_visit("TCL009-FAIL", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.FAILED)
        skipped = self.add_discharge_order(visit, Order.COMPLETE)
        Order.objects.filter(pk=skipped.pk).update(skipped_by_simulator=True)
        self.add_discharge_order(visit, Order.PLANNED)
        self.add_discharge_order(visit, Order.CANCELLED)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-FAIL")
        self.assertIsNotNone(button)
        self.assertIn(" disabled", button["attrs"])
        self.assertIn(
            "Cannot record work complete while 3 work instructions are not Done "
            "(1 open, 1 failed, 1 skipped by simulator).",
            html,
        )
        self.assertEqual(visit_completion.open_work(visit).total, 3)

    def test_a_failed_order_alone_disables_the_button(self):
        # QA S-2 (V3): the button follows the total, not only the open count.
        visit = self.make_visit("TCL009-FONLY", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.FAILED)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-FONLY")
        self.assertIsNotNone(button)
        self.assertIn(" disabled", button["attrs"])
        self.assertIn('aria-disabled="true"', button["attrs"])
        self.assertIn("Cannot record work complete while 1 work instruction is not Done (1 failed).", row_html(html, "TCL009-FONLY"))

    def test_a_skipped_by_simulator_order_alone_disables_the_button(self):
        # QA S-2 (V3): both ways a skip shows, the flag and an ExecutionSkip row.
        flagged = self.make_visit("TCL009-SFLAG", status=CarrierVisit.IN_OPERATION)
        order = self.add_discharge_order(flagged, Order.COMPLETE)
        Order.objects.filter(pk=order.pk).update(skipped_by_simulator=True)
        rowed = self.make_visit("TCL009-SROW", status=CarrierVisit.IN_OPERATION)
        ExecutionSkip.objects.create(
            skip_id=uuid.uuid4(), order=self.add_discharge_order(rowed, Order.COMPLETE),
            reason="SIMULATOR_FAILURE", wait="W1", skipped_step="qc_cycle", stuck_since_ms=1000,
            occurred_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        for name in ("TCL009-SFLAG", "TCL009-SROW"):
            with self.subTest(visit=name):
                html = self.client.get(panel_url(self.location)).content.decode()
                button = complete_button(html, name)
                self.assertIsNotNone(button)
                self.assertIn(" disabled", button["attrs"])
                self.assertIn('aria-disabled="true"', button["attrs"])
                self.assertIn(
                    "Cannot record work complete while 1 work instruction is not Done (1 skipped by simulator).",
                    row_html(html, name),
                )

    def test_each_panel_row_shows_its_own_visits_open_work(self):
        # QA S-1 (V8): with several visits listed, a visit with open work is disabled and
        # a visit without it is not, whichever comes first.
        clear = self.make_visit("TCL009-PA", status=CarrierVisit.IN_OPERATION)
        busy = self.make_visit("TCL009-PB", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(busy, Order.PLANNED)
        self.add_discharge_order(clear, Order.COMPLETE)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertNotIn("disabled", complete_button(html, "TCL009-PA")["attrs"])
        self.assertNotIn("Cannot record work complete", row_html(html, "TCL009-PA"))
        self.assertIn(" disabled", complete_button(html, "TCL009-PB")["attrs"])
        self.assertIn("Cannot record work complete while 1 work instruction is not Done (1 open).", row_html(html, "TCL009-PB"))

    def test_a_refused_panel_jump_to_departed_names_departed(self):
        # QA m-2 / TL n-2, panel side.
        visit = self.make_visit("TCL009-JUMP", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.PLANNED)
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            response = self.client.post(transition_url(self.location, visit), {"status": "Departed"})
        self.assertEqual(response.status_code, 409)
        html = response.content.decode()
        self.assertIn("Visit TCL009-JUMP cannot move to Departed while 1 work instruction is not Done (1 open).", html)
        self.assertNotIn("cannot move to Work complete", html)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.IN_OPERATION)

    def test_load_queue_and_restow_orders_disable_complete(self):
        visit = self.make_visit("TCL009-TIED", status=CarrierVisit.IN_OPERATION)
        Order.objects.create(
            order_type=Order.MOVE_OUT, status=Order.PLANNED,
            container_number=ContainerVisit.objects.create(ob_carrier=visit, location=self.location),
        )
        queue = WorkQueue.objects.create(name="QC-TIED", carrier_visit=visit, location=self.location)
        Order.objects.create(order_type=Order.SHIFT, status=Order.RELEASED, work_queue=queue)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn(" disabled", complete_button(html, "TCL009-TIED")["attrs"])
        self.assertIn("Cannot record work complete while 2 work instructions are not Done (2 open).", html)

    def test_one_panel_render_does_not_query_orders_per_visit(self):
        for index in range(3):
            visit = self.make_visit(f"TCL009-Q{index}", status=CarrierVisit.IN_OPERATION)
            self.add_discharge_order(visit, Order.PLANNED)
        self.client.get(panel_url(self.location))  # warm up
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            self.client.get(panel_url(self.location))
        order_queries = [q for q in queries if 'FROM "minitos_core_order"' in q["sql"]]
        self.assertEqual(len(order_queries), 1, [q["sql"] for q in order_queries])

    def test_a_housekeeping_order_is_not_counted(self):
        visit = self.make_visit("TCL009-HK", status=CarrierVisit.IN_OPERATION)
        Order.objects.create(order_type=Order.HOUSEKEEPING, status=Order.PLANNED)
        html = self.client.get(panel_url(self.location)).content.decode()
        button = complete_button(html, "TCL009-HK")
        self.assertIsNotNone(button)
        self.assertNotIn("disabled", button["attrs"])

    def test_transition_to_complete_is_409_while_work_is_open(self):
        visit = self.make_visit("TCL009-409", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.PLANNED)
        self.add_discharge_order(visit, Order.IN_PROGRESS)
        self.add_discharge_order(visit, Order.COMPLETE)
        self.add_discharge_order(visit, Order.CANCELLED)
        response = self.client.post(transition_url(self.location, visit), {"status": "Complete"})
        self.assertEqual(response.status_code, 409)
        html = response.content.decode()
        self.assertIn('role="alert"', html)
        self.assertIn(f'data-error-code="{OPEN_WORK_INSTRUCTIONS}"', html)
        self.assertIn('data-open-work-count="2"', html)
        self.assertIn('data-open-work-open="2"', html)
        self.assertIn(
            "Visit TCL009-409 cannot move to Work complete while 2 work instructions are not Done (2 open).",
            html,
        )
        self.assertNotIn(f"({OPEN_WORK_INSTRUCTIONS})", html)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.IN_OPERATION)

    def test_transition_to_complete_succeeds_when_every_order_is_done(self):
        visit = self.make_visit("TCL009-OKC", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.COMPLETE)
        response = self.client.post(transition_url(self.location, visit), {"status": "Complete"})
        self.assertRedirects(response, panel_url(self.location), fetch_redirect_response=False)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.COMPLETE)

    def test_transition_to_complete_succeeds_when_the_visit_has_no_orders(self):
        visit = self.make_visit("TCL009-NONE", status=CarrierVisit.IN_OPERATION)
        response = self.client.post(transition_url(self.location, visit), {"status": "Complete"})
        self.assertEqual(response.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.COMPLETE)

    def test_in_operation_and_departed_are_not_blocked_by_open_work(self):
        arrived = self.make_visit("TCL009-ARR", status=CarrierVisit.ARRIVED)
        response = self.client.post(transition_url(self.location, arrived), {"status": "InOperation"})
        self.assertEqual(response.status_code, 302)
        arrived.refresh_from_db()
        self.assertEqual(arrived.status, CarrierVisit.IN_OPERATION)

        completed = self.make_visit("TCL009-DEP", status=CarrierVisit.COMPLETE)
        self.add_discharge_order(completed, Order.PLANNED)
        html = self.client.get(panel_url(self.location)).content.decode()
        row = row_html(html, "TCL009-DEP")
        self.assertIn(">Record departure (ATD)</button>", row)
        self.assertNotIn(" disabled", row)
        response = self.client.post(transition_url(self.location, completed), {"status": "Departed"})
        self.assertEqual(response.status_code, 302)
        completed.refresh_from_db()
        self.assertEqual(completed.status, CarrierVisit.DEPARTED)

    def test_disabled_complete_has_no_confirm_dialog(self):
        visit = self.make_visit("TCL009-NOCF", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.PLANNED)
        row = row_html(self.client.get(panel_url(self.location)).content.decode(), "TCL009-NOCF")
        self.assertNotIn("onsubmit=", row)
        self.assertNotIn("Record work complete for TCL009-NOCF?", row)

    def test_confirm_names_the_visit_and_uses_a_zero_open_count(self):
        visit = self.make_visit("V001", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.COMPLETE)
        row = row_html(self.client.get(panel_url(self.location)).content.decode(), "V001")
        self.assertEqual(
            confirm_text(self.client.get(panel_url(self.location)).content.decode(), "V001"),
            "Record work complete for V001? Open work instructions: 0.",
        )
        # Other transitions are not confirmed.
        arrived = self.make_visit("TCL009-CFARR", status=CarrierVisit.ARRIVED)
        arrived_row = row_html(self.client.get(panel_url(self.location)).content.decode(), "TCL009-CFARR")
        self.assertIn(">In Operation</button>", arrived_row)
        self.assertNotIn("onsubmit=", arrived_row)

    def test_the_panel_and_the_api_share_one_check(self):
        from rest_framework.test import APIClient
        visit = self.make_visit("TCL009-SHARED", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.PLANNED)
        with mock.patch.object(visit_completion, "open_work", wraps=visit_completion.open_work) as shared:
            panel = self.client.post(transition_url(self.location, visit), {"status": "Complete"})
            api_client = APIClient()
            api_client.force_authenticate(user=self.user)
            api = api_client.post(
                reverse("minitos_core:transition_visit_status", args=[visit.pk]), {"status": "Complete"}, format="json",
            )
        self.assertEqual((panel.status_code, api.status_code), (409, 409))
        self.assertEqual(shared.call_count, 2)
        self.assertIn(OPEN_WORK_INSTRUCTIONS, panel.content.decode())
        self.assertEqual(api.data["code"], OPEN_WORK_INSTRUCTIONS)


class WorkCompleteLabelPanelTests(PanelTestCase):
    """Q4 A: the screens say Work complete; the posted value stays Complete."""

    def test_pill_footnote_and_flash_say_work_complete(self):
        visit = self.make_visit("TCL009-LBL", status=CarrierVisit.COMPLETE)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn(">Work complete<", row_html(html, "TCL009-LBL"))
        self.assertIn("In Operation → Work complete → Departed", html)
        self.assertNotIn(">Complete<", row_html(html, "TCL009-LBL"))

        running = self.make_visit("TCL009-LBL2", status=CarrierVisit.IN_OPERATION)
        response = self.client.post(transition_url(self.location, running), {"status": "Complete"}, follow=True)
        messages = [str(message) for message in response.context["messages"]]
        self.assertIn("Visit TCL009-LBL2 status changed from In Operation to Work complete.", messages)
        self.assertEqual(response.status_code, 200)
        # The wire value is still Complete.
        running_html = row_html(self.client.get(panel_url(self.location)).content.decode(), "TCL009-LBL2")
        self.assertIn(">Work complete<", running_html)
        running.refresh_from_db()
        self.assertEqual(running.status, "Complete")


class WordingAddendumPanelTests(PanelTestCase):
    """D-117 addendum (Yael, 13 Dec 2026): confirm dialog and footnote wording."""

    def test_footnote_drops_d025_and_keeps_work_complete(self):
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertIn(
            '<p class="order-note">Status order: Created → Announced → Arrived → '
            "In Operation → Work complete → Departed.",
            html,
        )
        self.assertNotIn("Status order (D-025)", html)

    def test_confirm_dialog_says_open_work_instructions(self):
        visit = self.make_visit("V001", status=CarrierVisit.IN_OPERATION)
        self.add_discharge_order(visit, Order.COMPLETE)
        html = self.client.get(panel_url(self.location)).content.decode()
        self.assertEqual(
            confirm_text(html, "V001"),
            "Record work complete for V001? Open work instructions: 0.",
        )
        self.assertNotIn("Open discharge orders", html)

    def test_panel_backward_refusal_from_complete_says_completed(self):
        visit = self.make_visit("V001", status=CarrierVisit.COMPLETE)
        response = self.client.post(transition_url(self.location, visit), {"status": "InOperation"})
        self.assertEqual(response.status_code, 409)
        self.assertIn(
            "Visit V001 cannot go back from Completed to InOperation: vessel visit status only "
            "moves forward.",
            response.content.decode(),
        )
        visit.refresh_from_db()
        self.assertEqual(visit.status, "Complete")
