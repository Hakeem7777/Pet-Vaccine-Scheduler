"""
Rate limiting for authentication endpoints.
"""
from rest_framework.throttling import SimpleRateThrottle


class AuthRateThrottle(SimpleRateThrottle):
    """Strict rate limit for auth endpoints (login, register, OTP)."""
    scope = 'auth'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class OTPVerifyThrottle(SimpleRateThrottle):
    """Strict rate limit specifically for OTP verification attempts."""
    scope = 'otp_verify'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}
