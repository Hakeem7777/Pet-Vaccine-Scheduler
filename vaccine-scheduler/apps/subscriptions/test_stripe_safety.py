import json
import time
import hmac
import hashlib
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from apps.subscriptions.models import Subscription, StripeWebhookEvent
from apps.subscriptions.views import _activate_subscription_from_checkout

@override_settings(STRIPE_WEBHOOK_SECRET='whsec_ci_only')
class StripeSafetyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='stripe-test', email='stripe@example.test',
            password='StripeTestPassword123!', email_verified=True)
        self.session = {'mode': 'subscription', 'status': 'complete',
                        'payment_status': 'paid', 'metadata': {'user_id': str(self.user.pk)},
                        'subscription': 'sub_test_1', 'customer': 'cus_test_1'}
        self.client = APIClient()

    def test_unpaid_checkout_cannot_activate(self):
        self.session['payment_status'] = 'unpaid'
        self.assertEqual(_activate_subscription_from_checkout(self.session), (None, False))
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    def test_pending_stripe_is_not_paid(self):
        sub = Subscription(user=self.user, plan='pro', billing_cycle='monthly',
                           payment_provider='stripe', status='pending')
        self.assertFalse(sub.is_active)

    @patch('apps.brevo.services.sync_plan_change')
    def test_repeated_checkout_does_not_reactivate_cancelled_subscription(self, sync):
        sub, _ = _activate_subscription_from_checkout(self.session)
        self.assertIsNotNone(sub)
        sub.status = 'cancelled'
        sub.save(update_fields=['status'])
        again, _ = _activate_subscription_from_checkout(self.session)
        self.assertEqual(again.status, 'cancelled')
        self.assertEqual(sync.call_count, 1)

    def send_event(self, event, valid=True):
        payload = json.dumps(event)
        ts = int(time.time())
        sig = hmac.new(b'whsec_ci_only', f'{ts}.{payload}'.encode(), hashlib.sha256).hexdigest()
        return self.client.post('/api/subscriptions/stripe/webhook/', payload,
            content_type='application/json', HTTP_STRIPE_SIGNATURE=f't={ts},v1={sig if valid else "invalid"}')

    def test_invalid_signature_rejected(self):
        event = {'id': 'evt_bad', 'object': 'event', 'type': 'checkout.session.completed', 'data': {'object': self.session}}
        self.assertEqual(self.send_event(event, False).status_code, 400)
        self.assertFalse(StripeWebhookEvent.objects.exists())

    @patch('apps.subscriptions.views.StripeWebhookView._process_event')
    def test_failed_delivery_can_retry_and_success_is_deduplicated(self, process):
        event = {'id': 'evt_retry', 'object': 'event', 'type': 'checkout.session.completed', 'data': {'object': self.session}}
        process.side_effect = RuntimeError('test failure')
        self.assertEqual(self.send_event(event).status_code, 500)
        process.side_effect = None
        self.assertEqual(self.send_event(event).status_code, 200)
        self.assertEqual(self.send_event(event).status_code, 200)
        self.assertEqual(process.call_count, 2)
        self.assertTrue(StripeWebhookEvent.objects.get(event_id='evt_retry').processed)


    def test_staging_gate_only_allows_signed_webhook_path_and_health(self):
        from django.test import RequestFactory
        from django.http import HttpResponse
        from config.staging_middleware import StagingAccessMiddleware
        factory = RequestFactory()
        with patch.dict('os.environ', {'PVC_STAGING_ACCESS_USER': 'test', 'PVC_STAGING_ACCESS_PASSWORD': 'test-only-password-not-a-secret'}):
            gate = StagingAccessMiddleware(lambda request: HttpResponse('reached'))
        path = '/api/subscriptions/stripe/webhook/'
        self.assertEqual(gate(factory.post(path)).status_code, 401)
        self.assertEqual(gate(factory.get(path, HTTP_STRIPE_SIGNATURE='example')).status_code, 401)
        self.assertEqual(gate(factory.post('/api/auth/login/', HTTP_STRIPE_SIGNATURE='example')).status_code, 401)
        self.assertEqual(gate(factory.post(path, HTTP_STRIPE_SIGNATURE='example')).status_code, 200)
        self.assertEqual(gate(factory.get('/api/health/')).status_code, 200)
        with override_settings(STRIPE_WEBHOOK_SECRET=''):
            self.assertEqual(gate(factory.post(path, HTTP_STRIPE_SIGNATURE='example')).status_code, 401)

    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    @patch('apps.subscriptions.stripe_client.time.time', return_value=18000)
    def test_repeated_checkout_uses_same_provider_idempotency_key(self, clock, create):
        from apps.subscriptions.stripe_client import create_checkout_session
        args = ('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        create_checkout_session(*args)
        create_checkout_session(*args)
        self.assertEqual(create.call_args_list[0].kwargs['idempotency_key'],
                         create.call_args_list[1].kwargs['idempotency_key'])
