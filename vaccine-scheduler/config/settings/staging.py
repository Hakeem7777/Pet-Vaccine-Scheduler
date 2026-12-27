"""Isolated staging settings. Never use production credentials here."""
import os
from django.core.exceptions import ImproperlyConfigured
from .production import *  # noqa: F401,F403

if os.getenv('PVC_STAGING_CONFIRM_ISOLATED') != 'yes':
    raise ImproperlyConfigured('Confirm the staging database and credentials are isolated first.')
if not os.getenv('DATABASE_URL', '').startswith(('postgres://', 'postgresql://')):
    raise ImproperlyConfigured('Staging requires a separate PostgreSQL database.')
if os.getenv('PAYPAL_MODE', 'sandbox') != 'sandbox':
    raise ImproperlyConfigured('Staging must use PayPal sandbox.')
if os.getenv('STRIPE_SECRET_KEY') and not os.environ['STRIPE_SECRET_KEY'].startswith('sk_test_'):
    raise ImproperlyConfigured('Staging must use a Stripe test secret key.')
if os.getenv('BREVO_API_KEY') or os.getenv('R2_ACCESS_KEY_ID'):
    raise ImproperlyConfigured('Production marketing and storage integrations must be disabled in staging.')
if not os.getenv('ALLOWED_HOSTS') or not os.getenv('FRONTEND_URL'):
    raise ImproperlyConfigured('Set the staging hostname and frontend URL explicitly.')

MIDDLEWARE = [*MIDDLEWARE, 'config.staging_middleware.NoIndexMiddleware']

# Access gate is required before enabling outbound email.
_access_user = os.getenv('PVC_STAGING_ACCESS_USER', '')
_access_password = os.getenv('PVC_STAGING_ACCESS_PASSWORD', '')
if _access_user or _access_password or os.getenv('RESEND_API_KEY') or os.getenv('STRIPE_SECRET_KEY'):
    if not _access_user or ':' in _access_user or len(_access_password) < 24:
        raise ImproperlyConfigured('Set staging access username and a unique password of at least 24 characters.')
    MIDDLEWARE = ['config.staging_middleware.StagingAccessMiddleware', *MIDDLEWARE]
if os.getenv('RESEND_API_KEY') and not os.getenv('PVC_STAGING_EMAIL_ALLOWLIST', '').strip():
    raise ImproperlyConfigured('Staging email requires a recipient allowlist.')

if os.getenv('STRIPE_SECRET_KEY'):
    if not os.getenv('STRIPE_PUBLISHABLE_KEY', '').startswith('pk_test_'):
        raise ImproperlyConfigured('Staging requires a Stripe test publishable key.')
    if not os.getenv('STRIPE_PRO_MONTHLY_PRICE_ID', '').startswith('price_'):
        raise ImproperlyConfigured('Set the sandbox recurring price ID.')
    if not os.getenv('STRIPE_WEBHOOK_SECRET', '').startswith('whsec_'):
        raise ImproperlyConfigured('Set the sandbox webhook signing secret.')
