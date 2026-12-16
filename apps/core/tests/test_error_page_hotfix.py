"""The production 500 handler has no request context or database configuration."""
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.views.defaults import server_error


class ErrorPageHotfixTests(SimpleTestCase):
    @override_settings(DEBUG=True)
    def test_server_error_renders_without_site_configuration(self):
        response = server_error(RequestFactory().get('/failed-upload/'))
        self.assertEqual(response.status_code, 500)
        self.assertContains(response, 'ClipCash', status_code=500)
        self.assertContains(response, 'images/favicon.svg', status_code=500)
        self.assertNotContains(response, 'images/favicon.ico', status_code=500)
