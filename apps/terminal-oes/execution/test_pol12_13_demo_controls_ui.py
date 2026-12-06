"""POL-12 / POL-13 UI (D-101): the "Scenario & dispatch controls" bar on the console.

The bar is one ``{% include %}`` in ``equipment_console.html``; its script is
inlined from ``static/execution/equipment_console_demo_controls.js`` (OES does
not serve static files). Behaviour is covered by the Node tests next to the
script; these tests pin the server-rendered part.
"""

import re
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import EnterpriseProjection, SiteProjection
from .templatetags import demo_controls_tags

BAR_RE = re.compile(r'<section class="dc-bar".*?</section>', re.S)


class DemoControlsBarTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pol13-ui", password="secret")
        self.client.force_login(self.user)
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="demo-ent", name="Demo Enterprise",
        )

    def make_site(self, code, location_id):
        return SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise,
            source_location_id=location_id, code=code, name=code.title(),
        )

    def console(self, **params):
        response = self.client.get(reverse("equipment-console-list"), params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def bar(self, html):
        match = BAR_RE.search(html)
        self.assertIsNotNone(match, "controls bar missing")
        return match.group(0)

    def test_no_site_shows_a_clear_disabled_state_without_script(self):
        html = self.console()
        bar = self.bar(html)
        self.assertIn('data-dc-role="no-site"', bar)
        self.assertIn("No Site yet", bar)
        self.assertEqual(bar.count("disabled"), 2)
        self.assertIn('data-dc-site-id=""', bar)
        self.assertNotIn("EquipmentDemoControls", html)

    def test_defaults_to_the_first_site_and_says_so(self):
        second = self.make_site("site-b", 2)
        first = self.make_site("site-a", 1)
        bar = self.bar(self.console())
        self.assertIn(f'data-dc-site-id="{first.pk}"', bar)
        self.assertNotIn(f'data-dc-site-id="{second.pk}"', bar)
        self.assertIn("demo-ent/site-a", bar)
        self.assertIn("pick a Site in the filter to change", bar)

    def test_site_filter_picks_the_site(self):
        self.make_site("site-a", 1)
        second = self.make_site("site-b", 2)
        bar = self.bar(self.console(site_id=str(second.pk)))
        self.assertIn(f'data-dc-site-id="{second.pk}"', bar)
        self.assertIn("demo-ent/site-b", bar)
        self.assertNotIn("pick a Site", bar)

    def test_unknown_site_filter_falls_back_to_the_first_site(self):
        first = self.make_site("site-a", 1)
        for value in ("999999",):
            bar = self.bar(self.console(site_id=value))
            self.assertIn(f'data-dc-site-id="{first.pk}"', bar)

    def test_bar_carries_endpoints_csrf_controls_and_inlined_script(self):
        self.make_site("site-a", 1)
        html = self.console()
        bar = self.bar(html)
        self.assertIn(f'data-dc-auto-dispatch-url="{reverse("equipment-auto-dispatch")}"', bar)
        self.assertIn(f'data-dc-dispatch-next-url="{reverse("equipment-dispatch-next")}"', bar)
        self.assertIn('data-dc-interval-ms="3000"', bar)
        self.assertIn('name="csrfmiddlewaretoken"', bar)
        self.assertIn('data-dc-action="toggle"', bar)
        self.assertIn('data-dc-action="dispatch-next"', bar)
        self.assertIn("Run scenario (auto-dispatch)", bar)
        self.assertIn("Dispatch next step", bar)
        self.assertIn('data-dc-role="state"', bar)
        self.assertIn('data-dc-role="failures"', bar)
        self.assertIn("<noscript>", bar)
        self.assertNotIn("<form", bar)
        # Buttons stay disabled until the script has the live status (JS-off safe).
        self.assertRegex(bar, r'data-dc-action="toggle"[^>]*disabled')
        self.assertRegex(bar, r'data-dc-action="dispatch-next"[^>]*disabled')
        self.assertIn("EquipmentDemoControls", html)
        self.assertEqual(html.count("equipment_console_demo_controls.js"), 0)

    def test_dispatch_next_keeps_its_tooltip_for_the_script_to_restore(self):
        # G19: the script swaps the title for the reason the button is off and restores it from data-dc-title.
        self.make_site("site-a", 1)
        bar = self.bar(self.console())
        tip = "Internal testing: dispatch the next ready step of the next released order"
        self.assertIn(f'data-dc-title="{tip}"', bar)
        self.assertIn(f'title="{tip}"', bar)

    def test_toggle_does_not_use_aria_pressed(self):
        # QA M-2: the toggle's label changes, so it must not also carry aria-pressed.
        self.make_site("site-a", 1)
        html = self.console()
        bar = self.bar(html)
        self.assertNotIn("aria-pressed", bar)
        self.assertIn('data-dc-on="false"', bar)

    def test_page_makes_no_external_requests_from_the_bar(self):
        self.make_site("site-a", 1)
        html = self.console()
        bar = self.bar(html)
        self.assertNotRegex(bar, r'(src|href)="(https?:)?//')
        self.assertNotIn("http://", demo_controls_tags._script_source())
        self.assertNotIn("https://", demo_controls_tags._script_source())

    def test_include_is_one_line_in_the_console_template(self):
        from pathlib import Path

        template = (
            Path(demo_controls_tags.__file__).resolve().parent.parent
            / "templates" / "execution" / "equipment_console.html"
        ).read_text(encoding="utf-8")
        self.assertEqual(template.count('{% include "execution/_demo_controls.html" %}'), 1)

    def test_config_tag(self):
        self.assertEqual(demo_controls_tags.equipment_demo_controls("")["site_id"], None)
        site = self.make_site("site-a", 1)
        config = demo_controls_tags.equipment_demo_controls(str(site.pk))
        self.assertEqual(config["site_id"], site.pk)
        self.assertTrue(config["site_from_filter"])
        self.assertEqual(config["interval_ms"], 3000)
