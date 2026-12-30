"""Apply current provider billing state to an existing, account-owned subscription."""
import logging
from datetime import datetime, timezone as utc_timezone
from decimal import Decimal, InvalidOperation

from dateutil import parser as date_parser
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import paypal, stripe_client
from .models import Subscription

logger = logging.getLogger(__name__)
TERMINAL = ('cancelled', 'expired')


def _locked_subscription(provider, provider_id):
    # Match the same account lock order used by checkout and cancellation.
    field = {'stripe': 'stripe_subscription_id', 'paypal': 'paypal_subscription_id'}[provider]
    filters = {'payment_provider': provider, field: provider_id}
    user_id = Subscription.objects.filter(**filters).values_list('user_id', flat=True).first()
    if user_id is None:
        return None
    get_user_model().objects.select_for_update().get(pk=user_id)
    return Subscription.objects.select_for_update().filter(user_id=user_id, **filters).first()


def _save(sub, state, period=None):
    previous = sub.status
    sub.status = state
    if state == 'cancelled' and not sub.cancelled_at:
        sub.cancelled_at = timezone.now()
    if period:
        sub.current_period_start, sub.current_period_end = period
    sub.save(update_fields=['status', 'cancelled_at', 'current_period_start', 'current_period_end', 'updated_at'])
    if previous != state and (previous == 'active' or state == 'active'):
        # Run only after the database transaction commits. Notification failures
        # must not roll back verified billing data or cause duplicate processing.
        def sync():
            try:
                from apps.brevo.services import sync_plan_change
                sync_plan_change(sub.user, 'Pro' if sub.is_active else 'Free')
            except Exception:
                logger.warning('Plan sync failed after subscription state change')
        transaction.on_commit(sync)


def _stripe_invoice_subscription(invoice):
    return invoice.get('subscription') or ((invoice.get('parent') or {}).get('subscription_details') or {}).get('subscription')


def _stripe_paid_period(current, sub):
    # Both current and older Stripe API field layouts are supported.
    items = (current.get('items') or {}).get('data') or []
    if len(items) != 1 or (current.get('items') or {}).get('has_more'):
        return None
    item = items[0]
    price = item.get('price') or {}
    if not settings.STRIPE_PRO_MONTHLY_PRICE_ID or price.get('id') != settings.STRIPE_PRO_MONTHLY_PRICE_ID:
        return None
    start = item.get('current_period_start', current.get('current_period_start'))
    end = item.get('current_period_end', current.get('current_period_end'))
    if type(start) is not int or type(end) is not int or not 0 < start < end:
        return None
    period = datetime.fromtimestamp(start, tz=utc_timezone.utc), datetime.fromtimestamp(end, tz=utc_timezone.utc)
    if not period[0] <= timezone.now() < period[1]:
        return None
    invoice = current.get('latest_invoice')
    if not isinstance(invoice, dict):
        raise ValueError('Missing expanded Stripe invoice')
    if (_stripe_invoice_subscription(invoice) != sub.stripe_subscription_id
            or invoice.get('customer') != current.get('customer')
            or invoice.get('status') != 'paid' or invoice.get('currency') != 'usd'
            or invoice.get('paid_out_of_band') is True
            or type(invoice.get('amount_paid')) is not int or invoice['amount_paid'] <= 0):
        return None
    lines = invoice.get('lines') or {}
    if lines.get('has_more'):
        return None
    for line in lines.get('data', []):
        parent = (line.get('parent') or {}).get('subscription_item_details') or {}
        line_item = line.get('subscription_item') or parent.get('subscription_item')
        bill_period = line.get('period') or {}
        if item.get('id') and line_item == item['id'] and bill_period.get('start') == start and bill_period.get('end') == end:
            return period
    return None


@transaction.atomic
def sync_stripe_subscription(provider_id):
    sub = _locked_subscription('stripe', provider_id)
    if not sub or sub.status in TERMINAL:
        return
    current = stripe_client.retrieve_subscription_for_lifecycle(provider_id)
    if current.get('id') != provider_id or (sub.stripe_customer_id and current.get('customer') != sub.stripe_customer_id):
        raise ValueError('Stripe subscription identity mismatch')
    state = current.get('status')
    if state in ('canceled', 'incomplete_expired'):
        _save(sub, 'cancelled' if state == 'canceled' else 'expired')
    elif state in ('past_due', 'unpaid', 'paused'):
        _save(sub, 'suspended')
    elif state in ('incomplete', 'trialing'):
        _save(sub, 'pending')
    elif state == 'active':
        period = _stripe_paid_period(current, sub)
        if period and (not sub.current_period_end or period[1] >= sub.current_period_end):
            _save(sub, 'active', period)
        elif not (sub.status == 'active' and sub.current_period_end and sub.current_period_end > timezone.now()):
            # No invoice proves a new paid period. Do not grant or extend access.
            _save(sub, 'suspended')
    else:
        raise ValueError('Unknown Stripe subscription status')


def _paypal_paid_period(current, sub):
    billing = current.get('billing_info') or {}
    last = billing.get('last_payment') or {}
    try:
        if int(billing.get('failed_payments_count', 0)) != 0:
            return None
        outstanding = billing.get('outstanding_balance') or {}
        if outstanding and (outstanding.get('currency_code') != 'USD' or Decimal(str(outstanding.get('value'))) != 0):
            return None
        amount = last.get('amount') or {}
        if amount.get('currency_code') != 'USD' or Decimal(str(amount.get('value'))) != Decimal('19.99'):
            return None
        start = date_parser.isoparse(last['time'])
        end = date_parser.isoparse(billing['next_billing_time'])
        if not start.tzinfo or not end.tzinfo or not start <= timezone.now() < end:
            return None
        # A moved next-billing date is not proof of a newly paid cycle.
        if sub.current_period_end and end > sub.current_period_end and sub.current_period_start and start <= sub.current_period_start:
            return None
        if sub.current_period_end and end < sub.current_period_end:
            return None
        return start, end
    except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError):
        return None


@transaction.atomic
def sync_paypal_subscription(provider_id):
    sub = _locked_subscription('paypal', provider_id)
    if not sub or sub.status in TERMINAL:
        return
    current = paypal.get_subscription_details(provider_id)
    if current.get('id') != provider_id or current.get('custom_id') != str(sub.user_id):
        raise ValueError('PayPal subscription identity mismatch')
    state = current.get('status')
    if state in ('CANCELLED', 'EXPIRED', 'SUSPENDED'):
        _save(sub, {'CANCELLED': 'cancelled', 'EXPIRED': 'expired', 'SUSPENDED': 'suspended'}[state])
    elif state == 'ACTIVE':
        period = _paypal_paid_period(current, sub) if settings.PAYPAL_PRO_MONTHLY_PLAN_ID and current.get('plan_id') == settings.PAYPAL_PRO_MONTHLY_PLAN_ID else None
        if period:
            _save(sub, 'active', period)
        else:
            _save(sub, 'suspended')
    elif state in ('APPROVAL_PENDING', 'APPROVED'):
        _save(sub, 'pending')
    else:
        raise ValueError('Unknown PayPal subscription status')
