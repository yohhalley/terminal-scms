"""POL-15 G4: pin the auth surface of the branded MiniTOS login override.

Adopted from Moon Unit's proposed tests (QA review of #121 @ aa5d5b8).
Together with ``test_pol15_berth_label_login.py`` these kill the
login-template mutants: escaped ``next``, no external assets, same-host
form action, the generic staff-account error, ``type=password``, and
``method="post"``.
"""
import re

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

GENERIC = 'Please enter the correct username and password for a staff account.'


class Pol15LoginHardeningTests(TestCase):
    def setUp(self):
        User.objects.create_user('h-staff', password='test-password', is_staff=True)
        User.objects.create_user('h-plain', password='test-password', is_staff=False)
        User.objects.create_user('h-off', password='test-password', is_staff=True, is_active=False)
        self.url = reverse('admin:login')

    def _post(self, client, username, password, next_url='/admin/'):
        return client.post(self.url, {'username': username, 'password': password, 'next': next_url})

    def test_form_is_a_post_form_with_a_password_input_and_a_csrf_token(self):
        html = self.client.get(self.url).content.decode()
        self.assertRegex(html, r'<form action="[^"]*" method="post"')
        self.assertRegex(html, r'<input type="hidden" name="csrfmiddlewaretoken" value="[A-Za-z0-9]{32,}">')
        self.assertRegex(html, r'<input type="password" name="password"')

    def test_post_without_a_csrf_token_is_forbidden(self):
        client = Client(enforce_csrf_checks=True)
        response = self._post(client, 'h-staff', 'test-password')
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('_auth_user_id', client.session)

    def test_next_never_leaves_the_host(self):
        for bad in ('//evil.example', 'https://evil.example', '/\\evil.example', 'javascript:alert(1)'):
            with self.subTest(next=bad):
                response = self._post(Client(), 'h-staff', 'test-password', bad)
                self.assertEqual(response.status_code, 302)
                self.assertNotIn('evil.example', response['Location'])
                self.assertNotIn('javascript', response['Location'])
        response = self._post(Client(), 'h-staff', 'test-password', '/terminal-browser/')
        self.assertEqual(response['Location'], '/terminal-browser/')

    def test_next_is_escaped_in_the_page(self):
        html = self.client.get(self.url, {'next': '"><script>alert(1)</script>'}).content.decode()
        self.assertNotIn('<script>alert(1)', html)
        self.assertIn('&quot;&gt;&lt;script&gt;', html)

    def test_rejections_show_the_same_generic_message_for_every_kind_of_user(self):
        for label, user, password in (
            ('unknown', 'h-nobody', 'test-password'), ('wrong password', 'h-staff', 'bad'),
            ('non-staff', 'h-plain', 'test-password'), ('inactive', 'h-off', 'test-password'),
        ):
            with self.subTest(case=label):
                client = Client()
                response = self._post(client, user, password)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('_auth_user_id', client.session)
                self.assertContains(response, GENERIC)
                self.assertNotContains(response, 'No such user')
                self.assertNotContains(response, 'inactive')

    def test_page_has_no_external_assets(self):
        html = self.client.get(self.url).content.decode()
        refs = re.findall(r'(?:src|href|action)="([^"]*)"', html) + re.findall(r'url\(([^)]*)\)', html)
        external = [r for r in refs if re.match(r'(?:https?:)?//', r.strip('\'"'))]
        self.assertEqual(external, [])
        self.assertNotIn('@import', html)
