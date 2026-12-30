from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIClient

from .models import PendingRegistration
from .permissions import HasVerifiedEmail
from .serializers import UserSerializer
from .throttles import AuthRateThrottle

User = get_user_model()


@override_settings(FRONTEND_URL='https://staging.example.test')
class DeferredRegistrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.email = 'onboarding@example.test'
        self.payload = {
            'email': self.email, 'username': 'TestOwner',
            'password': 'Test-only!Password893',
            'password_confirm': 'Test-only!Password893',
            'defer_verification': True,
        }

    def register(self, success=True):
        with patch('apps.accounts.views.email_service') as service:
            service.send_otp_email.return_value = {'success': success}
            return self.client.post('/api/auth/register/', self.payload, format='json')

    def test_registration_creates_restricted_account_and_session(self):
        response = self.register()
        self.assertEqual(response.status_code, 201, response.data)
        user = User.objects.get(email=self.email)
        self.assertFalse(user.email_verified)
        self.assertTrue(user.check_password(self.payload['password']))
        self.assertIn('access_token', response.cookies)
        self.assertTrue(response.cookies['access_token']['httponly'])
        self.assertIn('refresh_token', response.cookies)

    def test_email_delivery_failure_does_not_prevent_onboarding(self):
        response = self.register(success=False)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.data['verification_email_sent'])

    def test_otp_requires_matching_authenticated_account(self):
        self.register()
        pending = PendingRegistration.objects.get(email=self.email)
        anonymous = APIClient()
        response = anonymous.post('/api/auth/verify-otp/', {'email': self.email, 'otp': pending.otp}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.get(email=self.email).email_verified)

    def test_valid_otp_verifies_account_and_is_single_use(self):
        self.register()
        user = User.objects.get(email=self.email)
        pending = PendingRegistration.objects.get(email=self.email)
        self.client.force_authenticate(user=user)
        payload = {'email': self.email, 'otp': pending.otp}
        with patch('apps.brevo.services.sync_new_user'):
            response = self.client.post('/api/auth/verify-otp/', payload, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        user.refresh_from_db()
        self.assertTrue(user.email_verified)
        self.assertFalse(PendingRegistration.objects.filter(email=self.email).exists())
        self.assertEqual(self.client.post('/api/auth/verify-otp/', payload, format='json').status_code, 400)

    def test_expired_otp_rejected(self):
        self.register()
        user = User.objects.get(email=self.email)
        pending = PendingRegistration.objects.get(email=self.email)
        pending.otp_expires_at = timezone.now() - timedelta(seconds=1)
        pending.save(update_fields=['otp_expires_at'])
        self.client.force_authenticate(user=user)
        response = self.client.post('/api/auth/verify-otp/', {'email': self.email, 'otp': pending.otp}, format='json')
        self.assertEqual(response.status_code, 400)
        user.refresh_from_db()
        self.assertFalse(user.email_verified)

    def test_existing_verified_account_cannot_be_overwritten(self):
        User.objects.create_user(email=self.email, username='Existing', password='Existing!Password893')
        response = self.register()
        self.assertEqual(response.status_code, 409)
        self.assertTrue(User.objects.get(email=self.email).email_verified)

    def test_verification_field_read_only(self):
        self.register()
        user = User.objects.get(email=self.email)
        serializer = UserSerializer(user, data={'email_verified': True}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        user.refresh_from_db()
        self.assertFalse(user.email_verified)

    def test_unverified_account_blocked_from_payment_endpoints(self):
        self.register()
        user = User.objects.get(email=self.email)
        self.client.force_authenticate(user=user)
        from apps.subscriptions.views import CreateSubscriptionView, CreateStripeCheckoutView, VerifyStripeCheckoutView, RedeemPromoCodeView
        from rest_framework.test import APIRequestFactory, force_authenticate
        for view in (CreateSubscriptionView, CreateStripeCheckoutView, VerifyStripeCheckoutView, RedeemPromoCodeView):
            with self.subTest(view=view.__name__):
                request = APIRequestFactory().post('/', {}, format='json')
                force_authenticate(request, user=user)
                self.assertEqual(view.as_view()(request).status_code, 403)


    def test_unverified_email_owner_can_recover_and_revoke_sessions(self):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode
        self.register()
        user = User.objects.get(email=self.email)
        old_access = self.client.cookies['access_token'].value
        old_refresh = self.client.cookies['refresh_token'].value
        old_otp = PendingRegistration.objects.get(email=self.email).otp
        anonymous = APIClient()
        with patch('apps.accounts.views.email_service') as service:
            response = anonymous.post('/api/auth/password/reset/', {'email': self.email}, format='json')
            self.assertEqual(response.status_code, 200)
            service.send_password_reset_email.assert_called_once()
        payload = {'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
                   'token': default_token_generator.make_token(user),
                   'new_password': 'New-test-only!Password294',
                   'new_password_confirm': 'New-test-only!Password294'}
        response = anonymous.post('/api/auth/password/reset/confirm/', payload, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        user.refresh_from_db()
        self.assertFalse(user.email_verified)
        self.assertTrue(user.check_password(payload['new_password']))
        self.assertFalse(PendingRegistration.objects.get(email=self.email).is_otp_valid(old_otp))
        self.assertEqual(anonymous.post('/api/auth/password/reset/confirm/', payload, format='json').status_code, 400)
        stale = APIClient()
        stale.cookies['access_token'] = old_access
        stale.cookies['refresh_token'] = old_refresh
        self.assertEqual(stale.get('/api/auth/me/').status_code, 401)
        self.assertEqual(stale.post('/api/auth/refresh/', {}, format='json').status_code, 401)

    def test_case_variant_cannot_overwrite_pending_account(self):
        self.register()
        pending = PendingRegistration.objects.get(email=self.email)
        self.payload['email'] = self.email.upper()
        self.payload['defer_verification'] = False
        self.assertEqual(self.register().status_code, 409)
        pending.refresh_from_db()
        self.assertEqual(pending.password_hash, '')
        self.assertEqual(User.objects.filter(email__iexact=self.email).count(), 1)

    def test_refresh_requires_csrf_and_rotates(self):
        self.register()
        strict = APIClient(enforce_csrf_checks=True)
        strict.cookies.update(self.client.cookies)
        response = strict.post('/api/auth/refresh/', {}, format='json')
        self.assertEqual(response.status_code, 403)
        old_refresh = strict.cookies['refresh_token'].value
        csrf = strict.cookies['csrftoken'].value
        response = strict.post('/api/auth/refresh/', {}, format='json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotEqual(response.cookies['refresh_token'].value, old_refresh)
        strict.cookies['refresh_token'] = old_refresh
        self.assertEqual(strict.post('/api/auth/refresh/', {}, format='json', HTTP_X_CSRFTOKEN=csrf).status_code, 401)


    def _link_token(self, user):
        from apps.accounts.views import _verification_url
        from urllib.parse import urlsplit, parse_qs
        pending = PendingRegistration.objects.get(email=user.email)
        return parse_qs(urlsplit(_verification_url(pending, user)).fragment)['token'][0]

    def test_link_requires_session_and_explicit_post_and_is_single_use(self):
        self.register()
        user = User.objects.get(email=self.email)
        token = self._link_token(user)
        url = '/api/auth/verify-email-link/'
        self.assertEqual(APIClient().post(url, {'token': token}, format='json').status_code, 401)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertFalse(User.objects.get(pk=user.pk).email_verified)
        with patch('apps.brevo.services.sync_new_user'):
            response = self.client.post(url, {'token': token}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(User.objects.get(pk=user.pk).email_verified)
        self.assertNotIn('access_token', response.cookies)
        self.assertEqual(self.client.post(url, {'token': token}, format='json').status_code, 400)

    def test_link_rejects_other_account_and_replaced_challenge(self):
        self.register()
        user = User.objects.get(email=self.email)
        token = self._link_token(user)
        other = User.objects.create_user(email='other@example.test', username='Other', password='Other!Password893')
        self.client.force_authenticate(user=other)
        url = '/api/auth/verify-email-link/'
        self.assertEqual(self.client.post(url, {'token': token}, format='json').status_code, 400)
        self.client.force_authenticate(user=user)
        pending = PendingRegistration.objects.get(email=user.email)
        pending.generate_otp()
        pending.save()
        self.assertEqual(self.client.post(url, {'token': token}, format='json').status_code, 400)

    def test_link_expires_after_thirty_minutes(self):
        from time import time
        self.register()
        user = User.objects.get(email=self.email)
        with patch('django.core.signing.time.time', return_value=time()-1801):
            token = self._link_token(user)
        self.assertEqual(self.client.post('/api/auth/verify-email-link/', {'token': token}, format='json').status_code, 400)
        self.assertFalse(User.objects.get(pk=user.pk).email_verified)


@override_settings(FRONTEND_URL='https://staging.example.test')
class AuthenticationSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.password = 'Test-only!Password893'
        self.user = User.objects.create_user(email='security@example.test', username='Owner', password=self.password)

    def test_login_requires_csrf_even_without_an_existing_session(self):
        client = APIClient(enforce_csrf_checks=True)
        payload = {'email': self.user.email.upper(), 'password': self.password}
        self.assertEqual(client.post('/api/auth/login/', payload, format='json').status_code, 403)
        bootstrap = client.get('/api/auth/csrf/')
        self.assertEqual(bootstrap.status_code, 200)
        self.assertEqual(bootstrap['Cache-Control'], 'no-store')
        csrf = client.cookies['csrftoken'].value
        response = client.post('/api/auth/login/', payload, format='json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertTrue(response.cookies['access_token']['httponly'])

    def test_invalid_login_inputs_and_unknown_email(self):
        client = APIClient()
        url = '/api/auth/login/'
        self.assertEqual(client.post(url, {'email': ['bad'], 'password': self.password}, format='json').status_code, 400)
        wrong = client.post(url, {'email': self.user.email, 'password': 'wrong'}, format='json')
        missing = client.post(url, {'email': 'missing@example.test', 'password': 'wrong'}, format='json')
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.data, missing.data)

    def test_reset_fragment_cooldown_and_generic_provider_failure(self):
        from urllib.parse import urlsplit, parse_qs
        client = APIClient()
        url = '/api/auth/password/reset/'
        with patch('apps.accounts.views.email_service') as service:
            service.send_password_reset_email.return_value = {'success': True}
            existing = client.post(url, {'email': self.user.email}, format='json')
            sent_url = service.send_password_reset_email.call_args.kwargs['reset_url']
            self.assertEqual(urlsplit(sent_url).query, '')
            self.assertEqual(urlsplit(sent_url).netloc, 'staging.example.test')
            self.assertIn('token', parse_qs(urlsplit(sent_url).fragment))
            repeat = client.post(url, {'email': self.user.email.upper()}, format='json')
            self.assertEqual(service.send_password_reset_email.call_count, 1)
            unknown = client.post(url, {'email': 'absent@example.test'}, format='json')
            cache.clear()
            service.send_password_reset_email.side_effect = RuntimeError('provider unavailable')
            failure = client.post(url, {'email': self.user.email}, format='json')
        for response in (existing, repeat, unknown, failure):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, existing.data)
            self.assertEqual(response['Cache-Control'], 'no-store')

    def test_expired_reset_rejected_and_stale_cookie_does_not_block_recovery(self):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode
        from django.conf import settings
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3600)
        client = APIClient()
        client.cookies['access_token'] = 'expired-or-malformed'
        with patch.object(default_token_generator, '_now', return_value=timezone.now().replace(tzinfo=None) - timedelta(seconds=3601)):
            expired = default_token_generator.make_token(self.user)
        payload = {'uidb64': urlsafe_base64_encode(force_bytes(self.user.pk)), 'token': expired,
                   'new_password': 'New-test-only!Password294', 'new_password_confirm': 'New-test-only!Password294'}
        url = '/api/auth/password/reset/confirm/'
        self.assertEqual(client.post(url, payload, format='json').status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password))
        payload['token'] = default_token_generator.make_token(self.user)
        self.assertEqual(client.post(url, payload, format='json').status_code, 200)
        self.assertEqual(client.post(url, payload, format='json').status_code, 400)
