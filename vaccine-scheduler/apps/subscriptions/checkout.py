"""Durable Stripe checkout coordination. Never rotate an ambiguous payment key."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import stripe_client
from .models import StripeCheckoutAttempt, Subscription


class CheckoutBlocked(Exception):
    pass


def _lock_eligible_user(user_id):
    user = get_user_model().objects.select_for_update().get(pk=user_id)
    if not user.is_active or not user.email_verified:
        raise CheckoutBlocked('Account is not eligible for checkout.')
    if Subscription.objects.filter(user=user, status__in=('active', 'pending', 'suspended')).exists():
        raise CheckoutBlocked('An existing subscription needs to be resolved before starting another payment.')
    return user


def create_or_recover_checkout(user, price_id, success_url, cancel_url):
    """Reuse one open session per account, even across browser or process restarts."""
    for _ in range(4):
        # Commit the idempotency key BEFORE making any provider request. A crash
        # or ambiguous network failure cannot discard the reservation.
        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
            StripeCheckoutAttempt.objects.get_or_create(user=locked_user, retired_at__isnull=True)

        with transaction.atomic():
            locked_user = _lock_eligible_user(user.pk)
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
