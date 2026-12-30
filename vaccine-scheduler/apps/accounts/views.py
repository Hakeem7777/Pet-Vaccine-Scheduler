"""
Views for user authentication and profile management.

All auth endpoints set JWT tokens as httpOnly cookies instead of
returning them in the response body, eliminating XSS token theft.
"""
import secrets
from django.core.signing import TimestampSigner, BadSignature
from django.utils.crypto import salted_hmac
from urllib.parse import urlencode
import string
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.middleware.csrf import get_token
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.utils.decorators import method_decorator
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.utils import get_md5_hash_password
from .authentication import CookieJWTAuthentication

import logging

from .models import PendingRegistration
from .throttles import AuthRateThrottle, OTPVerifyThrottle
from .serializers import (
    PendingRegistrationSerializer,
    OTPVerificationSerializer,
    ResendOTPSerializer,
    UserSerializer,
    PasswordChangeSerializer,
    PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer,
)
from apps.email_service.services import email_service
from .audit import log_audit

logger = logging.getLogger(__name__)

User = get_user_model()


# ── Cookie helpers ────────────────────────────────────────────────

ACCESS_TOKEN_MAX_AGE = int(settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME'].total_seconds())
REFRESH_TOKEN_MAX_AGE = int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds())


def _set_auth_cookies(response, refresh: RefreshToken):
    """Set httpOnly JWT cookies on a response."""
    is_secure = not settings.DEBUG

    response.set_cookie(
        'access_token',
        str(refresh.access_token),
        httponly=True,
        secure=is_secure,
        samesite='Lax',
        max_age=ACCESS_TOKEN_MAX_AGE,
        path='/',
    )
    response.set_cookie(
        'refresh_token',
        str(refresh),
        httponly=True,
        secure=is_secure,
        samesite='Lax',
        max_age=REFRESH_TOKEN_MAX_AGE,
        path='/api/auth/',
    )


def _clear_auth_cookies(response):
    """Delete JWT cookies from a response."""
    response.delete_cookie('access_token', path='/')
    response.delete_cookie('refresh_token', path='/api/auth/')


# Link is bound to this specific pending challenge and account password.
def _verification_fingerprint(pending, user):
    value = f'{pending.pk}:{pending.otp}:{pending.otp_expires_at.isoformat()}:{user.pk}:{user.password}'
    return salted_hmac('pvc-email-verification-challenge', value, algorithm='sha256').hexdigest()


def _verification_url(pending, user):
    token = TimestampSigner(salt='pvc-email-verification-v1').sign_object({
        'uid': user.pk, 'challenge': _verification_fingerprint(pending, user),
    })
    return settings.FRONTEND_URL.rstrip('/') + '/verify-email#' + urlencode({'token': token})


class VerifyEmailLinkView(APIView):
    # Require the account's existing authenticated session. An email link alone
    # must not upgrade an attacker-created account or create a login session.
    permission_classes = [IsAuthenticated]
    throttle_classes = [AuthRateThrottle, OTPVerifyThrottle]

    def post(self, request):
        error = {'detail': 'This link is invalid or expired. Request a new verification email.'}
        token = request.data.get('token')
        if not isinstance(token, str) or len(token) > 2048:
            return Response(error, status=400)
        try:
            data = TimestampSigner(salt='pvc-email-verification-v1').unsign_object(token, max_age=1800)
            if data['uid'] != request.user.pk:
                return Response(error, status=400)
            with transaction.atomic():
                pending = PendingRegistration.objects.select_for_update().get(email__iexact=request.user.email)
                user = User.objects.select_for_update().get(pk=request.user.pk, is_active=True)
                if (pending.password_hash or user.email_verified or pending.is_otp_locked()
                        or pending.otp_expires_at <= timezone.now()
                        or not secrets.compare_digest(data['challenge'], _verification_fingerprint(pending, user))):
                    return Response(error, status=400)
                user.email_verified = True
                user.save(update_fields=['email_verified'])
                if pending.referral_code:
                    referrer = User.objects.filter(referral_code=pending.referral_code, email_verified=True).exclude(pk=user.pk).first()
                    if referrer:
                        user.referred_by = referrer
                        user.save(update_fields=['referred_by'])
                pending.delete()
        except (BadSignature, KeyError, TypeError, ValueError, PendingRegistration.DoesNotExist,
                PendingRegistration.MultipleObjectsReturned, User.DoesNotExist):
            return Response(error, status=400)
        log_audit(request, 'email_link_verified', user=user)
        from apps.brevo.services import sync_new_user
        sync_new_user(user)
        response = Response({'user': UserSerializer(user).data})
        response['Cache-Control'] = 'no-store'
        return response


# ── Auth Views ────────────────────────────────────────────────────

@method_decorator(csrf_exempt, name='dispatch')
class RegisterView(APIView):
    """
    User registration endpoint - sends OTP for email verification.
    The actual user account is created only after OTP verification.

    POST /api/auth/register/
    """
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        CookieJWTAuthentication._enforce_csrf(request)
        serializer = PendingRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        data['email'] = data['email'].strip().lower()

        # Check if email is already registered
        if User.objects.filter(email__iexact=data['email']).exists():
            return Response(
                {'detail': 'An account with this email already exists. Please log in instead.'},
                status=status.HTTP_409_CONFLICT,
            )

        # New clients explicitly opt in; old clients retain the original flow.
        if request.data.get('defer_verification') is True:
            email = data['email'].strip().lower()
            try:
                with transaction.atomic():
                    PendingRegistration.objects.select_for_update().filter(email__iexact=email).first()
                    user = User.objects.create(
                        username=data['username'],
                        email=email,
                        password=PendingRegistration.hash_password(data['password']),
                        first_name=data.get('first_name', ''),
                        last_name=data.get('last_name', ''),
                        clinic_name=data.get('clinic_name', ''),
                        phone=data.get('phone', ''),
                        email_verified=False,
                    )
                    PendingRegistration.objects.filter(email__iexact=email).delete()
                    pending = PendingRegistration.objects.create(
                        email=email,
                        username=user.username,
                        password_hash='',
                        referral_code=data.get('referral_code', ''),
                        otp=''.join(secrets.choice(string.digits) for _ in range(6)),
                        otp_expires_at=timezone.now() + timedelta(hours=1),
                    )
            except IntegrityError:
                return Response({'detail': 'Unable to create account. Please sign in or try again.'},
                                status=status.HTTP_409_CONFLICT)
            sent = False
            try:
                if email_service:
                    sent = bool(email_service.send_otp_email(email, pending.otp, user.username, verification_url=_verification_url(pending, user)).get('success'))
            except Exception:
                logger.exception('Verification email delivery failed')
            get_token(request)
            response = Response({'user': UserSerializer(user).data, 'email': email,
                                 'verification_email_sent': sent}, status=status.HTTP_201_CREATED)
            _set_auth_cookies(response, RefreshToken.for_user(user))
            return response

        # Generate OTP upfront so it's included in the initial insert
        otp = ''.join(secrets.choice(string.digits) for _ in range(6))
        otp_expires_at = timezone.now() + timedelta(hours=1)

        # Lock the pending row before updating it; never replace a deferred OTP.
        with transaction.atomic():
            pending, created = PendingRegistration.objects.select_for_update().get_or_create(
                email=data['email'],
                defaults={'username': data['username'], 'password_hash': PendingRegistration.hash_password(data['password']),
                          'otp': otp, 'otp_expires_at': otp_expires_at},
            )
            if User.objects.filter(email__iexact=data['email']).exists() or not pending.password_hash:
                return Response({'detail': 'An account already exists. Please log in or recover your password.'},
                                status=status.HTTP_409_CONFLICT)
            if not created and (pending.is_otp_locked() or pending.otp_expires_at > timezone.now() + timedelta(minutes=59)):
                return Response({'detail': 'Please wait before requesting another code.'}, status=429)
            for field in ('username', 'first_name', 'last_name', 'clinic_name', 'phone', 'referral_code'):
                setattr(pending, field, data.get(field, ''))
            pending.password_hash = PendingRegistration.hash_password(data['password'])
            pending.generate_otp()
            pending.save()

        # Send OTP email
        if email_service:
            result = email_service.send_otp_email(
                data['email'], pending.otp, data['username']
            )
            if not result['success']:
                return Response(
                    {'detail': 'Failed to send verification email. Please try again.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        else:
            return Response(
                {'detail': 'Email service is not configured.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response({
            'message': 'Verification code sent to your email.',
            'email': data['email'],
        }, status=status.HTTP_200_OK)


@method_decorator(csrf_exempt, name='dispatch')
class VerifyOTPView(APIView):
    """
    Verify OTP and create user account.
    Sets JWT tokens as httpOnly cookies.

    POST /api/auth/verify-otp/
    """
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle, OTPVerifyThrottle]

    def post(self, request):
        CookieJWTAuthentication._enforce_csrf(request)
        serializer = OTPVerificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data['email']
        otp = serializer.validated_data['otp']

        # Use uniform error to prevent email enumeration
        generic_error = {'detail': 'Invalid email or verification code.'}

        with transaction.atomic():
            try:
                pending = PendingRegistration.objects.select_for_update().get(email__iexact=email)
            except (PendingRegistration.DoesNotExist, PendingRegistration.MultipleObjectsReturned):
                return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)

            deferred = not pending.password_hash
            if deferred:
                if not request.user.is_authenticated or request.user.email.lower() != pending.email.lower():
                    return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)
                user = User.objects.select_for_update().get(pk=request.user.pk)
                if user.email_verified or user.email.lower() != pending.email.lower():
                    return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)
            elif User.objects.filter(email__iexact=pending.email).exists():
                return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)

            if pending.is_otp_locked():
                return Response({'detail': 'Too many failed attempts. Please try again later.'},
                                status=status.HTTP_429_TOO_MANY_REQUESTS)
            if not pending.is_otp_valid(otp):
                pending.record_failed_otp_attempt()
                log_audit(request, 'otp_failed', details={'email': email})
                return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)

            if deferred:
                user.email_verified = True
                user.save(update_fields=['email_verified'])
            else:
                try:
                    with transaction.atomic():
                        user = User.objects.create(
                            username=pending.username,
                            email=pending.email.strip().lower(),
                            password=pending.password_hash,
                            first_name=pending.first_name,
                            last_name=pending.last_name,
                            clinic_name=pending.clinic_name,
                            phone=pending.phone,
                            email_verified=True,
                        )
                except IntegrityError:
                    return Response(generic_error, status=status.HTTP_400_BAD_REQUEST)

            if pending.referral_code:
                referrer = User.objects.filter(referral_code=pending.referral_code,
                                               email_verified=True).exclude(pk=user.pk).first()
                if referrer:
                    user.referred_by = referrer
                    user.save(update_fields=['referred_by'])
            pending.delete()

        log_audit(request, 'otp_verified', user=user, details={'email': email})
        from apps.brevo.services import sync_new_user
        sync_new_user(user)
        get_token(request)
        response = Response({'user': UserSerializer(user).data}, status=status.HTTP_200_OK if deferred else status.HTTP_201_CREATED)
        if not deferred:
            _set_auth_cookies(response, RefreshToken.for_user(user))
        return response


@method_decorator(csrf_exempt, name='dispatch')
class ResendOTPView(APIView):
    """
    Resend OTP for pending registration.

    POST /api/auth/resend-otp/
    """
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        serializer = ResendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        # Always return success to prevent email enumeration
        generic_response = {
            'message': 'If a pending registration exists, a new code has been sent.',
        }

        own_account = (request.user.is_authenticated and
                       request.user.email.lower() == email.strip().lower())
        with transaction.atomic():
            try:
                pending = PendingRegistration.objects.select_for_update().get(email__iexact=email)
            except (PendingRegistration.DoesNotExist, PendingRegistration.MultipleObjectsReturned):
                # Do not disclose account state to anonymous or unrelated callers.
                if own_account and not request.user.email_verified:
                    logger.warning('Verification challenge missing or ambiguous for authenticated account')
                    return Response({'detail': 'Your verification request is unavailable. Please contact support.'},
                                    status=status.HTTP_409_CONFLICT)
                return Response(generic_response)
            if not pending.password_hash:
                if (not request.user.is_authenticated or request.user.email.lower() != pending.email.lower()
                        or request.user.email_verified):
                    return Response(generic_response)
            if pending.is_otp_locked() or pending.otp_expires_at > timezone.now() + timedelta(minutes=59):
                return Response({'detail': 'Please wait before requesting another code.'},
                                status=status.HTTP_429_TOO_MANY_REQUESTS)
            pending.generate_otp()
            pending.save()
            link = _verification_url(pending, request.user) if not pending.password_hash else None
        try:
            if email_service and email_service.send_otp_email(pending.email, pending.otp, pending.username, verification_url=link).get('success'):
                if own_account:
                    return Response({'message': 'Verification email sent. Check your inbox.'})
                return Response(generic_response)
            logger.warning('Verification email delivery unsuccessful; provider unavailable or recipient restricted')
        except Exception:
            logger.warning('Verification email resend raised an exception')
        return Response({'detail': 'Could not send code. Please try again later.'},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)


class CsrfCookieView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @method_decorator(ensure_csrf_cookie)
    def get(self, request):
        response = Response({'detail': 'CSRF cookie set.'})
        response['Cache-Control'] = 'no-store'
        return response


@method_decorator(csrf_exempt, name='dispatch')
class LoginView(APIView):
    """
    Email-based login endpoint.
    Sets JWT tokens as httpOnly cookies.

    POST /api/auth/login/
    """
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle]

    authentication_classes = []

    @method_decorator(ensure_csrf_cookie)
    def post(self, request):
        CookieJWTAuthentication._enforce_csrf(request)
        email = request.data.get('email')
        password = request.data.get('password')

        if (not isinstance(email, str) or not isinstance(password, str)
                or not email.strip() or not password or len(email) > 254 or len(password) > 4096):
            return Response(
                {'detail': 'Email and password are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, email=email, password=password)
        if user is not None:
            log_audit(request, 'login_success', user=user)
            refresh = RefreshToken.for_user(user)
            response = Response({
                'user': UserSerializer(user).data,
            })
            _set_auth_cookies(response, refresh)
            response['Cache-Control'] = 'no-store'
            return response

        log_audit(request, 'login_failed', details={'email': email})
        return Response(
            {'detail': 'Invalid email or password.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )


class UserProfileView(generics.RetrieveUpdateAPIView):
    """
    Get or update current user profile.

    GET /api/auth/me/
    PUT /api/auth/me/
    PATCH /api/auth/me/
    """
    permission_classes = [IsAuthenticated]
    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user


class PasswordChangeView(APIView):
    """
    Change user password and invalidate all existing sessions.

    POST /api/auth/password/change/
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        serializer = PasswordChangeSerializer(
            data=request.data,
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)

        user = request.user
        user.set_password(serializer.validated_data['new_password'])
        user.save()

        # Invalidate all existing refresh tokens for this user
        from rest_framework_simplejwt.token_blacklist.models import (
            OutstandingToken, BlacklistedToken,
        )
        for token in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=token)

        log_audit(request, 'password_changed', user=user)

        # Issue fresh tokens so the user stays logged in
        refresh = RefreshToken.for_user(user)
        response = Response({
            'message': 'Password changed successfully.'
        }, status=status.HTTP_200_OK)
        _set_auth_cookies(response, refresh)
        return response


class LogoutView(APIView):
    """
    Logout by blacklisting the refresh token from the cookie.

    POST /api/auth/logout/
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        log_audit(request, 'logout')
        response = Response({
            'message': 'Successfully logged out.'
        }, status=status.HTTP_200_OK)

        try:
            refresh_token = request.COOKIES.get('refresh_token')
            if refresh_token:
                token = RefreshToken(refresh_token)
                # Validate token belongs to the requesting user
                if token.get('user_id') == request.user.id:
                    token.blacklist()
                else:
                    logger.warning(
                        f"Logout: token user_id mismatch "
                        f"(token={token.get('user_id')}, request={request.user.id})"
                    )
        except (TokenError, ValueError) as e:
            logger.warning(f"Logout failed - invalid token: {e}")

        _clear_auth_cookies(response)
        response['Cache-Control'] = 'no-store'
        return response


@method_decorator(csrf_exempt, name='dispatch')
class CookieTokenRefreshView(APIView):
    """
    Refresh the access token using the refresh token from httpOnly cookie.
    Sets new tokens as httpOnly cookies.

    POST /api/auth/refresh/
    """
    permission_classes = [AllowAny]

    authentication_classes = []

    def post(self, request):
        CookieJWTAuthentication._enforce_csrf(request)
        refresh_token = request.COOKIES.get('refresh_token')
        if not refresh_token:
            return Response(
                {'detail': 'No refresh token.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            with transaction.atomic():
                old_refresh = RefreshToken(refresh_token)
                user = User.objects.select_for_update().get(id=old_refresh['user_id'])
                # Recheck after locking to prevent concurrent reuse.
                old_refresh.check_blacklist()
                if not user.is_active or old_refresh.get('hash_password') != get_md5_hash_password(user.password):
                    raise TokenError('Session revoked')
                old_refresh.blacklist()
                new_refresh = RefreshToken.for_user(user)

            response = Response({'detail': 'Token refreshed.'})
            _set_auth_cookies(response, new_refresh)
            return response

        except (TokenError, ValueError, User.DoesNotExist) as e:
            logger.warning(f"Token refresh failed: {e}")
            response = Response(
                {'detail': 'Invalid or expired refresh token.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            _clear_auth_cookies(response)
            return response


# ── Password Reset Views ─────────────────────────────────────────

@method_decorator(csrf_exempt, name='dispatch')
class PasswordResetRequestView(APIView):
    """
    Request a password reset email.
    Always returns success to prevent email enumeration.

    POST /api/auth/password/reset/
    """
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        # Apply the same cooldown to every address, including nonexistent ones.
        generic_response = Response({
            'message': 'If an account exists with that email, a reset link has been sent.',
        })
        generic_response['Cache-Control'] = 'no-store'
        identity = salted_hmac('pvc-reset-email-cooldown', email.strip().lower(), algorithm='sha256').hexdigest()
        if not cache.add('pvc:reset:' + identity, True, timeout=60):
            return generic_response

        try:
            user = User.objects.get(email__iexact=email, is_active=True)
        except (User.DoesNotExist, User.MultipleObjectsReturned):
            return generic_response

        # Generate reset token
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)

        # Build reset URL (frontend route)
        frontend_url = settings.FRONTEND_URL.rstrip('/')
        reset_url = frontend_url + '/reset-password#' + urlencode({'uid': uidb64, 'token': token})

        # Send email
        try:
            if email_service:
                result = email_service.send_password_reset_email(
                    to_email=user.email, username=user.username, reset_url=reset_url,
                )
                if not result.get('success'):
                    logger.warning('Password reset email delivery unsuccessful')
            else:
                logger.warning('Password reset email service unavailable')
        except Exception:
            logger.warning('Password reset email delivery raised an exception')

        log_audit(request, 'password_reset_requested', user=user)
        return generic_response


@method_decorator(csrf_exempt, name='dispatch')
class PasswordResetConfirmView(APIView):
    """
    Confirm password reset with token and set new password.

    POST /api/auth/password/reset/confirm/
    """
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        uidb64 = serializer.validated_data['uidb64']
        token = serializer.validated_data['token']
        new_password = serializer.validated_data['new_password']

        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            if not uid.isascii() or not uid.isdigit() or len(uid) > 19 or int(uid) > 9223372036854775807:
                return Response({'detail': 'Reset link has expired or is invalid.'}, status=400)
            with transaction.atomic():
                candidate = User.objects.get(pk=uid, is_active=True)
                # Match OTP verification's lock order.
                pending = PendingRegistration.objects.select_for_update().filter(email__iexact=candidate.email).first()
                user = User.objects.select_for_update().get(pk=uid, is_active=True)
                if not default_token_generator.check_token(user, token):
                    return Response({'detail': 'Reset link has expired or is invalid.'}, status=400)
                user.set_password(new_password)
                user.save(update_fields=['password'])
                from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
                for outstanding in OutstandingToken.objects.filter(user=user):
                    BlacklistedToken.objects.get_or_create(token=outstanding)
                if not user.email_verified:
                    # Require a fresh OTP after recovery; do not promote the account.
                    if pending:
                        pending.delete()
                    PendingRegistration.objects.create(
                        email=user.email, username=user.username, password_hash='',
                        otp=''.join(secrets.choice(string.digits) for _ in range(6)),
                        otp_expires_at=timezone.now(),
                    )
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({'detail': 'Reset link has expired or is invalid.'}, status=400)

        log_audit(request, 'password_reset_confirmed', user=user)
        response = Response({'message': 'Password has been reset successfully. You can now log in.'})
        _clear_auth_cookies(response)
        response['Cache-Control'] = 'no-store'
        return response
