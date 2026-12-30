"""Refunds and cancellation are separate durable operations."""
import logging
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import paypal, stripe_client
from .models import Subscription, SubscriptionRefundAttempt

logger = logging.getLogger(__name__)


class CancellationBlocked(Exception):
    pass


def _amount(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('0.01')) or amount > Decimal('99999.99'):
        raise ValueError("Invalid refund amount")
    return amount


def _identity(sub):
    if sub.payment_provider == 'stripe' and sub.stripe_subscription_id:
        return 'stripe', sub.stripe_subscription_id
    if sub.payment_provider == 'paypal' and sub.paypal_subscription_id:
        return 'paypal', sub.paypal_subscription_id
    if sub.payment_provider == 'promo':
        return 'promo', ''
    raise CancellationBlocked("Subscription billing details require support review.")


def _locked_subscription(user_id):
    get_user_model().objects.select_for_update().get(pk=user_id)
    return Subscription.objects.select_for_update().get(user_id=user_id)


def _find_target(sub, provider, provider_id):
    if provider == 'stripe':
        kind, target, cents = stripe_client.refund_target(provider_id)
        return kind, target, _amount(Decimal(cents) / 100)
    result = paypal.get_subscription_transactions(
        provider_id, sub.created_at - timedelta(days=3), timezone.now() + timedelta(hours=1))
    completed = [item for item in result.get('transactions', []) if item.get('status') == 'COMPLETED']
    if len(completed) != 1 or result.get('total_pages', 1) != 1:
        raise ValueError("Expected exactly one completed PayPal transaction")
    payment = completed[0]
    gross = payment.get('amount_with_breakdown', {}).get('gross_amount', {})
    if gross.get('currency_code') != 'USD':
        raise ValueError("Expected USD payment")
    return 'sale', payment.get('id'), _amount(gross.get('value'))


def _reserve(user_id):
    # Commit the claim BEFORE any refund request can leave this process.
    with transaction.atomic():
        sub = _locked_subscription(user_id)
        provider, provider_id = _identity(sub)
        attempt = SubscriptionRefundAttempt.objects.filter(
            provider=provider, provider_subscription_id=provider_id, user_id=user_id).first()
        if attempt or sub.refunded_at or not sub.is_refund_eligible:
            return (provider, provider_id), attempt, False
        if provider == 'promo':
            return (provider, provider_id), None, False
        try:
            kind, target, amount = _find_target(sub, provider, provider_id)
            if not isinstance(target, str) or not target or len(target) > 255:
                raise ValueError("Invalid payment identifier")
        except Exception:
            logger.warning("Unable to identify refund payment for user %s", user_id)
            # Preserve the eligible request for support without inventing a payment amount.
            attempt = SubscriptionRefundAttempt.objects.create(
                user_id=user_id, provider=provider, provider_subscription_id=provider_id,
                target_kind='', target_id='', expected_amount=None, status='needs_review')
            return (provider, provider_id), attempt, False
        attempt = SubscriptionRefundAttempt.objects.create(
            user_id=user_id, provider=provider, provider_subscription_id=provider_id,
            target_kind=kind, target_id=target, expected_amount=amount)
        return (provider, provider_id), attempt, True


def _record_refund(user_id, identity, attempt, may_submit):
    """Read known pending refunds; never resubmit a request with unknown outcome."""
    with transaction.atomic():
        sub = _locked_subscription(user_id)
        if _identity(sub) != identity:
            raise CancellationBlocked("Subscription changed. Please contact support.")
        if sub.refunded_at:
            return True
        if not attempt:
            return True
        attempt = SubscriptionRefundAttempt.objects.select_for_update().get(pk=attempt.pk)
        try:
            if attempt.provider_refund_id:
                result = (stripe_client.retrieve_refund(attempt.provider_refund_id)
                          if attempt.provider == 'stripe'
                          else paypal.retrieve_sale_refund(attempt.provider_refund_id))
            elif may_submit:
                result = (stripe_client.submit_refund(attempt.target_kind, attempt.target_id,
                          int(attempt.expected_amount * 100), attempt.request_key)
                          if attempt.provider == 'stripe'
                          else paypal.refund_sale(attempt.target_id, attempt.expected_amount, attempt.request_key))
            else:
                return False
            refund_id = result.get('id')
            if not isinstance(refund_id, str) or not refund_id or len(refund_id) > 255:
                raise ValueError("Missing refund identifier")
            if attempt.provider_refund_id and refund_id != attempt.provider_refund_id:
                raise ValueError("Refund identifier mismatch")
            attempt.provider_refund_id = refund_id
            if attempt.provider == 'stripe':
                currency = result.get('currency')
                amount = _amount(Decimal(result['amount']) / 100)
                completed = result.get('status') == 'succeeded'
                target_matches = result.get(attempt.target_kind) == attempt.target_id
                pending = result.get('status') in ('pending', 'requires_action')
            else:
                detail = result.get('amount') or {}
                currency = detail.get('currency', '').lower()
                amount = _amount(detail.get('total'))
                completed = result.get('state') == 'completed'
                target_matches = result.get('sale_id') == attempt.target_id
                pending = result.get('state') == 'pending'
            verified = currency == 'usd' and amount == attempt.expected_amount and target_matches
            attempt.status = ('succeeded' if verified and completed else
                              'pending' if verified and pending else 'needs_review')
            attempt.save(update_fields=['provider_refund_id', 'status'])
            if attempt.status != 'succeeded':
                return False
            sub.refunded_at = timezone.now()
            sub.refund_amount = amount
            sub.refund_id = refund_id
            sub.save(update_fields=['refunded_at', 'refund_amount', 'refund_id', 'updated_at'])
            return True
        except Exception:
            # The committed claim remains even on timeout or worker interruption.
            logger.warning("Refund requires reconciliation for user %s (attempt %s)", user_id, attempt.pk)
            attempt.status = 'needs_review'
            attempt.save(update_fields=['provider_refund_id', 'status'])
            return False


def cancel_subscription(user_id, reason):
    identity, attempt, may_submit = _reserve(user_id)
    # A refund that is pending or requires review must not prevent stopping billing.
    # The durable claim remains available to support, and only verified success is
    # recorded on the subscription. Retrying will never resubmit an unknown refund.
    _record_refund(user_id, identity, attempt, may_submit)
    # Any confirmed refund is already committed, even if cancellation fails.
    with transaction.atomic():
        sub = _locked_subscription(user_id)
        if _identity(sub) != identity:
            raise CancellationBlocked("Subscription changed. Please contact support.")
        if sub.status == 'cancelled':
            return sub, False
        if not sub.is_active and sub.status not in ('active', 'suspended', 'expired'):
            raise CancellationBlocked("Subscription is not active.")
        provider, provider_id = identity
        try:
            if provider == 'stripe':
                if stripe_client.retrieve_subscription_status(provider_id) != 'canceled':
                    try:
                        stripe_client.cancel_subscription(provider_id)
                    except Exception:
                        if stripe_client.retrieve_subscription_status(provider_id) != 'canceled':
                            raise
            elif provider == 'paypal':
                if paypal.get_subscription_details(provider_id).get('status') not in ('CANCELLED', 'EXPIRED'):
                    try:
                        paypal.cancel_subscription(provider_id, reason)
                    except Exception:
                        if paypal.get_subscription_details(provider_id).get('status') not in ('CANCELLED', 'EXPIRED'):
                            raise
        except Exception:
            logger.warning("Provider cancellation unconfirmed for user %s", user_id)
            raise CancellationBlocked("Cancellation could not be confirmed. Please retry or contact support.")
        sub.status = 'cancelled'
        sub.cancelled_at = timezone.now()
        sub.save(update_fields=['status', 'cancelled_at', 'updated_at'])
        return sub, True
