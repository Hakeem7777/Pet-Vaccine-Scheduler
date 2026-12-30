from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings, RequestFactory
from django.http import HttpResponse
from rest_framework.test import APIClient
from apps.subscriptions.models import Subscription, PayPalWebhookEvent, PayPalCheckoutAttempt, StripeCheckoutAttempt
from apps.subscriptions.checkout import create_or_recover_paypal_checkout, create_or_recover_checkout, CheckoutBlocked
from types import SimpleNamespace
from datetime import timedelta
from django.utils import timezone
from config.staging_middleware import StagingAccessMiddleware

@override_settings(PAYPAL_PRO_MONTHLY_PLAN_ID='P-TEST', PAYPAL_MODE='sandbox', PAYPAL_WEBHOOK_ID='test-webhook')
class PayPalSafetyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='paypal-test', email='paypal@example.test', password='Test-only!Password893', email_verified=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.details = {'id': 'I-TEST123', 'status': 'ACTIVE', 'plan_id': 'P-TEST',
                        'custom_id': str(self.user.pk), 'subscriber': {'email_address': self.user.email},
                        'billing_info': {'last_payment': {'time': (timezone.now() - timedelta(minutes=1)).isoformat(), 'amount': {'currency_code': 'USD', 'value': '19.99'}}, 'next_billing_time': (timezone.now() + timedelta(days=30)).isoformat()}}
        self.attempt = PayPalCheckoutAttempt.objects.create(user=self.user, subscription_id='I-TEST123', approval_url='https://www.sandbox.paypal.com/webapps/billing/subscriptions?ba_token=test')
        self.event = {'id': 'WH-TEST', 'event_type': 'PAYMENT.SALE.COMPLETED',
                      'resource': {'id': 'SALE-TEST', 'billing_agreement_id': 'I-TEST123'}}

    def activate(self):
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details), patch('apps.brevo.services.sync_plan_change'):
            return self.client.post('/api/subscriptions/create/', {'subscription_id': 'I-TEST123'}, format='json')

    def test_unpaid_or_approved_subscription_rejected(self):
        self.details['status'] = 'APPROVED'
        self.assertEqual(self.activate().status_code, 409)
        self.details['status'] = 'ACTIVE'
        self.details['billing_info'].pop('last_payment')
        self.assertEqual(self.activate().status_code, 409)
        self.assertFalse(Subscription.objects.exists())

    def test_wrong_account_or_plan_rejected(self):
        self.details['custom_id'] = 'wrong'
        self.assertEqual(self.activate().status_code, 403)
        self.details['custom_id'] = str(self.user.pk)
        self.details['plan_id'] = 'P-WRONG'
        self.assertEqual(self.activate().status_code, 403)

    def test_wrong_amount_rejected(self):
        self.details['billing_info']['last_payment']['amount']['value'] = '1.00'
        self.assertEqual(self.activate().status_code, 409)

    def test_paid_activation_is_idempotent(self):
        self.assertEqual(self.activate().status_code, 201)
        sub = Subscription.objects.get(user=self.user)
        self.assertTrue(sub.is_active)
        self.assertEqual(self.activate().status_code, 200)
        self.assertEqual(Subscription.objects.get(user=self.user).created_at, sub.created_at)

    def test_pending_paypal_not_paid(self):
        self.assertFalse(Subscription(payment_provider='paypal', status='pending').is_paid)

    def send_event(self):
        return self.client.post('/api/subscriptions/webhook/', self.event, format='json')

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=False)
    def test_invalid_webhook_rejected(self, verify):
        self.assertEqual(self.send_event().status_code, 403)
        self.assertFalse(PayPalWebhookEvent.objects.exists())

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_retry_and_duplicate_delivery(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        with patch('apps.subscriptions.views.paypal.get_subscription_details', side_effect=RuntimeError('temporary failure')):
            self.assertEqual(self.send_event().status_code, 500)
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details) as fetch:
            self.assertEqual(self.send_event().status_code, 200)
            self.assertEqual(self.send_event().status_code, 200)
            self.assertEqual(fetch.call_count, 1)
        self.assertTrue(PayPalWebhookEvent.objects.get(event_id='WH-TEST').processed)

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_failed_recurring_payment_restricts_access(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        self.event['event_type'] = 'BILLING.SUBSCRIPTION.PAYMENT.FAILED'
        self.event['resource'] = {'id': 'I-TEST123'}
        self.details['billing_info']['failed_payments_count'] = 1
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details):
            self.assertEqual(self.send_event().status_code, 200)
        self.assertFalse(Subscription.objects.get(user=self.user).is_paid)

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_paid_renewal_and_delayed_failure_use_current_paypal_state(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        sub = Subscription.objects.get(user=self.user)
        sub.status = 'suspended'
        sub.current_period_start = timezone.now() - timedelta(days=31)
        sub.current_period_end = timezone.now() - timedelta(days=1)
        sub.save(update_fields=['status', 'current_period_start', 'current_period_end'])
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details):
            self.assertEqual(self.send_event().status_code, 200)
            self.event['id'] = 'WH-LATE'
            self.event['event_type'] = 'BILLING.SUBSCRIPTION.PAYMENT.FAILED'
            self.event['resource'] = {'id': 'I-TEST123'}
            self.assertEqual(self.send_event().status_code, 200)
        sub.refresh_from_db()
        self.assertTrue(sub.is_paid)
        from dateutil.parser import isoparse
        self.assertEqual(sub.current_period_end, isoparse(self.details['billing_info']['next_billing_time']))

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_unpaid_balance_blocks_access_even_when_paypal_is_active(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        self.details['billing_info']['outstanding_balance'] = {'currency_code': 'USD', 'value': '19.99'}
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details):
            self.assertEqual(self.send_event().status_code, 200)
        self.assertFalse(Subscription.objects.get(user=self.user).is_paid)

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_advanced_billing_date_without_new_payment_does_not_extend_access(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        sub = Subscription.objects.get(user=self.user)
        old_end = sub.current_period_end
        self.details['billing_info']['next_billing_time'] = (old_end + timedelta(days=30)).isoformat()
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details):
            self.assertEqual(self.send_event().status_code, 200)
        sub.refresh_from_db()
        self.assertFalse(sub.is_paid)
        self.assertEqual(sub.current_period_end, old_end)

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_wrong_account_webhook_does_not_change_membership(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        self.details['custom_id'] = 'not-the-owner'
        with patch('apps.subscriptions.views.paypal.get_subscription_details', return_value=self.details):
            self.assertEqual(self.send_event().status_code, 500)
        self.assertFalse(PayPalWebhookEvent.objects.filter(event_id='WH-TEST', processed=True).exists())
        self.assertTrue(Subscription.objects.get(user=self.user).is_paid)

    @patch('apps.subscriptions.views.paypal.verify_webhook_signature', return_value=True)
    def test_cancelled_subscription_ignores_late_paid_event(self, verify):
        self.assertEqual(self.activate().status_code, 201)
        Subscription.objects.filter(user=self.user).update(status='cancelled')
        with patch('apps.subscriptions.views.paypal.get_subscription_details') as fetch:
            self.assertEqual(self.send_event().status_code, 200)
            fetch.assert_not_called()
        self.assertEqual(Subscription.objects.get(user=self.user).status, 'cancelled')

    def test_staging_gate_restricts_paypal_exception(self):
        factory = RequestFactory()
        with patch.dict('os.environ', {'PVC_STAGING_ACCESS_USER': 'test', 'PVC_STAGING_ACCESS_PASSWORD': 'test-password-not-a-secret'}):
            gate = StagingAccessMiddleware(lambda request: HttpResponse('reached'))
        headers = {f'HTTP_PAYPAL_{name}': 'example' for name in ('AUTH_ALGO','CERT_URL','TRANSMISSION_ID','TRANSMISSION_SIG','TRANSMISSION_TIME')}
        path = '/api/subscriptions/webhook/'
        self.assertEqual(gate(factory.post(path)).status_code, 401)
        self.assertEqual(gate(factory.post(path, **headers)).status_code, 200)
        self.assertEqual(gate(factory.get(path, **headers)).status_code, 401)
        self.assertEqual(gate(factory.post('/api/auth/login/', **headers)).status_code, 401)

    def paypal_checkout(self):
        return create_or_recover_paypal_checkout(self.user, 'P-TEST',
            'https://example.test/pricing?paypal_return=1', 'https://example.test/pricing?paypal_cancelled=1')

    @patch('apps.subscriptions.paypal.get_subscription_details')
    @patch('apps.subscriptions.paypal.create_subscription_for_attempt')
    def test_paypal_approval_reuses_existing_backend_attempt(self, create, details):
        self.details['status'] = 'APPROVAL_PENDING'
        details.return_value = self.details
        result = self.paypal_checkout()
        self.assertEqual(result['subscription_id'], 'I-TEST123')
        self.assertEqual(result['checkout_url'], self.attempt.approval_url)
        self.assertEqual(self.paypal_checkout(), result)
        create.assert_not_called()

    @patch('apps.subscriptions.paypal.get_subscription_details')
    @patch('apps.subscriptions.stripe_client.create_checkout_session_for_attempt')
    def test_open_paypal_blocks_card_checkout(self, stripe_create, get_details):
        self.details['status'] = 'APPROVAL_PENDING'
        get_details.return_value = self.details
        with self.assertRaises(CheckoutBlocked):
            create_or_recover_checkout(self.user, 'price_test', 'https://example.test/success', 'https://example.test/pricing')
        stripe_create.assert_not_called()
        self.assertFalse(StripeCheckoutAttempt.objects.exists())

    @patch('apps.subscriptions.paypal.create_subscription_for_attempt')
    def test_unknown_card_attempt_blocks_paypal(self, create):
        self.attempt.delete()
        StripeCheckoutAttempt.objects.create(user=self.user)
        with self.assertRaises(CheckoutBlocked):
            self.paypal_checkout()
        create.assert_not_called()

    @patch('apps.subscriptions.paypal.get_subscription_details')
    @patch('apps.subscriptions.paypal.create_subscription_for_attempt')
    @patch('apps.subscriptions.stripe_client.expire_checkout_session')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    def test_switch_to_paypal_expires_unpaid_card_before_creating(self, stripe_get, expire, create, details):
        self.attempt.delete()
        attempt = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_open')
        metadata = {'user_id': str(self.user.pk), 'checkout_attempt': str(attempt.request_key)}
        stripe_get.side_effect = [
            SimpleNamespace(id=attempt.session_id, status='open', payment_status='unpaid', metadata=metadata),
            SimpleNamespace(id=attempt.session_id, status='expired', payment_status='unpaid', metadata=metadata),
        ]
        self.details['status'] = 'APPROVAL_PENDING'
        self.details['links'] = [{'rel': 'approve', 'href': 'https://www.sandbox.paypal.com/approve'}]
        def create_result(**kwargs):
            attempt.refresh_from_db()
            self.assertIsNotNone(attempt.retired_at)
            expire.assert_called_once_with(attempt.session_id)
            return self.details
        create.side_effect = create_result
        details.return_value = self.details
        self.assertEqual(self.paypal_checkout()['subscription_id'], 'I-TEST123')
        create.assert_called_once()

    @patch('apps.subscriptions.paypal.create_subscription_for_attempt')
    @patch('apps.subscriptions.stripe_client.retrieve_checkout_session')
    def test_already_paid_card_blocks_paypal(self, stripe_get, create):
        self.attempt.delete()
        attempt = StripeCheckoutAttempt.objects.create(user=self.user, session_id='cs_test_paid')
        stripe_get.return_value = SimpleNamespace(id=attempt.session_id, status='complete',
            payment_status='paid', subscription='sub_test', metadata={'user_id': str(self.user.pk), 'checkout_attempt': str(attempt.request_key)})
        with self.assertRaises(CheckoutBlocked):
            self.paypal_checkout()
        create.assert_not_called()

    @patch('apps.subscriptions.paypal.get_subscription_details')
    @patch('apps.subscriptions.paypal.create_subscription_for_attempt')
    def test_ambiguous_paypal_creation_reuses_saved_key(self, create, details):
        self.attempt.delete()
        create.side_effect = RuntimeError('timeout')
        with self.assertRaises(RuntimeError):
            self.paypal_checkout()
        attempt = PayPalCheckoutAttempt.objects.get(user=self.user)
        self.details['status'] = 'APPROVAL_PENDING'
        self.details['links'] = [{'rel': 'approve', 'href': 'https://www.sandbox.paypal.com/approve'}]
        create.side_effect = None
        create.return_value = self.details
        details.return_value = self.details
        self.paypal_checkout()
        self.assertEqual(create.call_args_list[0].kwargs['request_key'], attempt.request_key)
        self.assertEqual(create.call_args_list[1].kwargs['request_key'], attempt.request_key)

    def test_paypal_activation_requires_owned_attempt(self):
        self.attempt.delete()
        self.assertEqual(self.activate().status_code, 403)

    def test_payer_email_can_differ_from_verified_account(self):
        self.details['subscriber']['email_address'] = 'other-funding@example.test'
        self.assertEqual(self.activate().status_code, 201)

    def test_current_paypal_checkout_is_account_scoped(self):
        response = self.client.get('/api/subscriptions/paypal/current-checkout/')
        self.assertEqual(response.data['subscription_id'], 'I-TEST123')
        other = get_user_model().objects.create_user(username='other-paypal', email='other-paypal@example.test',
                                                     password='Test-only!Password893', email_verified=True)
        self.client.force_authenticate(user=other)
        self.assertEqual(self.client.get('/api/subscriptions/paypal/current-checkout/').status_code, 404)

    def test_approval_url_requires_exact_paypal_host_and_environment(self):
        from apps.subscriptions.paypal import validated_approval_url
        self.assertTrue(validated_approval_url('https://www.sandbox.paypal.com/approve'))
        self.assertFalse(validated_approval_url('https://www.paypal.com/approve'))
        self.assertFalse(validated_approval_url('https://www.sandbox.paypal.com.evil.test/approve'))
        self.assertFalse(validated_approval_url('https://www.sandbox.paypal.com@evil.test/approve'))


class PayPalRefundSafetyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='paypal-refund', email='paypal-refund@example.test', password='Test-only123!')
        self.sub = Subscription.objects.create(user=self.user, plan='pro', billing_cycle='monthly',
            payment_provider='paypal', status='active', paypal_subscription_id='I-REFUND')
        self.transactions = {'transactions': [{'id': 'SALE-TEST', 'status': 'COMPLETED',
            'amount_with_breakdown': {'gross_amount': {'value': '19.99', 'currency_code': 'USD'}}}]}

    @patch('apps.subscriptions.paypal.get_subscription_details', return_value={'status': 'ACTIVE'})
    @patch('apps.subscriptions.paypal.cancel_subscription')
    @patch('apps.subscriptions.paypal.refund_capture')
    @patch('apps.subscriptions.paypal.refund_sale', side_effect=TimeoutError)
    @patch('apps.subscriptions.paypal.get_subscription_transactions')
    def test_timeout_never_falls_back_to_capture_or_second_sale(self, transactions, sale, capture, cancel, details):
        from apps.subscriptions.refunds import cancel_subscription
        transactions.return_value = self.transactions
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(sub.refund_status, 'needs_review')
        self.assertFalse(cancel_subscription(self.user.pk, 'test')[1])
        sale.assert_called_once()
        capture.assert_not_called()
        cancel.assert_called_once()
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.refunded_at)

    @patch('apps.subscriptions.paypal.get_subscription_details', return_value={'status': 'ACTIVE'})
    @patch('apps.subscriptions.paypal.cancel_subscription')
    @patch('apps.subscriptions.paypal.refund_sale')
    @patch('apps.subscriptions.paypal.get_subscription_transactions')
    def test_confirmed_sale_refund_survives_cancel_failure(self, transactions, sale, cancel, details):
        from apps.subscriptions.refunds import cancel_subscription, CancellationBlocked
        transactions.return_value = self.transactions
        sale.return_value = {'id': 'REFUND-TEST', 'state': 'completed', 'sale_id': 'SALE-TEST',
                             'amount': {'total': '19.99', 'currency': 'USD'}}
        cancel.side_effect = RuntimeError('unavailable')
        with self.assertRaises(CancellationBlocked):
            cancel_subscription(self.user.pk, 'test')
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.refund_id, 'REFUND-TEST')
        cancel.side_effect = None
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        sale.assert_called_once()

    @patch('apps.subscriptions.paypal.get_subscription_details', return_value={'status': 'ACTIVE'})
    @patch('apps.subscriptions.paypal.cancel_subscription')
    @patch('apps.subscriptions.paypal.refund_sale')
    @patch('apps.subscriptions.paypal.get_subscription_transactions')
    def test_missing_amount_does_not_trigger_refund_but_stops_billing(self, transactions, sale, cancel, details):
        from apps.subscriptions.refunds import cancel_subscription
        from apps.subscriptions.models import SubscriptionRefundAttempt
        transactions.return_value = {'transactions': [{'id': 'SALE-TEST', 'status': 'COMPLETED'}]}
        sub, changed = cancel_subscription(self.user.pk, 'test')
        self.assertTrue(changed)
        self.assertEqual(sub.status, 'cancelled')
        self.assertEqual(sub.refund_status, 'needs_review')
        self.assertIsNone(SubscriptionRefundAttempt.objects.get().expected_amount)
        sale.assert_not_called()
        cancel.assert_called_once()
