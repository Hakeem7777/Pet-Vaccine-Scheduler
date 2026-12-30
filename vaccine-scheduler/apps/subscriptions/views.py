import logging
import json
import os

from datetime import datetime, timedelta, timezone as datetime_timezone

from dateutil import parser as date_parser
from django.conf import settings
from django.db import models, transaction
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from apps.accounts.permissions import HasVerifiedEmail
from rest_framework.response import Response
from rest_framework.views import APIView

from django.contrib.auth import get_user_model
from .models import Subscription, PayPalWebhookEvent, StripeWebhookEvent, PromoCode, PromoCodeRedemption, StripeCheckoutAttempt, PayPalCheckoutAttempt
from .checkout import create_or_recover_checkout, create_or_recover_paypal_checkout, CheckoutBlocked, guard_stripe_checkout, guard_paypal_checkout
from .serializers import (
    SubscriptionSerializer,
    CreateSubscriptionSerializer,
    CreateStripeCheckoutSerializer,
    RedeemPromoCodeSerializer,
)
from . import paypal
from . import stripe_client

logger = logging.getLogger(__name__)


def _stripe_billing_period(stripe_sub_id):
    try:
        start, end = stripe_client.retrieve_subscription_billing_period(stripe_sub_id)
        if start is not None and end is not None:
            return (datetime.fromtimestamp(start, tz=datetime_timezone.utc),
                    datetime.fromtimestamp(end, tz=datetime_timezone.utc))
    except Exception:
        logger.warning("Could not retrieve Stripe subscription billing period")
    return None, None


def _stripe_purchase_details(session):
    """GA4 revenue for the verified USD Checkout payment, excluding tax/shipping."""
    total = session.get('amount_total')
    details = session.get('total_details') or {}
    if session.get('currency') != 'usd' or type(total) is not int or total < 0:
        return None
    tax = details.get('amount_tax', 0)
    shipping = details.get('amount_shipping', 0)
    if any(type(n) is not int or n < 0 for n in (tax, shipping)) or tax + shipping > total:
        return None
    return {'value': (total - tax - shipping) / 100, 'currency': 'USD',
            'tax': tax / 100, 'shipping': shipping / 100}


@transaction.atomic
def _activate_subscription_from_checkout(session):
    """
    Create or update a Subscription from a completed Stripe checkout session.

    Shared by StripeWebhookView._handle_checkout_completed and
    VerifyStripeCheckoutView. Idempotent via update_or_create.

    Returns (subscription, created) or (None, False) if data is invalid.
    """
    user_id = session.get('metadata', {}).get('user_id')
    stripe_sub_id = session.get('subscription')
    stripe_customer_id = session.get('customer')

    if (session.get('mode') != 'subscription' or session.get('status') != 'complete'
            or session.get('payment_status') != 'paid' or not user_id or not stripe_sub_id):
        return None, False

    User = get_user_model()
    try:
        user = User.objects.select_for_update().get(pk=user_id, email_verified=True, is_active=True)
    except User.DoesNotExist:
        logger.warning("Stripe checkout: user %s not found", user_id)
        return None, False

    existing = Subscription.objects.filter(user=user).first()
    if PayPalCheckoutAttempt.objects.filter(user=user, retired_at__isnull=True).exists():
        # Unexpected legacy or stale cross-provider payment: do not overwrite membership.
        return None, False
    # A repeated checkout callback must never reactivate a cancelled subscription
    # or reset its refund window.
    if existing and existing.stripe_subscription_id == stripe_sub_id:
        if existing.status == 'active' and existing.current_period_end is None:
            start, end = _stripe_billing_period(stripe_sub_id)
            if start and end:
                existing.current_period_start = start
                existing.current_period_end = end
                existing.save(update_fields=['current_period_start', 'current_period_end', 'updated_at'])
        return existing, False
    if existing and existing.is_active:
        return None, False
    period_start, period_end = _stripe_billing_period(stripe_sub_id)
    sub, created = Subscription.objects.update_or_create(
        user=user,
        defaults={
            'plan': 'pro',
            'billing_cycle': 'monthly',
            'status': 'active',
            'payment_provider': 'stripe',
            'stripe_subscription_id': stripe_sub_id,
            'stripe_customer_id': stripe_customer_id,
            'paypal_subscription_id': None,
            'paypal_order_id': None,
            'current_period_start': period_start or timezone.now(),
            'current_period_end': period_end,
            'cancelled_at': None,
            'refunded_at': None,
            'refund_amount': None,
            'refund_id': None,
        },
    )

    if not created:
        Subscription.objects.filter(pk=sub.pk).update(created_at=timezone.now())
        sub.refresh_from_db()

    # Send admin notification
    try:
        if os.environ.get('RESEND_API_KEY'):
            from apps.email_service.services import EmailService
            EmailService().send_subscription_notification(
                user_email=user.email,
                username=user.username,
                plan='Pro Care',
                paypal_subscription_id=f'stripe:{stripe_sub_id}',
            )
    except Exception:
        logger.warning("Failed to send Stripe subscription admin notification for user %s", user.email)

    # Send user confirmation email
    try:
        if os.environ.get('RESEND_API_KEY'):
            from apps.email_service.services import EmailService
            EmailService().send_subscription_confirmation_email(
                to_email=user.email,
                username=user.username,
                plan='Pro Care',
                price='$19.99',
                billing_cycle='monthly',
                period_start=sub.current_period_start.strftime("%B %d, %Y"),
                period_end=sub.current_period_end.strftime("%B %d, %Y") if sub.current_period_end else None,
                is_promo=False,
            )
    except Exception:
        logger.warning("Failed to send subscription confirmation email to %s", user.email)

    # Sync plan change to Brevo (non-blocking)
    from apps.brevo.services import sync_plan_change
    sync_plan_change(user, "Pro")

    return sub, created


class SubscriptionPlansView(APIView):
    """Return available subscription plans with PayPal plan IDs and prices."""
    permission_classes = [AllowAny]

    def get(self, request):
        plans = {
            'free': {
                'name': 'Free',
                'price': '0',
                'billing': 'forever',
                'features': [
                    'Generate 1 personalized vaccine schedule',
                    'On-screen timeline view',
                    'Core & lifestyle vaccine recommendations',
                    'Plain-language explanations',
                ],
                'limitations': [
                    'No exports (PDF, calendar, or email)',
                    'No reminders',
                ],
            },
            'pro': {
                'name': 'Pro Care Plan',
                'price': '19.99',
                'billing': 'month',
                'features': [
                    'Everything in Free',
                    'Printable PDF vaccine schedule',
                    'Add to Google, Apple & Outlook calendars',
                    'Email delivery of your plan',
                    'Unlimited re-downloads',
                    'Multi-pet dashboard',
                    'Automated email reminders',
                    'Vaccine history storage',
                    'Schedule regeneration',
                    'Priority updates when guidelines change',
                    'AI-powered vaccine assistant',
                ],
                'paypal_plan_id': getattr(settings, 'PAYPAL_PRO_MONTHLY_PLAN_ID', ''),
                'stripe_price_id': getattr(settings, 'STRIPE_PRO_MONTHLY_PRICE_ID', ''),
            },
        }
        return Response(plans)


class SubscriptionStatusView(APIView):
    """Get current user's subscription status."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            sub = request.user.subscription
            serializer = SubscriptionSerializer(sub)
            return Response(serializer.data)
        except Subscription.DoesNotExist:
            return Response(None)


def _paypal_has_confirmed_payment(data):
    from decimal import Decimal, InvalidOperation
    payment = (data.get('billing_info') or {}).get('last_payment') or {}
    amount = payment.get('amount') or {}
    try:
        return bool(payment.get('time')) and amount.get('currency_code') == 'USD' and Decimal(str(amount.get('value'))) == Decimal('19.99')
    except (InvalidOperation, ValueError, TypeError):
        return False


class CreatePayPalCheckoutView(APIView):
    """Reserve an account-owned PayPal checkout before sending it to the buyer."""
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    def post(self, request):
        origin = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
        plan_id = getattr(settings, 'PAYPAL_PRO_MONTHLY_PLAN_ID', '')
        if not origin or (not origin.startswith('https://') and not settings.DEBUG) or not plan_id:
            return Response({'error': 'PayPal checkout is not configured.'}, status=503)
        try:
            result = create_or_recover_paypal_checkout(
                request.user, plan_id, origin + '/pricing?paypal_return=1',
                origin + '/pricing?paypal_cancelled=1',
            )
            return Response(result)
        except CheckoutBlocked as exc:
            return Response({'code': 'checkout_blocked', 'error': str(exc)}, status=409)
        except Exception:
            logger.exception('Could not open verified PayPal checkout')
            return Response({'error': 'Could not open PayPal. If payment was completed, do not pay again.'}, status=502)


class CurrentPayPalCheckoutView(APIView):
    """Return the signed-in account's existing attempt without creating a payment."""
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    def get(self, request):
        attempt = PayPalCheckoutAttempt.objects.filter(
            user=request.user, retired_at__isnull=True,
        ).first()
        if not attempt or not attempt.subscription_id:
            return Response({'error': 'No PayPal checkout to verify.'}, status=404)
        return Response({'subscription_id': attempt.subscription_id})


class CreateSubscriptionView(APIView):
    """
    Activate Pro Care subscription after PayPal approval.

    The backend reserves and creates the subscription, then verifies the
    provider result against that account-owned attempt.
    """
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    @transaction.atomic
    def post(self, request):
        serializer = CreateSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        paypal_sub_id = serializer.validated_data['subscription_id']

        if not paypal_sub_id.startswith('I-') or not paypal_sub_id[2:].isalnum():
            return Response({'error': 'Invalid subscription identifier.'}, status=400)
        User = get_user_model()
        User.objects.select_for_update().get(pk=request.user.pk)
        existing = Subscription.objects.filter(user=request.user).first()
        if existing and existing.paypal_subscription_id == paypal_sub_id and existing.is_active:
            return Response(SubscriptionSerializer(existing).data)
        if existing and (existing.is_active or existing.paypal_subscription_id == paypal_sub_id or
                         (existing.payment_provider in ('stripe', 'paypal') and existing.status in ('active', 'pending', 'suspended'))):
            return Response({'error': 'Subscription already exists or is no longer eligible.'}, status=409)
        if Subscription.objects.filter(paypal_subscription_id=paypal_sub_id).exists():
            return Response({'error': 'Subscription is not eligible for this account.'}, status=403)

        if not PayPalCheckoutAttempt.objects.filter(user=request.user, subscription_id=paypal_sub_id, retired_at__isnull=True).exists():
            return Response({'error': 'PayPal checkout does not belong to this account or needs reconciliation.'}, status=403)
        if StripeCheckoutAttempt.objects.filter(user=request.user, retired_at__isnull=True).exists():
            return Response({'error': 'An existing card checkout needs reconciliation. Do not pay again.'}, status=409)

        # Verify with PayPal
        try:
            pp_data = paypal.get_subscription_details(paypal_sub_id)
        except Exception:
            logger.exception("Failed to verify PayPal subscription %s", paypal_sub_id)
            return Response(
                {'error': 'Could not verify subscription with PayPal.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if (not settings.PAYPAL_PRO_MONTHLY_PLAN_ID
                or pp_data.get('plan_id') != settings.PAYPAL_PRO_MONTHLY_PLAN_ID
                or pp_data.get('id') != paypal_sub_id
                or pp_data.get('custom_id') != str(request.user.pk)):
            return Response({'error': 'Subscription does not match your account or plan.'}, status=403)
        if pp_data.get('status') != 'ACTIVE' or not _paypal_has_confirmed_payment(pp_data):
            return Response({'error': 'Payment is not yet confirmed. Do not pay again; contact support if payment was completed.'}, status=409)
        sub_status = 'active'

        # Parse billing dates
        start_time = pp_data.get('start_time')
        billing_info = pp_data.get('billing_info', {})
        next_billing = billing_info.get('next_billing_time')

        period_start = date_parser.isoparse(start_time) if start_time else timezone.now()
        period_end = date_parser.isoparse(next_billing) if next_billing else None

        # Create or update subscription
        sub, created = Subscription.objects.update_or_create(
            user=request.user,
            defaults={
                'plan': 'pro',
                'billing_cycle': 'monthly',
                'status': sub_status,
                'payment_provider': 'paypal',
                'paypal_subscription_id': paypal_sub_id,
                'paypal_order_id': None,
                'stripe_subscription_id': None,
                'stripe_customer_id': None,
                'current_period_start': period_start,
                'current_period_end': period_end,
                'cancelled_at': None,
                'refunded_at': None,
                'refund_amount': None,
                'refund_id': None,
            },
        )

        # Reset created_at on re-subscription so refund window starts fresh
        if not created:
            Subscription.objects.filter(pk=sub.pk).update(created_at=timezone.now())
            sub.refresh_from_db()

        # Send admin notification (non-blocking)
        try:
            if os.environ.get('RESEND_API_KEY'):
                from apps.email_service.services import EmailService
                EmailService().send_subscription_notification(
                    user_email=request.user.email,
                    username=request.user.username,
                    plan='Pro Care',
                    paypal_subscription_id=paypal_sub_id,
                )
        except Exception:
            logger.warning("Failed to send subscription admin notification for user %s", request.user.email)

        # Send user confirmation email (non-blocking)
        try:
            if os.environ.get('RESEND_API_KEY'):
                from apps.email_service.services import EmailService
                EmailService().send_subscription_confirmation_email(
                    to_email=request.user.email,
                    username=request.user.username,
                    plan='Pro Care',
                    price='$19.99',
                    billing_cycle='monthly',
                    period_start=period_start.strftime("%B %d, %Y"),
                    period_end=period_end.strftime("%B %d, %Y") if period_end else None,
                    is_promo=False,
                )
        except Exception:
            logger.warning("Failed to send subscription confirmation email to %s", request.user.email)

        # Sync plan change to Brevo (non-blocking)
        from apps.brevo.services import sync_plan_change
        sync_plan_change(request.user, "Pro")

        return Response(
            SubscriptionSerializer(sub).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class RedeemPromoCodeView(APIView):
    """Redeem a promo code to get a free Pro Care subscription."""
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    @transaction.atomic
    def post(self, request):
        locked_user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
        if Subscription.objects.filter(user=locked_user, payment_provider__in=('stripe', 'paypal'), status__in=('active', 'pending', 'suspended')).exists():
            return Response({'error': 'Resolve your existing paid subscription before redeeming a promo code.'}, status=409)
        try:
            guard_stripe_checkout(locked_user)
            guard_paypal_checkout(locked_user)
        except CheckoutBlocked:
            return Response({'error': 'Resolve your previous checkout before redeeming a promo code.'}, status=409)
        except Exception:
            return Response({'error': 'Could not verify previous checkout. Contact support.'}, status=502)
        serializer = RedeemPromoCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        code_value = serializer.validated_data['code'].strip().upper()

        # Look up the promo code
        try:
            promo = PromoCode.objects.select_for_update().get(code__iexact=code_value)
        except PromoCode.DoesNotExist:
            return Response(
                {'error': 'Invalid promo code.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Check code is active
        if not promo.is_active:
            return Response(
                {'error': 'This promo code is no longer active.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check code hasn't expired
        if promo.expires_at and promo.expires_at < timezone.now():
            return Response(
                {'error': 'This promo code has expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check max uses
        if promo.max_uses is not None and promo.times_used >= promo.max_uses:
            return Response(
                {'error': 'This promo code has reached its usage limit.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check user doesn't already have an active subscription
        try:
            existing_sub = request.user.subscription
            if existing_sub.is_active:
                return Response(
                    {'error': 'You already have an active subscription.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except Subscription.DoesNotExist:
            pass

        # Check user hasn't already redeemed this code
        if PromoCodeRedemption.objects.filter(promo_code=promo, user=request.user).exists():
            return Response(
                {'error': 'You have already redeemed this promo code.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Activate subscription
        now = timezone.now()
        period_end = now + timedelta(days=promo.duration_days)

        sub, created = Subscription.objects.update_or_create(
            user=request.user,
            defaults={
                'plan': 'pro',
                'billing_cycle': 'monthly',
                'status': 'active',
                'payment_provider': 'promo',
                'paypal_subscription_id': None,
                'paypal_order_id': None,
                'stripe_subscription_id': None,
                'stripe_customer_id': None,
                'current_period_start': now,
                'current_period_end': period_end,
                'cancelled_at': None,
                'refunded_at': None,
                'refund_amount': None,
                'refund_id': None,
            },
        )

        # Reset created_at on re-subscription
        if not created:
            Subscription.objects.filter(pk=sub.pk).update(created_at=timezone.now())
            sub.refresh_from_db()

        # Record redemption and increment counter
        PromoCodeRedemption.objects.create(promo_code=promo, user=request.user)
        promo.times_used = models.F('times_used') + 1
        promo.save(update_fields=['times_used', 'updated_at'])

        # Send user confirmation email (non-blocking)
        try:
            if os.environ.get('RESEND_API_KEY'):
                from apps.email_service.services import EmailService
                EmailService().send_subscription_confirmation_email(
                    to_email=request.user.email,
                    username=request.user.username,
                    plan='Pro Care',
                    price='Free',
                    billing_cycle='promo',
                    period_start=now.strftime("%B %d, %Y"),
                    period_end=period_end.strftime("%B %d, %Y"),
                    is_promo=True,
                )
        except Exception:
            logger.warning("Failed to send subscription confirmation email to %s", request.user.email)

        # Sync plan change to Brevo (non-blocking)
        from apps.brevo.services import sync_plan_change
        sync_plan_change(request.user, "Pro")

        return Response(
            SubscriptionSerializer(sub).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class CancelSubscriptionView(APIView):
    """Cancel the current user's Pro Care subscription."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            sub = request.user.subscription
        except Subscription.DoesNotExist:
            return Response(
                {'error': 'No active subscription found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not sub.is_active:
            return Response(
                {'error': 'Subscription is not active.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = request.data.get('reason', 'Cancelled by user')
        refunded = False
        refund_amount = None

        # Save provider IDs locally before any API calls (webhook may clear them)
        paypal_sub_id = sub.paypal_subscription_id
        stripe_sub_id = sub.stripe_subscription_id

        logger.info(
            "Cancel request for %s: paypal_id=%s, stripe_id=%s, provider=%s, "
            "is_refund_eligible=%s, created_at=%s, status=%s",
            request.user.email, paypal_sub_id, stripe_sub_id,
            sub.payment_provider, sub.is_refund_eligible, sub.created_at, sub.status,
        )

        # Process refund if eligible (within 2-day window)
        if sub.is_refund_eligible:
            if paypal_sub_id:
                try:
                    # Find the captured/sale payment to refund
                    # Use a wide time range — payment may predate created_at
                    txns = paypal.get_subscription_transactions(
                        paypal_sub_id,
                        sub.created_at - timedelta(days=3),
                        timezone.now() + timedelta(hours=1),
                    )
                    transactions = txns.get('transactions', [])
                    logger.info("PayPal transactions for %s: %s", paypal_sub_id, transactions)

                    txn_id = None
                    txn_amount = None
                    for txn in transactions:
                        if txn.get('status') == 'COMPLETED':
                            txn_id = txn.get('id')
                            # Extract amount from transaction
                            amount_info = txn.get('amount_with_breakdown', {})
                            gross = amount_info.get('gross_amount', {})
                            txn_amount = gross.get('value')
                            break

                    if txn_id:
                        # Try v1 sale refund first (PayPal Subscriptions use sale resources)
                        try:
                            refund_result = paypal.refund_sale(txn_id)
                            logger.info("PayPal sale refund result: %s", refund_result)
                        except Exception:
                            logger.info("v1 sale refund failed for %s, trying v2 capture refund", txn_id)
                            refund_result = paypal.refund_capture(txn_id)
                            logger.info("PayPal capture refund result: %s", refund_result)

                        actual_amount = float(txn_amount) if txn_amount else 19.99
                        sub.refunded_at = timezone.now()
                        sub.refund_amount = actual_amount
                        sub.refund_id = refund_result.get('id', '')
                        refunded = True
                        refund_amount = actual_amount
                    else:
                        logger.warning("No COMPLETED transactions found for PayPal sub %s", paypal_sub_id)
                except Exception:
                    logger.exception("Failed to refund PayPal subscription %s", paypal_sub_id)
                    return Response(
                        {'error': 'Could not process refund. Please try again or contact support.'},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )
            elif stripe_sub_id:
                try:
                    refund_result = stripe_client.refund_subscription(stripe_sub_id)
                    sub.refunded_at = timezone.now()
                    sub.refund_amount = refund_result.amount / 100  # Stripe amounts are in cents
                    sub.refund_id = refund_result.id
                    refunded = True
                    refund_amount = float(sub.refund_amount)
                except Exception:
                    logger.exception("Failed to refund Stripe subscription %s", stripe_sub_id)
                    return Response(
                        {'error': 'Could not process refund. Please try again or contact support.'},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )

        # Cancel on the payment provider
        if paypal_sub_id:
            try:
                paypal.cancel_subscription(paypal_sub_id, reason)
            except Exception:
                logger.exception("Failed to cancel PayPal subscription %s", paypal_sub_id)
                return Response(
                    {'error': 'Could not cancel subscription with PayPal.'},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
        elif stripe_sub_id:
            try:
                stripe_client.cancel_subscription(stripe_sub_id)
            except Exception:
                logger.exception("Failed to cancel Stripe subscription %s", stripe_sub_id)
                return Response(
                    {'error': 'Could not cancel subscription with Stripe.'},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

        # Downgrade to free
        sub.status = 'cancelled'
        sub.cancelled_at = timezone.now()
        # Retain provider IDs to recognize delayed checkout callbacks.
        # Retain Stripe ID to recognize delayed checkout callbacks.
        update_fields = ['status', 'cancelled_at', 'paypal_subscription_id', 'updated_at']
        if refunded:
            update_fields += ['refunded_at', 'refund_amount', 'refund_id']
        sub.save(update_fields=update_fields)

        # Send email notifications (non-blocking)
        try:
            if os.environ.get('RESEND_API_KEY'):
                from apps.email_service.services import EmailService
                email_service = EmailService()
                email_service.send_cancellation_notification(
                    user_email=request.user.email,
                    username=request.user.username,
                    reason=reason,
                )
                email_service.send_cancellation_confirmation_email(
                    to_email=request.user.email,
                    username=request.user.username,
                    refunded=refunded,
                    refund_amount=str(refund_amount) if refund_amount else None,
                )
        except Exception:
            logger.warning("Failed to send cancellation emails for user %s", request.user.email)

        # Sync plan change to Brevo (non-blocking)
        from apps.brevo.services import sync_plan_change
        sync_plan_change(request.user, "Free")

        data = SubscriptionSerializer(sub).data
        data['refunded'] = refunded
        if refund_amount is not None:
            data['refund_amount'] = refund_amount
        return Response(data)


class CreateStripeCheckoutView(APIView):
    """
    Create a Stripe Checkout Session for Pro Care subscription.

    Returns the checkout URL for the frontend to redirect to.
    """
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    def post(self, request):
        serializer = CreateStripeCheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Never accept arbitrary payment return destinations from the browser.
        origin = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
        if not origin.startswith('https://') and not getattr(settings, 'DEBUG', False):
            return Response({'error': 'Checkout return URL is not configured.'}, status=503)
        if not origin:
            return Response({'error': 'Checkout return URL is not configured.'}, status=503)
        success_url = origin + '/subscription-confirmation?session_id={CHECKOUT_SESSION_ID}'
        cancel_url = origin + '/pricing'
        price_id = getattr(settings, 'STRIPE_PRO_MONTHLY_PRICE_ID', '')

        if not price_id:
            return Response(
                {'error': 'Stripe is not configured.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            session = create_or_recover_checkout(
                price_id=price_id, user=request.user,
                success_url=success_url, cancel_url=cancel_url,
            )
        except CheckoutBlocked as exc:
            return Response({'code': 'checkout_blocked', 'error': str(exc)}, status=status.HTTP_409_CONFLICT)
        except Exception:
            logger.exception("Failed to create Stripe checkout session for user %s", request.user.email)
            return Response(
                {'error': 'Could not create checkout session.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if session.status == 'complete':
            if session.payment_status == 'paid':
                # The confirmation page verifies ownership and payment again
                # before activating Pro or recording a purchase event.
                return Response({'recovery_session_id': session.id})
            return Response({'code': 'payment_pending', 'error': 'Your existing payment is still being confirmed.'}, status=status.HTTP_409_CONFLICT)

        return Response({
            'session_id': session.id,
            'checkout_url': session.url,
        })


class VerifyStripeCheckoutView(APIView):
    """
    Verify a completed Stripe Checkout Session and activate the subscription.

    Called by the frontend on the success page to ensure the subscription
    is created even if the webhook hasn't arrived yet. Idempotent.
    """
    permission_classes = [IsAuthenticated, HasVerifiedEmail]

    def post(self, request):
        session_id = request.data.get('session_id')
        if not session_id:
            return Response(
                {'error': 'session_id is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            session = stripe_client.retrieve_checkout_session(session_id)
        except Exception:
            logger.exception("Failed to retrieve Stripe session %s", session_id)
            return Response(
                {'error': 'Could not retrieve checkout session.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        # Convert StripeObject to dict so .get() works uniformly
        # (webhook passes a dict, but retrieve returns a StripeObject)
        session_data = session.to_dict()

        if session_data.get('status') != 'complete':
            return Response(
                {'error': 'Checkout session is not complete.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if session_data.get('mode') != 'subscription':
            return Response(
                {'error': 'Session is not a subscription checkout.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if session_data.get('payment_status') != 'paid':
            return Response({'error': 'Payment has not completed.'}, status=status.HTTP_400_BAD_REQUEST)

        # Security: verify the session belongs to this user
        session_user_id = session_data.get('metadata', {}).get('user_id')
        if str(request.user.pk) != str(session_user_id):
            return Response(
                {'error': 'Session does not belong to this user.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if StripeCheckoutAttempt.objects.filter(session_id=session_id, retired_at__isnull=False).exists():
            return Response({'error': 'This checkout is no longer eligible.'}, status=409)

        sub, created = _activate_subscription_from_checkout(session_data)
        if sub is None or not sub.is_active:
            return Response(
                {'error': 'Could not activate subscription.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        data = dict(SubscriptionSerializer(sub).data)
        data['purchase_details'] = _stripe_purchase_details(session_data)
        return Response(data)


@method_decorator(csrf_exempt, name='dispatch')
class StripeWebhookView(APIView):
    """
    Receive and process Stripe webhook events.
    No authentication required — uses webhook signature verification.
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        payload = request.body
        sig_header = request.META.get('HTTP_STRIPE_SIGNATURE', '')

        try:
            event = stripe_client.construct_webhook_event(payload, sig_header)
        except Exception:
            logger.warning("Invalid Stripe webhook signature")
            return Response(status=status.HTTP_400_BAD_REQUEST)

        event_id = event['id']
        event_type = event['type']

        # Failed processing must remain retryable. Serialize duplicate deliveries.
        try:
            with transaction.atomic():
                stored, _ = StripeWebhookEvent.objects.select_for_update().get_or_create(
                    event_id=event_id,
                    defaults={'event_type': event_type, 'payload': event, 'processed': False},
                )
                if not stored.processed:
                    self._process_event(event_type, event['data']['object'])
                    stored.processed = True
                    stored.save(update_fields=['processed'])
        except Exception:
            logger.exception("Failed to process Stripe webhook event %s", event_id)
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response(status=status.HTTP_200_OK)

    def _process_event(self, event_type, obj):
        if event_type == 'checkout.session.completed':
            self._handle_checkout_completed(obj)
        elif event_type == 'customer.subscription.updated':
            self._handle_subscription_updated(obj)
        elif event_type == 'customer.subscription.deleted':
            self._handle_subscription_deleted(obj)
        elif event_type == 'invoice.payment_succeeded':
            self._handle_invoice_paid(obj)

    def _handle_checkout_completed(self, session):
        if session.get('id') and StripeCheckoutAttempt.objects.filter(session_id=session['id'], retired_at__isnull=False).exists():
            return  # A safely retired checkout must never reactivate a membership.
        if session.get('payment_status') == 'paid':
            sub, _ = _activate_subscription_from_checkout(session)
            if sub is None:
                logger.warning('Paid checkout could not be matched to an eligible account')
                raise ValueError('Paid checkout requires reconciliation')

    def _handle_subscription_updated(self, subscription):
        stripe_sub_id = subscription.get('id')
        if not stripe_sub_id:
            return

        try:
            sub = Subscription.objects.get(stripe_subscription_id=stripe_sub_id)
        except Subscription.DoesNotExist:
            return

        if sub.status in ('cancelled', 'expired'):
            return
        stripe_status = subscription.get('status', '')
        status_map = {
            'active': 'active',
            'past_due': 'suspended',
            'unpaid': 'suspended',
            'canceled': 'cancelled',
            'incomplete': 'pending',
            'incomplete_expired': 'expired',
            'trialing': 'active',
        }
        new_status = status_map.get(stripe_status, sub.status)
        sub.status = new_status

        current_period_end = subscription.get('current_period_end')
        if not current_period_end:
            periods = [item.get('current_period_end') for item in subscription.get('items', {}).get('data', []) if item.get('current_period_end')]
            current_period_end = min(periods) if periods else None
        if current_period_end:
            from datetime import datetime
            sub.current_period_end = datetime.fromtimestamp(
                current_period_end, tz=datetime_timezone.utc
            )

        sub.save(update_fields=['status', 'current_period_end', 'updated_at'])

    def _handle_subscription_deleted(self, subscription):
        stripe_sub_id = subscription.get('id')
        if not stripe_sub_id:
            return

        try:
            sub = Subscription.objects.get(stripe_subscription_id=stripe_sub_id)
        except Subscription.DoesNotExist:
            return

        sub.status = 'cancelled'
        sub.cancelled_at = timezone.now()
        sub.save(update_fields=['status', 'cancelled_at', 'updated_at'])

        # Sync plan change to Brevo (non-blocking)
        from apps.brevo.services import sync_plan_change
        sync_plan_change(sub.user, "Free")

    def _handle_invoice_paid(self, invoice):
        stripe_sub_id = invoice.get('subscription') or ((invoice.get('parent') or {}).get('subscription_details') or {}).get('subscription')
        if not stripe_sub_id:
            return

        try:
            sub = Subscription.objects.get(stripe_subscription_id=stripe_sub_id)
        except Subscription.DoesNotExist:
            return

        periods = [line.get('period', {}).get('end') for line in invoice.get('lines', {}).get('data', []) if line.get('period', {}).get('end')]
        period_end = max(periods) if periods else None
        if period_end:
            from datetime import datetime
            sub.current_period_end = datetime.fromtimestamp(
                period_end, tz=datetime_timezone.utc
            )
            if sub.status in ('cancelled', 'expired'):
                return
            sub.status = 'active'
            sub.save(update_fields=['status', 'current_period_end', 'updated_at'])


@method_decorator(csrf_exempt, name='dispatch')
class PayPalWebhookView(APIView):
    """
    Receive and process PayPal webhook events.
    No authentication required - uses webhook signature verification instead.
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        # Parse raw body
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return Response(status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(body, dict) or not body.get('id') or not isinstance(body.get('resource'), dict):
            return Response(status=400)
        event_type = body.get('event_type', '')
        event_id = body.get('id', '')
        resource = body.get('resource', {})

        # Verify webhook signature
        webhook_headers = {
            'PAYPAL-AUTH-ALGO': request.META.get('HTTP_PAYPAL_AUTH_ALGO', ''),
            'PAYPAL-CERT-URL': request.META.get('HTTP_PAYPAL_CERT_URL', ''),
            'PAYPAL-TRANSMISSION-ID': request.META.get('HTTP_PAYPAL_TRANSMISSION_ID', ''),
            'PAYPAL-TRANSMISSION-SIG': request.META.get('HTTP_PAYPAL_TRANSMISSION_SIG', ''),
            'PAYPAL-TRANSMISSION-TIME': request.META.get('HTTP_PAYPAL_TRANSMISSION_TIME', ''),
        }

        if not paypal.verify_webhook_signature(webhook_headers, body):
            logger.warning("Invalid PayPal webhook signature for event %s", event_id)
            return Response(status=status.HTTP_403_FORBIDDEN)

        # Persist completion atomically; failed processing must remain retryable.
        paypal_sub_id = resource.get('billing_agreement_id', '') if event_type == 'PAYMENT.SALE.COMPLETED' else resource.get('id', '')
        try:
            with transaction.atomic():
                stored, _ = PayPalWebhookEvent.objects.select_for_update().get_or_create(
                    event_id=event_id, defaults={'event_type': event_type,
                    'resource_id': paypal_sub_id, 'payload': body, 'processed': False})
                if not stored.processed:
                    self._process_event(event_type, paypal_sub_id, resource)
                    stored.processed = True
                    stored.save(update_fields=['processed'])
        except Exception:
            logger.exception("Failed to process PayPal webhook event %s", event_id)
            return Response(status=500)
        return Response(status=200)

    def _process_event(self, event_type, paypal_sub_id, resource):
        supported = {'BILLING.SUBSCRIPTION.ACTIVATED', 'BILLING.SUBSCRIPTION.CANCELLED',
                     'BILLING.SUBSCRIPTION.SUSPENDED', 'BILLING.SUBSCRIPTION.EXPIRED',
                     'BILLING.SUBSCRIPTION.PAYMENT.FAILED', 'PAYMENT.SALE.COMPLETED'}
        if event_type not in supported or not paypal_sub_id.startswith('I-'):
            return
        sub = Subscription.objects.select_for_update().filter(
            paypal_subscription_id=paypal_sub_id, payment_provider='paypal').first()
        if not sub or sub.status in ('cancelled', 'expired'):
            return
        # Read current provider state rather than blindly applying stale event snapshots.
        current = paypal.get_subscription_details(paypal_sub_id)
        provider_status = current.get('status')
        status_map = {'CANCELLED': 'cancelled', 'EXPIRED': 'expired', 'SUSPENDED': 'suspended'}
        if provider_status in status_map:
            sub.status = status_map[provider_status]
            if sub.status == 'cancelled':
                sub.cancelled_at = timezone.now()
        elif provider_status == 'ACTIVE':
            billing = current.get('billing_info') or {}
            if billing.get('failed_payments_count', 0) or not _paypal_has_confirmed_payment(current):
                sub.status = 'suspended'
            elif current.get('plan_id') == settings.PAYPAL_PRO_MONTHLY_PLAN_ID:
                next_billing = billing.get('next_billing_time')
                if not next_billing:
                    raise ValueError('Missing PayPal billing period')
                sub.current_period_end = date_parser.isoparse(next_billing)
                sub.status = 'active'
            else:
                sub.status = 'suspended'
        else:
            sub.status = 'pending'
        sub.save(update_fields=['status', 'cancelled_at', 'current_period_end', 'updated_at'])


class RecordPdfExportView(APIView):
    """Record a PDF export. Pro users get unlimited; free users get 1."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        User = get_user_model()

        is_pro = False
        try:
            is_pro = user.subscription.is_pro
        except Subscription.DoesNotExist:
            pass

        # Free users get exactly 1 PDF export ever
        if not is_pro and user.pdf_exports_used >= 1:
            return Response({
                'allowed': False,
                'error': 'You\u2019ve used your free PDF export. Upgrade to Pro Care for unlimited exports.',
                'redirect': '/pricing',
            }, status=status.HTTP_403_FORBIDDEN)

        User.objects.filter(pk=user.pk).update(
            pdf_exports_used=models.F('pdf_exports_used') + 1
        )
        user.refresh_from_db(fields=['pdf_exports_used'])
        return Response({
            'allowed': True,
            'pdf_exports_used': user.pdf_exports_used,
        })
