import logging

import stripe
from django.conf import settings

logger = logging.getLogger(__name__)

stripe.api_key = settings.STRIPE_SECRET_KEY
_client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def create_checkout_session_for_attempt(price_id, user, success_url, cancel_url, request_key):
    """Create or recover one provider session using a durable server-generated key."""
    return stripe.checkout.Session.create(
        idempotency_key=f'pvc-attempt-{request_key}',
        mode='subscription',
        payment_method_types=['card'],
        customer_email=user.email,
        line_items=[{'price': price_id, 'quantity': 1}],
        success_url=success_url,
        cancel_url=cancel_url,
        metadata={'user_id': str(user.pk), 'checkout_attempt': str(request_key)},
    )


def retrieve_subscription_status(subscription_id):
    return stripe.Subscription.retrieve(subscription_id).status


def expire_checkout_session(session_id):
    return stripe.checkout.Session.expire(session_id)


def retrieve_checkout_session(session_id):
    """Retrieve a Stripe Checkout Session by ID."""
    return stripe.checkout.Session.retrieve(session_id)


def retrieve_subscription_billing_period(stripe_subscription_id):
    """Read the provider billing period (new item-level and legacy APIs)."""
    subscription = stripe.Subscription.retrieve(stripe_subscription_id).to_dict()
    start, end = subscription.get('current_period_start'), subscription.get('current_period_end')
    if start is None or end is None:
        items = (subscription.get('items') or {}).get('data') or []
        periods = [(item.get('current_period_start'), item.get('current_period_end')) for item in items]
        periods = [(s, e) for s, e in periods if type(s) is int and type(e) is int and 0 < s < e]
        if periods:
            # Pro Care has one recurring item; earliest ending item is conservative.
            start, end = min(periods, key=lambda period: period[1])
    if type(start) is int and type(end) is int and 0 < start < end:
        return start, end
    return None, None


def cancel_subscription(stripe_subscription_id):
    """Cancel a Stripe subscription."""
    stripe.Subscription.cancel(stripe_subscription_id)
    return True


def refund_subscription(stripe_subscription_id):
    """Refund the latest invoice payment for a Stripe subscription."""
    invoices = stripe.Invoice.list(subscription=stripe_subscription_id, limit=1)
    if not invoices.data:
        raise ValueError("No invoices found for subscription")
    invoice = invoices.data[0]
    # Stripe API 2025-03-31 removed invoice.payment_intent and invoice.charge.
    # Use StripeClient.invoice_payments.list() to get the payment intent.
    invoice_payments = _client.invoice_payments.list(params={
        'invoice': invoice.id,
        'status': 'paid',
    })
    if not invoice_payments.data:
        raise ValueError("No payments found on invoice")
    payment = invoice_payments.data[0].payment
    if payment.type == 'payment_intent':
        refund = _client.refunds.create(params={'payment_intent': payment.payment_intent}, options={'idempotency_key': f'pvc-refund-{payment.payment_intent}'})
    elif payment.type == 'charge':
        refund = _client.refunds.create(params={'charge': payment.charge}, options={'idempotency_key': f'pvc-refund-{payment.charge}'})
    else:
        raise ValueError(f"Unknown payment type: {payment.type}")
    return refund


def construct_webhook_event(payload, sig_header):
    """Verify and construct a Stripe webhook event."""
    return stripe.Webhook.construct_event(
        payload,
        sig_header,
        settings.STRIPE_WEBHOOK_SECRET,
    )
