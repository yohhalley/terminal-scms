"""D-124: the OES equipment map glides CHE markers between polls unless switched off.

The gliding itself is browser code, covered by the Node tests in
``static/execution/equipment_console_layout.test.js``. These tests check that the
setting ``OES_MAP_SMOOTH_MOVEMENT_ENABLED`` (default on) reaches the page as
``smooth_movement`` in the live config the map reads.
"""

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import EnterpriseProjection, EquipmentState, SiteProjection

OES_DIR = Path(__file__).resolve().parent.parent


def json_script(html, element_id):
    match = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>', html, re.S)
    assert match, f"{element_id} not rendered"
    return json.loads(match.group(1))


class MapSmoothMovementSettingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="d124-oes", password="d124-local-only")
        self.client.force_login(self.user)
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="d124-enterprise", name="D-124 Enterprise",
        )
        site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise, source_location_id=1,
            code="d124-terminal", name="D-124 Terminal",
            snapshot_payload={"site": {"configuration_revision": 1}, "location": {"timezone": "UTC"}},
        )
        now = timezone.now()
        EquipmentState.objects.create(
            site=site, tos_che_id=11, name="QC01", equipment_type_code="STS", powered_on=True, is_available=True,
            latitude=17.94, longitude=-102.15, rotation=90.0, device_connected=True, data_valid=True,
            source_timestamp=now, last_seen_at=now,
        )

    def config(self):
        response = self.client.get(reverse("equipment-console-list"))
        self.assertEqual(response.status_code, 200)
        return json_script(response.content.decode(), "equipment-live-config")

    def test_default_is_on(self):
        from django.conf import settings
        self.assertTrue(settings.OES_MAP_SMOOTH_MOVEMENT_ENABLED)
        config = self.config()
        self.assertIs(config["smooth_movement"], True)
        self.assertEqual(config["interval_ms"], 2000, "the poll interval is unchanged")

    @override_settings(OES_MAP_SMOOTH_MOVEMENT_ENABLED=True)
    def test_on_passes_smooth_movement_true(self):
        self.assertIs(self.config()["smooth_movement"], True)

    @override_settings(OES_MAP_SMOOTH_MOVEMENT_ENABLED=False)
    def test_off_passes_smooth_movement_false(self):
        self.assertIs(self.config()["smooth_movement"], False)

    def env_default(self, value):
        env = {k: v for k, v in os.environ.items() if k not in {"OES_MAP_SMOOTH_MOVEMENT_ENABLED", "DATABASE_URL"}}
        env["DJANGO_SETTINGS_MODULE"] = "terminal_oes.settings"
        if value is not None:
            env["OES_MAP_SMOOTH_MOVEMENT_ENABLED"] = value
        out = subprocess.run(
            [sys.executable, "-c",
             "import django; django.setup(); from django.conf import settings; print(settings.OES_MAP_SMOOTH_MOVEMENT_ENABLED)"],
            cwd=OES_DIR, env=env, capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()

    def test_environment_variable_switches_it(self):
        self.assertEqual(self.env_default(None), "True", "unset: on")
        self.assertEqual(self.env_default("true"), "True")
        self.assertEqual(self.env_default("false"), "False")
        self.assertEqual(self.env_default("0"), "False")
