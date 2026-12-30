import json
import time
import hmac
import hashlib
from unittest.mock import patch
from types import SimpleNamespace
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from apps.subscriptions.models import Subscription, StripeWebhookEvent, StripeCheckoutAttempt
from apps.subscriptions.checkout import create_or_recover_checkout, CheckoutBlocked
from django.utils import timezone
from datetime import timedelta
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

    def checkout_session(self, session_id, status, payment_status, subscription=None):
        return SimpleNamespace(id=session_id, status=status, payment_status=payment_status,
                               subscription=subscription, url='https://checkout.stripe.com/test',
                               metadata={'user_id': str(self.user.pk)})

    @override_settings(FRONTEND_URL='https://example.test', STRIPE_PRO_MONTHLY_PRICE_ID='price_test')
    @patch('apps.subscriptions.views.create_or_recover_checkout')
    def test_completed_session_returns_recovery_instead_of_closed_checkout_url(self, create):
        create.return_value = self.checkout_session('cs_test_paid', 'complete', 'paid', 'sub_test_1')
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/create-checkout/',
            {'success_url': 'https://example.test/success', 'cancel_url': 'https://example.test/pricing'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'recovery_session_id': 'cs_test_paid'})

    @override_settings(FRONTEND_URL='https://example.test', STRIPE_PRO_MONTHLY_PRICE_ID='price_test')
    @patch('apps.subscriptions.views.create_or_recover_checkout')
    def test_unpaid_completed_session_blocks_another_payment(self, create):
        create.return_value = self.checkout_session('cs_test_pending', 'complete', 'unpaid')
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/create-checkout/',
            {'success_url': 'https://example.test/success', 'cancel_url': 'https://example.test/pricing'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 'payment_pending')
        self.assertNotIn('checkout_url', response.data)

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

    def durable_checkout(self):
        return create_or_recover_checkout(self.user, 'price_test',
            'https://example.test/success', 'https://example.test/pricing')

    def provider_session(self, attempt, status='open', payment_status='unpaid', subscription=None):
        return SimpleNamespace(id=attempt.session_id or 'cs_test_' + str(attempt.request_key),
            status=status, payment_status=payment_status, subscription=subscription,
            url='https://checkout.stripe.com/test',
            metadata={'user_id': str(self.user.pk), 'checkout_attempt': str(attempt.request_key)})

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_durable_checkout_reuses_session_after_old_time_window(self, create, retrieve):
        def create_result(**kwargs):
            attempt = StripeCheckoutAttempt.objects.get(request_key=kwargs['request_key'])
            return self.provider_session(attempt)
        create.side_effect = create_result
        retrieve.side_effect = lambda sid: self.provider_session(StripeCheckoutAttempt.objects.get(session_id=sid))
        first = self.durable_checkout()
        StripeCheckoutAttempt.objects.update(created_at=timezone.now() - timedelta(hours=2))
        second = self.durable_checkout()
        self.assertEqual(first.id, second.id)
        create.assert_called_once()

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_ambiguous_create_retry_reuses_durable_key(self, create, retrieve):
        create.side_effect = RuntimeError('network timeout')
        with self.assertRaises(RuntimeError):
            self.durable_checkout()
        attempt = StripeCheckoutAttempt.objects.get(user=self.user)
        key = attempt.request_key
        self.assertIsNone(attempt.session_id)
        create.side_effect = lambda **kwargs: self.provider_session(attempt)
        retrieve.return_value = self.provider_session(attempt)
        self.durable_checkout()
        self.assertEqual(create.call_args_list[0].kwargs['request_key'], key)
        self.assertEqual(create.call_args_list[1].kwargs['request_key'], key)

    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_ambiguous_old_attempt_fails_closed(self, create):
        attempt = StripeCheckoutAttempt.objects.create(user=self.user)
        StripeCheckoutAttempt.objects.filter(pk=attempt.pk).update(created_at=timezone.now() - timedelta(hours=24))
        with self.assertRaises(CheckoutBlocked):
            self.durable_checkout()
        create.assert_not_called()

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_expired_unpaid_attempt_replaced_and_retained(self, create, retrieve):
        old = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_expired')
        def read(sid):
            attempt = StripeCheckoutAttempt.objects.get(session_id=sid)
            return self.provider_session(attempt, status='expired' if sid == old.session_id else 'open')
        retrieve.side_effect = read
        create.side_effect = lambda **kwargs: self.provider_session(StripeCheckoutAttempt.objects.get(request_key=kwargs['request_key']))
        new = self.durable_checkout()
        old.refresh_from_db()
        self.assertIsNotNone(old.retired_at)
        self.assertNotEqual(new.id, old.session_id)
        self.assertEqual(StripeCheckoutAttempt.objects.filter(retired_at__isnull=True).count(), 1)
        create.assert_called_once()

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_completed_payment_returns_existing_session_without_new_charge(self, create, retrieve):
        old = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_paid')
        retrieve.return_value = self.provider_session(old, 'complete', 'paid', 'sub_test_1')
        self.assertEqual(self.durable_checkout().id, old.session_id)
        create.assert_not_called()

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_cancelled_subscription_requires_provider_confirmation(self, create, retrieve, provider_status):
        old = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_paid')
        Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
            payment_provider='stripe', status='cancelled', stripe_subscription_id='sub_test_1')
        retrieve.side_effect = lambda sid: self.provider_session(
            StripeCheckoutAttempt.objects.get(session_id=sid),
            'complete' if sid == old.session_id else 'open',
            'paid' if sid == old.session_id else 'unpaid',
            'sub_test_1' if sid == old.session_id else None)
        create.side_effect = lambda **kwargs: self.provider_session(StripeCheckoutAttempt.objects.get(request_key=kwargs['request_key']))
        provider_status.return_value = 'active'
        self.assertEqual(self.durable_checkout().id, old.session_id)
        create.assert_not_called()
        provider_status.return_value = 'canceled'
        self.assertNotEqual(self.durable_checkout().id, old.session_id)
        old.refresh_from_db()
        self.assertIsNotNone(old.retired_at)
        create.assert_called_once()

    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    def test_durable_checkout_rejects_mismatched_owner(self, retrieve):
        attempt = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_wrong')
        retrieve.return_value = self.provider_session(attempt)
        retrieve.return_value.metadata['user_id'] = 'wrong'
        with self.assertRaises(CheckoutBlocked):
            self.durable_checkout()

    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_existing_unresolved_subscription_blocks_checkout(self, create):
        Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
            payment_provider='paypal', status='suspended')
        with self.assertRaises(CheckoutBlocked):
            self.durable_checkout()
        create.assert_not_called()

    @patch('apps.subscriptions.views._activate_subscription_from_checkout')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    def test_retired_checkout_cannot_reactivate_via_verify(self, retrieve, activate):
        attempt = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_retired',
                                                        retired_at=timezone.now())
        retrieve.return_value.to_dict.return_value = self.session
        self.client.force_authenticate(user=self.user)
        response = self.client.post('/api/subscriptions/stripe/verify-checkout/', {'session_id': attempt.session_id})
        self.assertEqual(response.status_code, 409)
        activate.assert_not_called()

    @patch('apps.subscriptions.views._activate_subscription_from_checkout')
    def test_retired_checkout_webhook_is_ignored(self, activate):
        StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_retired',
                                            retired_at=timezone.now())
        event = {'id': 'evt_retired', 'object': 'event', 'type': 'checkout.session.completed',
                 'data': {'object': {**self.session, 'id': 'cs_test_retired'}}}
        self.assertEqual(self.send_event(event).status_code, 200)
        activate.assert_not_called()


class RefundSafetyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='refund-test', email='refund@example.test', password='Test-only123!')
        self.sub = Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
            payment_provider='stripe', status='active', stripe_subscription_id='sub_refund')
        self.refund = {'id': 're_test', 'status': 'succeeded', 'amount': 1999,
                       'currency': 'usd', 'payment_intent': 'pi_test'}

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.submit_refund')
    @patch('apps.subscriptions.stripe_client.refund_target', return_value=('payment_intent', 'pi_test', 1999))
    def test_refund_saved_before_failed_cancellation_and_not_repeated(self, target, refund, cancel, provider_status):
        from apps.subscriptions.refunds import cancel_subscription, CancellationBlocked
        refund.return_value = self.refund
        cancel.side_effect = RuntimeError('provider unavailable')
        with self.assertRaises(CancellationBlocked):
            cancel_subscription(self.user.pk, 'test')
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.refund_id, 're_test')
        self.assertEqual(self.sub.status, 'active')
        cancel.side_effect = None
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(refund.call_count, 1)
        self.assertFalse(cancel_subscription(self.user.pk, 'test')[1])
        self.assertEqual(cancel.call_count, 2)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.submit_refund', side_effect=TimeoutError)
    @patch('apps.subscriptions.stripe_client.refund_target', return_value=('payment_intent', 'pi_test', 1999))
    def test_ambiguous_refund_never_resubmits_and_cancellation_completes(self, target, refund, cancel, status):
        from apps.subscriptions.refunds import cancel_subscription
        from apps.subscriptions.models import SubscriptionRefundAttempt
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(sub.refund_status, 'needs_review')
        self.assertFalse(cancel_subscription(self.user.pk, 'test')[1])
        refund.assert_called_once()
        cancel.assert_called_once()
        self.assertEqual(SubscriptionRefundAttempt.objects.get().status, 'needs_review')
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.refunded_at)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.retrieve_refund')
    @patch('apps.subscriptions.stripe_client.submit_refund')
    @patch('apps.subscriptions.stripe_client.refund_target', return_value=('payment_intent', 'pi_test', 1999))
    def test_pending_refund_retrieved_then_confirmed(self, target, refund, retrieve, cancel, provider_status):
        from apps.subscriptions.refunds import cancel_subscription, CancellationBlocked
        refund.return_value = dict(self.refund, status='pending')
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(sub.refund_status, 'pending')
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.refunded_at)
        retrieve.return_value = self.refund
        sub, _ = cancel_subscription(self.user.pk, 'test')
        self.assertEqual(sub.refund_id, 're_test')
        refund.assert_called_once()
        retrieve.assert_called_once_with('re_test')
        cancel.assert_called_once()

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.submit_refund')
    @patch('apps.subscriptions.stripe_client.refund_target', return_value=('payment_intent', 'pi_test', 1999))
    def test_mismatched_refund_amount_not_confirmed(self, target, refund, cancel, status):
        from apps.subscriptions.refunds import cancel_subscription
        refund.return_value = dict(self.refund, amount=100)
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(sub.refund_status, 'needs_review')
        self.assertIsNone(sub.refunded_at)


    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.submit_refund')
    @patch('apps.subscriptions.stripe_client.refund_target', side_effect=RuntimeError('invoice lookup unavailable'))
    def test_target_failure_records_eligible_review_and_stops_billing(self, target, refund, cancel, status):
        from apps.subscriptions.refunds import cancel_subscription
        from apps.subscriptions.models import SubscriptionRefundAttempt
        from apps.subscriptions.serializers import SubscriptionSerializer
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(SubscriptionSerializer(sub).data['refund_status'], 'needs_review')
        attempt = SubscriptionRefundAttempt.objects.get()
        self.assertIsNone(attempt.expected_amount)
        self.assertEqual(attempt.status, 'needs_review')
        refund.assert_not_called()
        cancel.assert_called_once()

    @patch('apps.brevo.services.sync_plan_change')
    @patch('apps.subscriptions.stripe_client.retrieve_subscription_status', return_value='active')
    @patch('apps.subscriptions.stripe_client.cancel_subscription')
    @patch('apps.subscriptions.stripe_client.submit_refund', side_effect=TimeoutError)
    @patch('apps.subscriptions.stripe_client.refund_target', return_value=('payment_intent', 'pi_test', 1999))
    def test_cancel_api_distinguishes_cancellation_from_unconfirmed_refund(self, target, refund, cancel, status, sync):
        client = APIClient()
        client.force_authenticate(user=self.user)
        result = client.post('/api/subscriptions/cancel/', {'reason': 'test'}, format='json')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['status'], 'cancelled')
        self.assertFalse(result.data['refunded'])
        self.assertEqual(result.data['refund_status'], 'needs_review')
        result = client.get('/api/subscriptions/status/')
        self.assertEqual(result.data['refund_status'], 'needs_review')


@override_settings(STRIPE_WEBHOOK_SECRET='whsec_ci_only', STRIPE_PRO_MONTHLY_PRICE_ID='price_test_pro')
class StripeLifecycleTests(TestCase):
    """Signed delivery tests with a current provider snapshot, never live payments."""
    send_event = StripeSafetyTests.send_event

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='stripe-renewal', email='stripe-renewal@example.test', password='Test-only123!')
        self.client = APIClient()
        self.old_start = timezone.now() - timedelta(days=31)
        self.old_end = timezone.now() - timedelta(days=1)
        self.sub = Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
            payment_provider='stripe', status='active', stripe_subscription_id='sub_renewal',
            stripe_customer_id='cus_renewal', current_period_start=self.old_start, current_period_end=self.old_end)
        self.start = int(self.old_end.timestamp())
        self.end = int((timezone.now() + timedelta(days=29)).timestamp())
        self.current = {'id': 'sub_renewal', 'customer': 'cus_renewal', 'status': 'active',
            'items': {'data': [{'id': 'si_pro', 'price': {'id': 'price_test_pro'},
                                'current_period_start': self.start, 'current_period_end': self.end}]},
            'latest_invoice': {'id': 'in_new', 'customer': 'cus_renewal', 'status': 'paid',
                'currency': 'usd', 'amount_paid': 1999,
                'parent': {'subscription_details': {'subscription': 'sub_renewal'}},
                'lines': {'data': [{'parent': {'subscription_item_details': {'subscription_item': 'si_pro'}},
                                    'period': {'start': self.start, 'end': self.end}}]}}}

    def event(self, name, event_type='invoice.payment_succeeded', obj=None):
        if obj is None:
            obj = {'id': 'in_old', 'parent': {'subscription_details': {'subscription': 'sub_renewal'}}}
        return {'id': name, 'object': 'event', 'type': event_type, 'data': {'object': obj}}

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_paid_renewal_updates_billing_period_and_restores_access(self, fetch):
        self.sub.status = 'suspended'
        self.sub.save(update_fields=['status'])
        fetch.return_value = self.current
        event = self.event('evt_paid')
        self.assertEqual(self.send_event(event).status_code, 200)
        self.assertEqual(self.send_event(event).status_code, 200)
        fetch.assert_called_once_with('sub_renewal')
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_paid)
        self.assertEqual(int(self.sub.current_period_end.timestamp()), self.end)
        self.assertEqual(int(self.sub.current_period_start.timestamp()), self.start)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_failed_renewal_suspends_and_old_paid_event_cannot_reactivate(self, fetch):
        self.current['status'] = 'past_due'
        fetch.return_value = self.current
        self.assertEqual(self.send_event(self.event('evt_fail', 'invoice.payment_failed')).status_code, 200)
        self.assertEqual(self.send_event(self.event('evt_late_paid')).status_code, 200)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.status, 'suspended')
        self.assertFalse(self.sub.is_paid)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_late_failure_does_not_undo_recovered_payment(self, fetch):
        fetch.return_value = self.current
        self.assertEqual(self.send_event(self.event('evt_paid')).status_code, 200)
        self.assertEqual(self.send_event(self.event('evt_late_failure', 'invoice.payment_failed')).status_code, 200)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_paid)
        self.assertEqual(int(self.sub.current_period_end.timestamp()), self.end)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_active_status_without_paid_current_invoice_cannot_extend_access(self, fetch):
        self.current['latest_invoice']['status'] = 'open'
        fetch.return_value = self.current
        self.assertEqual(self.send_event(self.event('evt_updated', 'customer.subscription.updated', {'id': 'sub_renewal', 'status': 'active'})).status_code, 200)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_paid)
        self.assertEqual(self.sub.current_period_end, self.old_end)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_old_paid_invoice_cannot_extend_new_period(self, fetch):
        self.current['latest_invoice']['lines']['data'][0]['period']['end'] = self.start
        fetch.return_value = self.current
        self.assertEqual(self.send_event(self.event('evt_old')).status_code, 200)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_paid)
        self.assertEqual(self.sub.current_period_end, self.old_end)

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_cancelled_subscription_never_revived(self, fetch):
        self.sub.status = 'cancelled'
        self.sub.save(update_fields=['status'])
        self.assertEqual(self.send_event(self.event('evt_late')).status_code, 200)
        fetch.assert_not_called()
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.status, 'cancelled')

    @patch('apps.subscriptions.stripe_client.retrieve_subscription_for_lifecycle')
    def test_provider_lookup_failure_retries_and_wrong_customer_does_not_activate(self, fetch):
        event = self.event('evt_retry')
        fetch.side_effect = RuntimeError('temporarily unavailable')
        self.assertEqual(self.send_event(event).status_code, 500)
        self.assertFalse(StripeWebhookEvent.objects.filter(event_id='evt_retry', processed=True).exists())
        fetch.side_effect = None
        self.current['customer'] = 'cus_wrong'
        fetch.return_value = self.current
        self.assertEqual(self.send_event(event).status_code, 500)
        self.current['customer'] = 'cus_renewal'
        self.assertEqual(self.send_event(event).status_code, 200)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_paid)
