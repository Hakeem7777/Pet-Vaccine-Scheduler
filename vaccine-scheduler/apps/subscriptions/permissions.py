from rest_framework.permissions import BasePermission


def has_pro_access(user):
    """One server-side entitlement check for verified, active accounts."""
    if not user or not user.is_authenticated or not user.is_active or not user.email_verified:
        return False
    from .models import Subscription
    try:
        sub = user.subscription
    except Subscription.DoesNotExist:
        return False
    return sub.plan == 'pro' and sub.is_active


class HasActiveSubscription(BasePermission):
    message = 'An active subscription is required to access this feature.'

    def has_permission(self, request, view):
        return has_pro_access(request.user)


class HasProSubscription(HasActiveSubscription):
    message = 'A Pro Care subscription is required to access this feature.'
