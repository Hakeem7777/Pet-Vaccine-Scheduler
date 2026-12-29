from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings, RequestFactory
from django.http import HttpResponse
from rest_framework.test import APIClient
from apps.subscriptions.models import Subscription, PayPalWebhookEvent
from config.staging_middleware import StagingAccessMiddleware

@override_settings(PAYPAL_PRO_MONTHLY_PLAN_ID='P-TEST', PAYPAL_MODE='sandbox', PAYPAL_WEBHOOK_ID='test-webhook')
class PayPalSafetyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='paypal-test', email='paypal@example.test', password='Test-only!Password893', email_verified=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.details = {'id': 'I-TEST123', 'status': 'ACTIVE', 'plan_id': 'P-TEST',
                        'custom_id': str(self.user.pk), 'subscriber': {'email_address': self.user.email},
                        'billing_info': {'last_payment': {'time': '2026-12-29T00:00:00Z', 'amount': {'currency_code': 'USD', 'value': '19.99'}}, 'next_billing_time': '2099-01-29T00:00:00Z'}}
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
