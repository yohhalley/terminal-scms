"""CI headroom: the fast MD5 hasher applies only under ``manage.py test``."""
import json
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

MD5 = 'django.contrib.auth.hashers.MD5PasswordHasher'
PBKDF2 = 'django.contrib.auth.hashers.PBKDF2PasswordHasher'
APP_DIR = Path(__file__).resolve().parent.parent


def _hashers_outside_tests(argv):
    """PASSWORD_HASHERS seen by a fresh process whose sys.argv is ``argv``."""
    code = (
        'import json, sys\n'
        f'sys.argv = {argv!r}\n'
        'import django\n'
        'from django.conf import settings\n'
        'django.setup()\n'
        'print(json.dumps(list(settings.PASSWORD_HASHERS)))\n'
    )
    env = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'minitos_site.settings'}
    out = subprocess.run(
        [sys.executable, '-c', code], cwd=APP_DIR, env=env,
        capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


class PasswordHasherSettingsTests(SimpleTestCase):
    def test_manage_py_test_uses_md5_hasher(self):
        self.assertEqual(settings.PASSWORD_HASHERS, [MD5])

    def test_other_commands_keep_default_pbkdf2_hashers(self):
        for argv in (['manage.py', 'runserver'], ['gunicorn'], ['manage.py', 'migrate'], ['manage.py', 'shell', '-c', 'test']):
            with self.subTest(argv=argv):
                hashers = _hashers_outside_tests(argv)
                self.assertNotIn(MD5, hashers)
                self.assertEqual(hashers[0], PBKDF2)
