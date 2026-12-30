import logging
import hashlib
import time

import stripe
from django.conf import settings

logger = logging.getLogger(__name__)

stripe.api_key = settings.STRIPE_SECRET_KEY
_client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def create_checkout_session(price_id, user, success_url, cancel_url, cancelled_subscription_id=None):
    """Return an open session, or a completed session for safe payment recovery."""
    # Preserve deterministic retries within each window, including replacement
    # attempts. Never return a stale checkout URL from an idempotent response.
    identity = f'{user.pk}:{price_id}:{success_url}:{cancel_url}:{int(time.time()) // 1800}'
    request_key = 'pvc-checkout-' + hashlib.sha256(identity.encode()).hexdigest()
    for _ in range(4):
        created = stripe.checkout.Session.create(
            idempotency_key=request_key,
            mode='subscription',
            payment_method_types=['card'],
            customer_email=user.email,
            line_items=[{'price': price_id, 'quantity': 1}],
            success_url=success_url,
            cancel_url=cancel_url,
            metadata={'user_id': str(user.pk)},
        )
        # Stripe's idempotency cache can return the original creation response
        # even after a session is completed or expired.
        session = retrieve_checkout_session(created.id)
        if str(session.metadata.get('user_id')) != str(user.pk):
            raise ValueError('Checkout session ownership mismatch')
        if session.status == 'open' and session.payment_status == 'unpaid' and session.url:
            return session
        if session.status == 'expired' and session.payment_status == 'unpaid':
            pass  # Safe to replace: Stripe will no longer accept payment.
        elif session.status == 'complete':
            # A paid session may still be awaiting local activation. Do not
            # create another charge unless this exact subscription was cancelled
            # locally AND Stripe independently confirms it is cancelled.
            if not (session.payment_status == 'paid'
                    and cancelled_subscription_id
                    and session.subscription == cancelled_subscription_id
                    and stripe.Subscription.retrieve(cancelled_subscription_id).status == 'canceled'):
                return session
        else:
            raise ValueError('Checkout session has an unexpected status')
        # All competing retries of this same closed session converge on one key.
        request_key = 'pvc-checkout-' + hashlib.sha256(
            f'{request_key}:{session.id}'.encode()
        ).hexdigest()
    raise ValueError('Too many closed checkout sessions')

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
