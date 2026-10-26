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
