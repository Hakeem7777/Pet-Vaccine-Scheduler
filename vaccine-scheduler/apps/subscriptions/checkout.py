"""Durable Stripe checkout coordination. Never rotate an ambiguous payment key."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import stripe_client, paypal
from .models import StripeCheckoutAttempt, PayPalCheckoutAttempt, Subscription


class CheckoutBlocked(Exception):
    pass


def _lock_eligible_user(user_id):
    user = get_user_model().objects.select_for_update().get(pk=user_id)
    if not user.is_active or not user.email_verified:
        raise CheckoutBlocked('Account is not eligible for checkout.')
    existing = Subscription.objects.filter(user=user).first()
    if existing and (existing.is_active or (existing.payment_provider in ('stripe', 'paypal') and existing.status in ('active', 'pending', 'suspended'))):
        raise CheckoutBlocked('An existing subscription needs to be resolved before starting another payment.')
    return user


def create_or_recover_checkout(user, price_id, success_url, cancel_url):
    """Reuse one open session per account, even across browser or process restarts."""
    for _ in range(4):
        # Commit the idempotency key BEFORE making any provider request. A crash
        # or ambiguous network failure cannot discard the reservation.
        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
            guard_paypal_checkout(locked_user)
            StripeCheckoutAttempt.objects.get_or_create(user=locked_user, retired_at__isnull=True)

        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
            guard_paypal_checkout(locked_user)
            attempt = StripeCheckoutAttempt.objects.select_for_update().filter(
                user=locked_user, retired_at__isnull=True
            ).first()
            if attempt is None:
                continue

            if not attempt.session_id:
                # Stripe may discard cached keys after 24 hours; never blindly
                # recreate an unresolved request after that window.
                if timezone.now() - attempt.created_at >= timedelta(hours=23):
                    raise CheckoutBlocked('A previous checkout needs reconciliation. Do not pay again; contact support.')
                created = stripe_client.create_checkout_session_for_attempt(
                    price_id=price_id, user=locked_user, success_url=success_url,
                    cancel_url=cancel_url, request_key=attempt.request_key,
                )
                attempt.session_id = created.id
                attempt.save(update_fields=['session_id'])

            session = stripe_client.retrieve_checkout_session(attempt.session_id)
            if (str(session.metadata.get('user_id')) != str(locked_user.pk)
                    or str(session.metadata.get('checkout_attempt')) != str(attempt.request_key)
                    or session.id != attempt.session_id):
                raise CheckoutBlocked('Checkout could not be verified. Contact support.')

            if session.status == 'open' and session.payment_status == 'unpaid' and session.url:
                return session
            if session.status == 'complete':
                cancelled = Subscription.objects.filter(
                    user=locked_user, payment_provider='stripe', status='cancelled',
                    stripe_subscription_id=session.subscription,
                ).exists() if session.subscription else False
                if not (session.payment_status == 'paid' and cancelled
                        and stripe_client.retrieve_subscription_status(session.subscription) == 'canceled'):
                    return session
            elif not (session.status == 'expired' and session.payment_status == 'unpaid'):
                raise CheckoutBlocked('Previous checkout status is unclear. Do not pay again; contact support.')

            # Only an expired unpaid session or independently verified cancelled
            # subscription can be retired. Commit this before allocating a new key.
            attempt.retired_at = timezone.now()
            attempt.save(update_fields=['retired_at'])

    raise CheckoutBlocked('Too many previous checkout attempts. Contact support.')


def _paypal_owned(details, attempt):
    return (details.get('id') == attempt.subscription_id
            and details.get('custom_id') == str(attempt.user_id))


def _paypal_terminal_safe(details, attempt):
    if details.get('status') not in ('CANCELLED', 'EXPIRED'):
        return False
    has_payment = bool((details.get('billing_info') or {}).get('last_payment'))
    locally_closed = Subscription.objects.filter(
        user_id=attempt.user_id, payment_provider='paypal', status__in=('cancelled', 'expired'),
        paypal_subscription_id=attempt.subscription_id,
    ).exists()
    return not has_payment or locally_closed


def guard_paypal_checkout(user):
    """Called while the account row is locked; never cancel a possible paid approval."""
    attempt = PayPalCheckoutAttempt.objects.select_for_update().filter(
        user=user, retired_at__isnull=True
    ).first()
    if not attempt:
        return
    if attempt.subscription_id:
        details = paypal.get_subscription_details(attempt.subscription_id)
        if _paypal_owned(details, attempt) and _paypal_terminal_safe(details, attempt):
            attempt.retired_at = timezone.now()
            attempt.save(update_fields=['retired_at'])
            return
    raise CheckoutBlocked('An existing PayPal checkout needs to be resolved. Resume PayPal or contact support before paying by card.')


def guard_stripe_checkout(user, expire_open=False):
    """Retire only provider-confirmed nonpayable Stripe sessions."""
    attempt = StripeCheckoutAttempt.objects.select_for_update().filter(
        user=user, retired_at__isnull=True
    ).first()
    if not attempt:
        return
    if not attempt.session_id:
        raise CheckoutBlocked('An existing card checkout needs reconciliation. Contact support before paying again.')
    session = stripe_client.retrieve_checkout_session(attempt.session_id)
    if (session.id != attempt.session_id or str(session.metadata.get('user_id')) != str(user.pk)
            or str(session.metadata.get('checkout_attempt')) != str(attempt.request_key)):
        raise CheckoutBlocked('Previous card checkout could not be verified.')
    if expire_open and session.status == 'open' and session.payment_status == 'unpaid':
        # Stripe performs expiration atomically with respect to payment. If the
        # provider rejects expiry or status is unclear, do not open PayPal.
        stripe_client.expire_checkout_session(attempt.session_id)
        session = stripe_client.retrieve_checkout_session(attempt.session_id)
    safe = session.id == attempt.session_id and session.status == 'expired' and session.payment_status == 'unpaid'
    if not safe and session.status == 'complete' and session.payment_status == 'paid' and session.subscription:
        safe = (Subscription.objects.filter(user=user, payment_provider='stripe', status='cancelled',
                    stripe_subscription_id=session.subscription).exists()
                and stripe_client.retrieve_subscription_status(session.subscription) == 'canceled')
    if not safe:
        raise CheckoutBlocked('An existing card checkout needs to be resolved. Do not pay again; contact support.')
    attempt.retired_at = timezone.now()
    attempt.save(update_fields=['retired_at'])


def create_or_recover_paypal_checkout(user, plan_id, return_url, cancel_url):
    for _ in range(4):
        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
            guard_stripe_checkout(locked_user, expire_open=True)
            PayPalCheckoutAttempt.objects.get_or_create(user=locked_user, retired_at__isnull=True)

        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
            guard_stripe_checkout(locked_user, expire_open=True)
            attempt = PayPalCheckoutAttempt.objects.select_for_update().filter(
                user=locked_user, retired_at__isnull=True
            ).first()
            if attempt is None:
                continue
            if not attempt.subscription_id:
                # Do not assume that PayPal retains request IDs indefinitely.
                if timezone.now() - attempt.created_at >= timedelta(hours=1):
                    raise CheckoutBlocked('An older PayPal checkout needs reconciliation. Contact support.')
                created = paypal.create_subscription_for_attempt(
                    plan_id=plan_id, user=locked_user, return_url=return_url,
                    cancel_url=cancel_url, request_key=attempt.request_key,
                )
                provider_id = created.get('id')
                if not isinstance(provider_id, str) or not provider_id.startswith('I-') or not provider_id[2:].isalnum():
                    raise CheckoutBlocked('PayPal returned an invalid subscription identifier.')
                attempt.subscription_id = provider_id
                attempt.approval_url = paypal.approval_url_from_subscription(created)
                attempt.save(update_fields=['subscription_id', 'approval_url'])

            details = paypal.get_subscription_details(attempt.subscription_id)
            if not _paypal_owned(details, attempt) or details.get('plan_id') != plan_id:
                raise CheckoutBlocked('PayPal subscription ownership or plan could not be verified.')
            state = details.get('status')
            if state == 'APPROVAL_PENDING':
                approval = paypal.approval_url_from_subscription(details) or paypal.validated_approval_url(attempt.approval_url)
                if approval:
                    return {'subscription_id': attempt.subscription_id, 'checkout_url': approval}
                raise CheckoutBlocked('PayPal approval link is unavailable. Contact support.')
            if state in ('APPROVED', 'ACTIVE'):
                return {'recovery_subscription_id': attempt.subscription_id}
            if not _paypal_terminal_safe(details, attempt):
                raise CheckoutBlocked('An existing PayPal subscription needs reconciliation. Contact support.')
            attempt.retired_at = timezone.now()
            attempt.save(update_fields=['retired_at'])
    raise CheckoutBlocked('Too many previous PayPal attempts. Contact support.')
