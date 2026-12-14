"""D-119 frontend: the React islands in the console template (flag off by default).

With ``OES_REACT_CONSOLE_SPIKE_ENABLED`` off the console page must be byte for
byte the page it was before the spike. Every spike addition to
``equipment_console.html`` sits inside an inline
``{% if oes_react_console_spike_enabled %}...{% endif %}`` block, so the test
renders the template with those blocks cut out (that source is the template on
main) and compares it with the real response. With the flag on, the mount
nodes, the map's ``navigate`` option and the bundle are on the page.
"""

import re
from pathlib import Path

from django.template import engines
from django.urls import reverse

from .services.dispatch import dispatch_next_operation
from .templatetags import equipment_live_tags
from .test_d119_react_console_spike import FLAG_OFF, FLAG_ON, REACT_MARKERS, SpikeBase

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "execution" / "equipment_console.html"
SPIKE_BLOCK = re.compile(r"\{% if oes_react_console_spike_enabled %\}.*?\{% endif %\}", re.S)
CSRF_VALUE = re.compile(r'(name="csrfmiddlewaretoken" value=")[^"]*(")')


def without_spike_blocks(source):
    return SPIKE_BLOCK.sub("", source)


class ConsoleTemplateFlagOffTests(SpikeBase):
    def render_both(self, params):
        response = self.client.get(reverse("equipment-console-list"), params)
        self.assertEqual(response.status_code, 200)
        context = {}
        for layer in response.context:
            context.update(layer.flatten())
        source = without_spike_blocks(TEMPLATE_PATH.read_text(encoding="utf-8"))
        baseline = engines["django"].from_string(source).render(context, response.wsgi_request)
        # Each render masks the CSRF token afresh; nothing else may differ.
        return (
            CSRF_VALUE.sub(r"\1-\2", response.content.decode()),
            CSRF_VALUE.sub(r"\1-\2", baseline),
        )

    def test_spike_blocks_are_the_only_spike_text_in_the_template(self):
        source = TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(SPIKE_BLOCK.findall(source)), 4)
        stripped = without_spike_blocks(source)
        for marker in REACT_MARKERS + ("OesReactConsoleSpike", "oes_react_console_spike_enabled"):
            self.assertNotIn(marker, stripped, marker)
        # The map is created exactly as before (a click reloads with ?equipment=).
        self.assertIn("<script>EquipmentConsoleLayout.createMap(window, document);</script>", stripped)

    @FLAG_OFF
    def test_flag_off_page_is_byte_for_byte_the_template_without_the_spike(self):
        dispatch_next_operation(self.order.pk)
        for params in ({}, {"equipment": self.qc.pk}, {"site_id": self.site.pk, "equipment": self.qc.pk}):
            with self.subTest(params=params):
                page, baseline = self.render_both(params)
                self.assertEqual(page, baseline)
                self.assertNotIn("OesReactConsoleSpike", page)
                self.assertIn("EquipmentConsoleLayout.createMap(window, document);", page)
                for html in (page, baseline):
                    self.assertNotIn("legacy-inspector-caption", html)
                    self.assertNotIn("Legacy inspector, page-load selection (spike comparison)", html)


@FLAG_ON
class ConsoleTemplateFlagOnTests(SpikeBase):
    def page(self, params=None):
        response = self.client.get(reverse("equipment-console-list"), params or {})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_mount_nodes_and_detail_url_template(self):
        html = self.page({"equipment": self.qc.pk})
        self.assertEqual(html.count('id="oes-react-fleet"'), 1)
        self.assertEqual(html.count('id="oes-react-detail"'), 1)
        self.assertIn('data-detail-url="/equipment/0/live.json"', html)
        self.assertIn(f'data-selected-id="{self.qc.pk}"', html)
        # The old list and inspector stay for comparison (D-119 §5.1, §5.2).
        self.assertIn('data-role="equipment-rows"', html)
        self.assertIn('data-role="inspector-live"', html)

    def test_spike_comparison_caption_is_gone(self):
        # D-125: the legacy list and inspector are hidden, so the caption goes too.
        for params in ({}, {"equipment": self.qc.pk}):
            with self.subTest(params=params):
                html = self.page(params)
                self.assertNotIn("legacy-inspector-caption", html)
                self.assertNotIn("spike comparison", html)

    def test_legacy_fleet_list_and_inspector_are_hidden(self):
        # D-125: with React on, the old CHE fleet list and the old inspector
        # (with the manual-override form) stay in the page but are hidden.
        for params in ({}, {"equipment": self.qc.pk}):
            with self.subTest(params=params):
                html = self.page(params)
                self.assertIn('<div class="legacy-console-hidden" data-role="legacy-fleet" hidden>', html)
                self.assertIn('<div class="legacy-console-hidden" data-role="legacy-inspector" hidden>', html)
                self.assertIn(".legacy-console-hidden { display: none; }", html)
                fleet = html.index('data-role="legacy-fleet"')
                self.assertLess(fleet, html.index('data-role="equipment-rows"'))
                self.assertLess(html.index('data-role="equipment-rows"'), html.index('<section class="map-pane">'))
                inspector = html.index('data-role="legacy-inspector"')
                self.assertGreater(inspector, html.index('id="oes-react-detail"'))
                if params:
                    self.assertLess(inspector, html.index('data-role="inspector-live"'))
                    self.assertLess(html.index('class="override-form"'), html.index("</aside>", inspector))

    def test_legacy_poll_is_stopped_once_react_runs_and_legacy_returns_if_it_does_not(self):
        html = self.page()
        self.assertIn("<script>window.OesLegacyLivePoller = EquipmentConsoleLive.init(window, document);</script>", html)
        bundle = equipment_live_tags.REACT_SPIKE_SCRIPT_PATH.read_text(encoding="utf-8")
        tail = html[html.index(bundle) + len(bundle):]
        self.assertIn("if (window.OesReactConsoleSpike) {", tail)
        self.assertIn("window.OesLegacyLivePoller.stop();", tail)
        self.assertIn('document.querySelectorAll(".legacy-console-hidden")', tail)

    def test_map_gets_the_navigate_option_and_the_bundle_is_inlined_once(self):
        html = self.page()
        self.assertIn("EquipmentConsoleLayout.createMap(window, document, {", html)
        self.assertIn("window.OesReactConsoleSpike.navigate(url)", html)
        bundle = equipment_live_tags.REACT_SPIKE_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertGreater(len(bundle), 1000, "the committed bundle, not the placeholder")
        self.assertEqual(html.count(bundle), 1)
        # The bundle comes after the map and the vanilla poller.
        self.assertLess(html.index("EquipmentConsoleLive.init(window, document);"), html.index(bundle))
