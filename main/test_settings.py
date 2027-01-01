import json
import os
import subprocess
import sys
import tempfile

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from corsheaders.middleware import CorsMiddleware

from main.settings import _is_valid_production_cors_origin


class ProductionCorsOriginValidationTests(SimpleTestCase):
    def test_allows_exact_localhost_development_origin(self):
        origin = 'http://localhost:5173'
        self.assertTrue(_is_valid_production_cors_origin(origin))

    def test_allows_exact_tauri_android_origin(self):
        self.assertTrue(_is_valid_production_cors_origin('https://tauri.localhost'))

    def test_rejects_other_http_origins(self):
        for origin in (
            'http://localhost:5174',
            'http://127.0.0.1:5173',
            'http://example.com',
            'http://tauri.localhost',
        ):
            with self.subTest(origin=origin):
                self.assertFalse(_is_valid_production_cors_origin(origin))

    def test_keeps_https_origins_allowed(self):
        self.assertTrue(_is_valid_production_cors_origin('https://frontend.example.com'))

    @override_settings(
        CORS_ALLOWED_ORIGINS=[
            'http://localhost:5173',
            'https://tauri.localhost',
        ],
        CORS_ALLOW_ALL_ORIGINS=False,
    )
    def test_cors_middleware_accepts_both_frontend_origins(self):
        middleware = CorsMiddleware(lambda request: HttpResponse())

        for origin in ('http://localhost:5173', 'https://tauri.localhost'):
            with self.subTest(origin=origin):
                request = RequestFactory().get('/', HTTP_ORIGIN=origin)
                response = middleware(request)
                self.assertEqual(response['Access-Control-Allow-Origin'], origin)

    @override_settings(
        CORS_ALLOWED_ORIGINS=['https://frontend.cafsule.test'],
        CORS_ALLOW_ALL_ORIGINS=False,
        CORS_ALLOW_CREDENTIALS=False,
    )
    def test_payment_preflight_allows_frontend_origin_method_and_headers_without_credentials(self):
        origin = 'https://frontend.cafsule.test'
        request = RequestFactory().options(
            '/api/sales/customers/00000000-0000-4000-8000-000000000001/record_payment/',
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization, content-type, idempotency-key',
        )
        response = CorsMiddleware(lambda request: HttpResponse())(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Access-Control-Allow-Origin'], origin)
        self.assertIn('POST', response['Access-Control-Allow-Methods'].split(', '))
        self.assertIn('OPTIONS', response['Access-Control-Allow-Methods'].split(', '))
        allowed_headers = {
            header.strip().lower()
            for header in response['Access-Control-Allow-Headers'].split(',')
        }
        self.assertTrue({'authorization', 'content-type', 'idempotency-key'} <= allowed_headers)
        self.assertNotIn('Access-Control-Allow-Credentials', response)

    @override_settings(
        CORS_ALLOWED_ORIGINS=['https://frontend.cafsule.test'],
        CORS_ALLOW_ALL_ORIGINS=False,
        CORS_ALLOW_CREDENTIALS=False,
    )
    def test_payment_preflight_does_not_allow_an_unconfigured_origin(self):
        request = RequestFactory().options(
            '/api/sales/customers/00000000-0000-4000-8000-000000000001/record_payment/',
            HTTP_ORIGIN='https://untrusted.cafsule.test',
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization, content-type, idempotency-key',
        )
        response = CorsMiddleware(lambda request: HttpResponse())(request)

        self.assertNotIn('Access-Control-Allow-Origin', response)


class ProductionFrontendSettingsTests(SimpleTestCase):
    def run_production_settings(self, **overrides):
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
            return result

    def load_production_settings(self, **overrides):
        result = self.run_production_settings(**overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.splitlines()[-1])

    def test_production_rejects_arbitrary_http_and_wildcard_origins(self):
        for origin in ('http://untrusted.example.com', 'https://*.example.com'):
            with self.subTest(origin=origin):
                result = self.run_production_settings(CORS_ALLOWED_ORIGINS=origin)
                self.assertNotEqual(result.returncode, 0)

    def test_backend_only_production_does_not_need_frontend_or_origin_allowlists(self):
        settings = self.load_production_settings()

        self.assertEqual(settings['frontend'], '')
        self.assertEqual(
            settings['cors'],
            ['http://localhost:5173', 'https://tauri.localhost'],
        )
        self.assertEqual(settings['csrf'], [])
        self.assertFalse(settings['cors_all'])

    def test_backend_only_production_accepts_explicit_cors_origins_without_frontend(self):
        settings = self.load_production_settings(
            CORS_ALLOWED_ORIGINS='https://client.cafsule.test',
        )

        self.assertEqual(settings['frontend'], '')
        self.assertEqual(
            settings['cors'],
            [
                'https://client.cafsule.test',
                'http://localhost:5173',
                'https://tauri.localhost',
            ],
        )

    def test_real_frontend_and_independent_csrf_origins_remain_configurable(self):
        settings = self.load_production_settings(
            FRONTEND_URL='https://frontend.cafsule.test',
            CSRF_TRUSTED_ORIGINS='https://trusted.cafsule.test',
        )

        self.assertEqual(settings['frontend'], 'https://frontend.cafsule.test')
        self.assertEqual(
            settings['cors'],
            [
                'https://frontend.cafsule.test',
                'http://localhost:5173',
                'https://tauri.localhost',
            ],
        )
        self.assertEqual(settings['csrf'], ['https://trusted.cafsule.test'])
