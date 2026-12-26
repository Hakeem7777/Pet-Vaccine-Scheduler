from rest_framework.permissions import BasePermission


class HasVerifiedEmail(BasePermission):
    message = 'Please verify your email address before using this feature.'
    code = 'email_verification_required'

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.email_verified)
