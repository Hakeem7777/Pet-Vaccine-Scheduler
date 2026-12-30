import json
import time
import hmac
import hashlib
from unittest.mock import patch
from types import SimpleNamespace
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

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_billing_period', return_value=(None, None))
    @patch('apps.brevo.services.sync_plan_change')
    def test_repeated_checkout_does_not_reactivate_cancelled_subscription(self, sync, billing):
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

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    @patch('apps.subscriptions.stripe_client.time.time', return_value=18000)
    def test_repeated_checkout_uses_same_provider_idempotency_key(self, clock, create, retrieve):
        create.return_value.id = 'cs_test_open'
        retrieve.return_value = self.checkout_session('cs_test_open', 'open', 'unpaid')
        from apps.subscriptions.stripe_client import create_checkout_session
        args = ('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        create_checkout_session(*args)
        create_checkout_session(*args)
        self.assertEqual(create.call_args_list[0].kwargs['idempotency_key'],
                         create.call_args_list[1].kwargs['idempotency_key'])

    def checkout_session(self, session_id, status, payment_status, subscription=None):
        return SimpleNamespace(id=session_id, status=status, payment_status=payment_status,
                               subscription=subscription, url='https://checkout.stripe.com/test',
                               metadata={'user_id': str(self.user.pk)})

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    @patch('apps.subscriptions.stripe_client.time.time', return_value=18000)
    def test_expired_cached_session_is_replaced_with_deterministic_key(self, clock, create, retrieve):
        from apps.subscriptions.stripe_client import create_checkout_session
        expired = self.checkout_session('cs_test_expired', 'expired', 'unpaid')
        fresh = self.checkout_session('cs_test_fresh', 'open', 'unpaid')
        create.side_effect = [expired, fresh, expired, fresh]
        retrieve.side_effect = [expired, fresh, expired, fresh]
        args = ('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        self.assertEqual(create_checkout_session(*args).id, fresh.id)
        self.assertEqual(create_checkout_session(*args).id, fresh.id)
        keys = [c.kwargs['idempotency_key'] for c in create.call_args_list]
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(keys[:2], keys[2:])

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    def test_paid_cached_session_requires_recovery_not_new_charge(self, create, retrieve):
        from apps.subscriptions.stripe_client import create_checkout_session
        paid = self.checkout_session('cs_test_paid', 'complete', 'paid', 'sub_test_1')
        create.return_value = paid
        retrieve.return_value = paid
        result = create_checkout_session('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        self.assertEqual(result.id, paid.id)
        create.assert_called_once()

    @patch('apps.subscriptions.stripe_client.stripe.Subscription.retrieve')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    def test_cancelled_subscription_can_start_new_checkout_only_if_provider_confirms(self, create, retrieve, retrieve_sub):
        from apps.subscriptions.stripe_client import create_checkout_session
        paid = self.checkout_session('cs_test_paid', 'complete', 'paid', 'sub_test_1')
        fresh = self.checkout_session('cs_test_fresh', 'open', 'unpaid')
        args = ('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        create.return_value = paid
        retrieve.return_value = paid
        retrieve_sub.return_value.status = 'active'
        self.assertEqual(create_checkout_session(*args, cancelled_subscription_id='sub_test_1').id, paid.id)
        create.assert_called_once()
        create.reset_mock()
        create.side_effect = [paid, fresh]
        retrieve.side_effect = [paid, fresh]
        retrieve_sub.return_value.status = 'canceled'
        self.assertEqual(create_checkout_session(*args, cancelled_subscription_id='sub_test_1').id, fresh.id)
        self.assertEqual(create.call_count, 2)

    @override_settings(FRONTEND_URL='https://example.test', STRIPE_PRO_MONTHLY_PRICE_ID='price_test')
    @patch('apps.subscriptions.views.stripe_client.create_checkout_session')
    def test_completed_session_returns_recovery_instead_of_closed_checkout_url(self, create):
        create.return_value = self.checkout_session('cs_test_paid', 'complete', 'paid', 'sub_test_1')
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/create-checkout/',
            {'success_url': 'https://example.test/success', 'cancel_url': 'https://example.test/pricing'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'recovery_session_id': 'cs_test_paid'})

    @override_settings(FRONTEND_URL='https://example.test', STRIPE_PRO_MONTHLY_PRICE_ID='price_test')
    @patch('apps.subscriptions.views.stripe_client.create_checkout_session')
    def test_unpaid_completed_session_blocks_another_payment(self, create):
        create.return_value = self.checkout_session('cs_test_pending', 'complete', 'unpaid')
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/create-checkout/',
            {'success_url': 'https://example.test/success', 'cancel_url': 'https://example.test/pricing'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 'payment_pending')
        self.assertNotIn('checkout_url', response.data)

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.stripe.checkout.Session.create')
    def test_mismatched_checkout_owner_is_rejected(self, create, retrieve):
        from apps.subscriptions.stripe_client import create_checkout_session
        session = self.checkout_session('cs_test_other', 'open', 'unpaid')
        session.metadata['user_id'] = 'another-user'
        create.return_value = session
        retrieve.return_value = session
        with self.assertRaises(ValueError):
            create_checkout_session('price_test', self.user, 'https://example.test/success', 'https://example.test/pricing')
        create.assert_called_once()

    @patch('apps.subscriptions.stripe_client.stripe.Subscription.retrieve')
    def test_billing_period_reads_current_item_fields(self, retrieve):
        from apps.subscriptions.stripe_client import retrieve_subscription_billing_period
        retrieve.return_value.to_dict.return_value = {
            'items': {'data': [{'current_period_start': 1800000000, 'current_period_end': 1802500000}]}
        }
        self.assertEqual(retrieve_subscription_billing_period('sub_test_1'), (1800000000, 1802500000))

    @patch('apps.subscriptions.stripe_client.stripe.Subscription.retrieve')
    def test_billing_period_supports_legacy_fields(self, retrieve):
        from apps.subscriptions.stripe_client import retrieve_subscription_billing_period
        retrieve.return_value.to_dict.return_value = {
            'current_period_start': 1800000000, 'current_period_end': 1802500000
        }
        self.assertEqual(retrieve_subscription_billing_period('sub_test_1'), (1800000000, 1802500000))

    @patch('apps.brevo.services.sync_plan_change')
    @patch('apps.subscriptions.stripe_client.retrieve_subscription_billing_period', return_value=(1800000000, 1802500000))
    def test_new_subscription_stores_provider_period(self, billing, sync):
        from datetime import datetime, timezone
        sub, _ = _activate_subscription_from_checkout(self.session)
        self.assertEqual(sub.current_period_start, datetime.fromtimestamp(1800000000, tz=timezone.utc))
        self.assertEqual(sub.current_period_end, datetime.fromtimestamp(1802500000, tz=timezone.utc))

    def test_purchase_revenue_uses_provider_amount_excluding_tax(self):
        from apps.subscriptions.views import _stripe_purchase_details
        self.assertEqual(_stripe_purchase_details({'amount_total': 1549, 'currency': 'usd',
                            'total_details': {'amount_tax': 50, 'amount_shipping': 0}}),
                         {'value': 14.99, 'currency': 'USD', 'tax': 0.5, 'shipping': 0.0})
        self.assertIsNone(_stripe_purchase_details({'currency': 'usd'}))
        self.assertIsNone(_stripe_purchase_details({'amount_total': 1999, 'currency': 'jpy'}))
        self.assertIsNone(_stripe_purchase_details({'amount_total': 1999, 'currency': 'usd',
                                                     'total_details': {'amount_tax': 3000}}))

    @patch('apps.subscriptions.views._activate_subscription_from_checkout')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    def test_verify_checkout_returns_actual_purchase_details(self, retrieve, activate):
        retrieve.return_value.to_dict.return_value = {**self.session, 'amount_total': 1499, 'currency': 'usd'}
        sub = Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
                                          payment_provider='stripe', status='active')
        activate.return_value = (sub, False)
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/verify-checkout/', {'session_id': 'cs_test_paid'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['purchase_details']['value'], 14.99)
        self.assertEqual(response.data['purchase_details']['currency'], 'USD')

    @patch.dict('os.environ', {'RESEND_API_KEY': 'test-only'})
    @patch('apps.email_service.services.EmailService')
    @patch('apps.brevo.services.sync_plan_change')
    @patch('apps.subscriptions.stripe_client.retrieve_subscription_billing_period', return_value=(1800000000, 1802500000))
    def test_confirmation_email_uses_provider_billing_date(self, billing, sync, email_service):
        from datetime import datetime, timezone
        sub, _ = _activate_subscription_from_checkout(self.session)
        kwargs = email_service.return_value.send_subscription_confirmation_email.call_args.kwargs
        self.assertEqual(kwargs['period_end'], datetime.fromtimestamp(1802500000, tz=timezone.utc).strftime('%B %d, %Y'))
        self.assertEqual(kwargs['period_start'], sub.current_period_start.strftime('%B %d, %Y'))
