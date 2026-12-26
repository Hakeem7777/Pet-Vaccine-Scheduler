from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIClient

from .models import PendingRegistration
from .permissions import HasVerifiedEmail
from .serializers import UserSerializer
from .throttles import AuthRateThrottle

User = get_user_model()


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
