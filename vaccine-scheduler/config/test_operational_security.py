"""Phase 5 safety regression tests; no live endpoints or credentials."""
from unittest.mock import patch
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404, HttpResponse
from django.test import RequestFactory, SimpleTestCase
from config.middleware import SecurityBlockMiddleware
from config.staging_safety import validate_staging_origins


class StagingOriginTests(SimpleTestCase):
    host = 'petvaxcalendar-staging.onrender.com'
    origin = 'https://' + host

    def test_exact_staging_origins(self):
        validate_staging_origins([self.host], self.origin, [self.origin], [])

    def test_wildcard_hosts_rejected(self):
        for host in ('*', '.onrender.com'):
            with self.subTest(host=host), self.assertRaises(ImproperlyConfigured):
                validate_staging_origins([host, self.host], self.origin, [], [])

    def test_production_hosts_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_staging_origins([self.host, 'petvaxcalendar.com'], self.origin, [], [])

    def test_unsafe_frontend_urls_rejected(self):
        for url in ('http://' + self.host, 'https://petvaxcalendar.com',
                    self.origin + '/reset-password', self.origin + '?secret=sample'):
            with self.subTest(url=url), self.assertRaises(ImproperlyConfigured):
                validate_staging_origins([self.host], url, [], [])

    def test_foreign_trusted_origins_rejected(self):
        for origin in ('https://petvaxcalendar.com', 'https://*.onrender.com',
                       'http://localhost:5173'):
            with self.subTest(origin=origin), self.assertRaises(ImproperlyConfigured):
                validate_staging_origins([self.host], self.origin, [origin], [])
            with self.subTest(origin=origin), self.assertRaises(ImproperlyConfigured):
                validate_staging_origins([self.host], self.origin, [], [origin])


class ProbeLoggingTests(SimpleTestCase):
    def test_blocked_probe_does_not_log_secret_query_or_user_agent(self):
        request = RequestFactory().get('/?author=123&token=sample-secret',
                                        HTTP_USER_AGENT='sample-sensitive-agent')
        middleware = SecurityBlockMiddleware(lambda request: HttpResponse('ok'))
        with patch('apps.accounts.audit.AuditLog.objects.create') as create:
            with self.assertLogs('security', level='WARNING') as logs:
                with self.assertRaises(Http404):
                    middleware(request)
            logged = str(logs.output) + str(create.call_args)
            self.assertNotIn('sample-secret', logged)
            self.assertNotIn('sample-sensitive-agent', logged)
            self.assertIn('blocked_query', logged)

    def test_blocked_probe_does_not_log_raw_path(self):
        request = RequestFactory().get('/.env/sample-secret')
        middleware = SecurityBlockMiddleware(lambda request: HttpResponse('ok'))
        with patch('apps.accounts.audit.AuditLog.objects.create') as create:
            with self.assertLogs('security', level='WARNING') as logs:
                with self.assertRaises(Http404):
                    middleware(request)
            self.assertNotIn('sample-secret', str(logs.output) + str(create.call_args))
            self.assertIn('blocked_path', str(create.call_args))


class PendingRegistrationAdminSecurityTests(SimpleTestCase):
    def test_verification_credentials_excluded_from_admin_form(self):
        from django.contrib.admin import AdminSite
        from apps.accounts.admin import PendingRegistrationAdmin
        from apps.accounts.models import PendingRegistration
        admin = PendingRegistrationAdmin(PendingRegistration, AdminSite())
        request = RequestFactory().get('/admin/')
        self.assertIn('otp', admin.get_exclude(request))
        self.assertIn('password_hash', admin.get_exclude(request))
        self.assertFalse(admin.has_add_permission(request))
        self.assertFalse(admin.has_change_permission(request))
