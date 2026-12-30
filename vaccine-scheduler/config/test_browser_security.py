"""Phase 4 browser security regressions (no network or production credentials)."""
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient
from django.core.cache import cache
from unittest.mock import patch
from config.middleware import BrowserSecurityMiddleware


class BrowserSecurityHeaderTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def response(self, path, mime='text/html', status=200, headers=None):
        def view(request):
            return HttpResponse('test', content_type=mime, status=status, headers=headers or {})
        return BrowserSecurityMiddleware(view)(self.factory.get(path))

    def test_spa_baseline_and_report_only_are_separate(self):
        response = self.response('/')
        self.assertIn("frame-ancestors 'none'", response['Content-Security-Policy'])
        self.assertIn("object-src 'none'", response['Content-Security-Policy'])
        self.assertNotIn('script-src', response['Content-Security-Policy'])
        self.assertIn('script-src', response['Content-Security-Policy-Report-Only'])
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertIn('camera=()', response['Permissions-Policy'])
        self.assertIn('no-store', response['Cache-Control'])

    def test_api_success_and_error_responses_are_not_cached(self):
        for code in (200, 400, 401, 403, 404, 500):
            with self.subTest(code=code):
                response = self.response('/api/dogs/', 'application/json', code,
                                         {'Cache-Control': 'public, max-age=600'})
                self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_recovery_has_no_referrer(self):
        for path in ('/reset-password', '/verify-email/', '/api/auth/csrf/'):
            response = self.response(path)
            self.assertEqual(response['Referrer-Policy'], 'no-referrer')
            self.assertIn('no-store', response['Cache-Control'])

    def test_static_assets_keep_existing_cache_policy(self):
        response = self.response('/assets/app-123.js', 'application/javascript',
                                 headers={'Cache-Control': 'public, max-age=31536000, immutable'})
        self.assertEqual(response['Cache-Control'], 'public, max-age=31536000, immutable')

    def test_private_pdf_can_still_be_framed_same_origin(self):
        response = self.response('/api/dogs/1/documents/1/file/', 'application/pdf',
                                 headers={'X-Frame-Options': 'SAMEORIGIN'})
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        self.assertNotIn('Content-Security-Policy', response)
        self.assertIn('no-store', response['Cache-Control'])

    def test_admin_does_not_get_spa_resource_policy(self):
        response = self.response('/admin/')
        self.assertNotIn('Content-Security-Policy-Report-Only', response)
        self.assertIn("frame-ancestors 'none'", response['Content-Security-Policy'])


@override_settings(CSRF_TRUSTED_ORIGINS=[], CORS_ALLOW_ALL_ORIGINS=False,
                   CORS_ALLOWED_ORIGINS=['https://allowed.example.test'],
                   CORS_ALLOWED_ORIGIN_REGEXES=[], CORS_ALLOW_CREDENTIALS=True)
class BrowserRequestSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient(enforce_csrf_checks=True)

    def test_registration_and_otp_require_csrf(self):
        for path in ('/api/auth/register/', '/api/auth/verify-otp/'):
            self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)
        self.assertEqual(self.client.get('/api/auth/csrf/').status_code, 200)
        token = self.client.cookies['csrftoken'].value
        for path in ('/api/auth/register/', '/api/auth/verify-otp/'):
            # Valid CSRF reaches normal input validation, not CSRF rejection.
            self.assertEqual(self.client.post(path, {}, format='json',
                                             HTTP_X_CSRFTOKEN=token).status_code, 400)

    def test_foreign_origin_is_rejected_even_with_valid_csrf_token(self):
        self.client.get('/api/auth/csrf/')
        token = self.client.cookies['csrftoken'].value
        for path in ('/api/auth/register/', '/api/auth/verify-otp/'):
            self.assertEqual(self.client.post(path, {}, format='json',
                                             HTTP_X_CSRFTOKEN=token,
                                             HTTP_ORIGIN='https://untrusted.example.test').status_code, 403)

    def test_cors_does_not_grant_credentials_to_unlisted_origins(self):
        for origin, allowed in (('https://allowed.example.test', True),
                                ('https://untrusted.example.test', False)):
            response = self.client.options('/api/auth/csrf/', HTTP_ORIGIN=origin,
                                           HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET')
            if allowed:
                self.assertEqual(response['Access-Control-Allow-Origin'], origin)
                self.assertEqual(response['Access-Control-Allow-Credentials'], 'true')
            else:
                self.assertNotIn('Access-Control-Allow-Origin', response)
                self.assertNotIn('Access-Control-Allow-Credentials', response)

    def test_registration_with_csrf_creates_secure_session(self):
        with self.settings(DEBUG=False, CSRF_COOKIE_SECURE=True, SESSION_COOKIE_SECURE=True):
            self.client.get('/api/auth/csrf/')
            token = self.client.cookies['csrftoken'].value
            payload = {
                'email': 'phase4@example.test', 'username': 'Phase4Owner',
                'password': 'Test-only!Password893',
                'password_confirm': 'Test-only!Password893',
                'defer_verification': True,
            }
            with patch('apps.accounts.views.email_service') as service:
                service.send_otp_email.return_value = {'success': True}
                response = self.client.post('/api/auth/register/', payload, format='json',
                                            HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 201, response.data)
            for name in ('access_token', 'refresh_token'):
                self.assertTrue(response.cookies[name]['secure'])
                self.assertTrue(response.cookies[name]['httponly'])
                self.assertEqual(response.cookies[name]['samesite'], 'Lax')
            self.assertTrue(self.client.cookies['csrftoken']['secure'])
