"""POL-15 G3/G4: berth-plan length & bollards label, branded MiniTOS login.

G3 is rendered in the browser from berths_data (see
``static/berth_plan_helpers.test.js``). The GET payload still omits
write-only ``bollard_count``; the helper falls back to ``bollards.length``.
G4 overrides ``admin/login.html`` only: same /admin/login/ URL, CSRF, next
and staff-only AdminAuthenticationForm.
"""
import json
import re

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from minitos_core.models import BerthSegment, LayoutAsset, LayoutVersion, LinearAxis, Location
from minitos_core.services import offset_geographic, sync_berth_bollards


def _json_script(response, element_id):
    match = re.search(
        rf'<script id="{element_id}" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    assert match is not None, f'missing json_script {element_id}'
    return json.loads(match.group(1))


class Pol15BrandedLoginTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='pol15-staff', password='test-password', is_staff=True,
        )
        self.plain = User.objects.create_user(
            username='pol15-user', password='test-password', is_staff=False,
        )

    def test_login_page_uses_the_branded_minitos_template(self):
        response = self.client.get(reverse('admin:login'), {'next': '/'})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'admin/login.html')
        self.assertContains(response, 'Log in | MiniTOS')
        self.assertContains(response, 'MiniTOS')
        self.assertContains(response, 'name="username"')
        self.assertContains(response, 'name="password"')
        self.assertContains(response, 'name="next"')
        self.assertContains(response, 'value="/"')
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertContains(response, 'id="id_username"')
        self.assertContains(response, 'id="id_password"')
        self.assertNotContains(response, 'Django administration')
        self.assertNotContains(response, 'Django site admin')
        self.assertNotContains(response, 'admin/css/login.css')
        self.assertNotContains(response, 'admin/js/theme.js')

    def test_login_post_redirects_to_next_as_before(self):
        login_url = reverse('admin:login')
        response = self.client.post(
            login_url,
            {'username': 'pol15-staff', 'password': 'test-password', 'next': '/'},
        )
        self.assertRedirects(response, '/')
        self.assertTrue(self.client.session.get('_auth_user_id'))

        self.client.logout()
        next_path = reverse('terminal_browser')
        response = self.client.post(
            login_url,
            {'username': 'pol15-staff', 'password': 'test-password', 'next': next_path},
        )
        self.assertRedirects(response, next_path)

    def test_non_staff_login_is_still_rejected(self):
        response = self.client.post(
            reverse('admin:login'),
            {'username': 'pol15-user', 'password': 'test-password', 'next': '/admin/'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)
        self.assertContains(response, 'MiniTOS')
        self.assertContains(response, 'Log in | MiniTOS')


class Pol15BerthLabelPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pol15-planner', password='test-password')
        self.client.force_login(self.user)
        self.location = Location.objects.create(
            name='POL-15 Terminal', location_type=Location.TL,
            latitude=40.4, longitude=-3.7,
            map_origin_latitude=40.4, map_origin_longitude=-3.7,
            timezone='UTC',
        )
        self.layout = LayoutVersion.objects.create(
            location=self.location, version=1, name='Working layout', created_by=self.user,
        )
        length_m = 299.9960337481289
        end_latitude, end_longitude = offset_geographic(40.4, -3.7, 0, 300)
        points = [[-3.7, 40.4], [end_longitude, end_latitude]]
        quay = LayoutAsset.objects.create(
            layout_version=self.layout, code='Q-01', name='Quay 01',
            asset_kind=LayoutAsset.QUAY,
            geometry={'type': 'LineString', 'coordinates': points},
            metadata={'width_m': 20},
        )
        axis = LinearAxis.objects.create(
            asset=quay, code='Q-01.FACE', name='Quay face',
            axis_kind=LinearAxis.QUAY_FACE, points=points,
        )
        self.berth = BerthSegment.objects.create(
            quay_asset=quay, quay_face_axis=axis, code='BERTH-01', name='Berth 01',
            start_chainage_m=0, end_chainage_m=length_m,
        )
        sync_berth_bollards(self.berth, bollard_count=13, default_bollard_spacing_m=25)

    def test_berths_payload_omits_write_only_count_and_page_uses_the_helper(self):
        response = self.client.get(reverse('berth_plan', args=[self.location.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        # Exact call: formatBerthLabel(berth), not berth.name or berth.length_m.
        self.assertIn('BerthPlanHelpers.formatBerthLabel(berth)}', html)
        self.assertIn('berth_plan_helpers.js?v=20261206-2', html)
        self.assertNotIn('${berth.bollard_count}', html)
        self.assertNotIn('${berth.length_m} m', html)

        payload = _json_script(response, 'berths-data')
        self.assertEqual(len(payload), 1)
        berth = payload[0]
        self.assertNotIn('bollard_count', berth)
        self.assertIn('bollards', berth)
        self.assertGreater(len(berth['bollards']), 0)
        self.assertAlmostEqual(berth['length_m'], 299.9960337481289, places=6)
