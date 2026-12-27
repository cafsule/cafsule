import json
import os
import subprocess
import sys
import tempfile

from django.test import SimpleTestCase

from main.settings import _is_valid_production_cors_origin


class ProductionCorsOriginValidationTests(SimpleTestCase):
    def test_allows_exact_localhost_development_origin(self):
        self.assertTrue(_is_valid_production_cors_origin('http://localhost:5173'))

    def test_rejects_other_http_origins(self):
        for origin in (
            'http://localhost:5174',
            'http://127.0.0.1:5173',
            'http://example.com',
        ):
            with self.subTest(origin=origin):
                self.assertFalse(_is_valid_production_cors_origin(origin))

    def test_keeps_https_origins_allowed(self):
        self.assertTrue(_is_valid_production_cors_origin('https://frontend.example.com'))


class ProductionFrontendSettingsTests(SimpleTestCase):
    def load_production_settings(self, **overrides):
        with tempfile.TemporaryDirectory() as media_root:
            env = os.environ.copy()
            for name in ('FRONTEND_URL', 'CORS_ALLOWED_ORIGINS', 'CSRF_TRUSTED_ORIGINS'):
                env.pop(name, None)
            env.update({
                'PYTHON_DOTENV_DISABLED': 'true',
                'DEBUG': 'False',
                'SECRET_KEY': 's' * 50,
                'JWT_SIGNING_KEY': 'j' * 32,
                'DATABASE_URL': 'postgresql://cafsule:password@localhost:5432/cafsule',
                'MEDIA_ROOT': media_root,
                'ALLOWED_HOSTS': 'api.railway.app',
                'CORS_ALLOW_ALL_ORIGINS': 'False',
                'EMAIL_HOST_USER': 'backend@cafsule.test',
                'EMAIL_HOST_PASSWORD': 'smtp-password',
                'DEFAULT_FROM_EMAIL': 'backend@cafsule.test',
                'FEEDBACK_RECIPIENT_EMAIL': 'support@cafsule.test',
            })
            env.update(overrides)
            result = subprocess.run(
                [
                    sys.executable,
                    '-c',
                    (
                        'import json; from main import settings; '
                        'print(json.dumps({'
                        '"frontend": settings.FRONTEND_URL, '
                        '"cors": settings.CORS_ALLOWED_ORIGINS, '
                        '"csrf": settings.CSRF_TRUSTED_ORIGINS, '
                        '"cors_all": settings.CORS_ALLOW_ALL_ORIGINS'
                        '}))'
                    ),
                ],
                capture_output=True,
                check=False,
                env=env,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout.splitlines()[-1])

    def test_backend_only_production_does_not_need_frontend_or_origin_allowlists(self):
        settings = self.load_production_settings()

        self.assertEqual(settings['frontend'], '')
        self.assertEqual(settings['cors'], [])
        self.assertEqual(settings['csrf'], [])
        self.assertFalse(settings['cors_all'])

    def test_backend_only_production_accepts_explicit_cors_origins_without_frontend(self):
        settings = self.load_production_settings(
            CORS_ALLOWED_ORIGINS='https://client.cafsule.test',
        )

        self.assertEqual(settings['frontend'], '')
        self.assertEqual(settings['cors'], ['https://client.cafsule.test'])

    def test_real_frontend_and_independent_csrf_origins_remain_configurable(self):
        settings = self.load_production_settings(
            FRONTEND_URL='https://frontend.cafsule.test',
            CSRF_TRUSTED_ORIGINS='https://trusted.cafsule.test',
        )

        self.assertEqual(settings['frontend'], 'https://frontend.cafsule.test')
        self.assertEqual(settings['cors'], ['https://frontend.cafsule.test'])
        self.assertEqual(settings['csrf'], ['https://trusted.cafsule.test'])
