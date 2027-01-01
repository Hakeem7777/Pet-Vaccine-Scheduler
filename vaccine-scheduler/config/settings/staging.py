"""Isolated staging settings. Never use production credentials here."""
import os
from django.core.exceptions import ImproperlyConfigured
from .production import *  # noqa: F401,F403
from config.staging_safety import validate_staging_origins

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
# Only separate synthetic-data R2 buckets may be used on staging.
R2_EXPECTED_PRIVATE_BUCKET = 'petvaxcalendar-private-staging'
R2_EXPECTED_MIGRATION_SOURCE_BUCKET = 'petvaxcalendar-migration-staging'
if (R2_PRIVATE_BUCKET_NAME and R2_PRIVATE_BUCKET_NAME != R2_EXPECTED_PRIVATE_BUCKET
        or R2_MIGRATION_SOURCE_BUCKET_NAME and R2_MIGRATION_SOURCE_BUCKET_NAME != R2_EXPECTED_MIGRATION_SOURCE_BUCKET):
    raise ImproperlyConfigured('Use isolated staging document buckets.')
if not os.getenv('ALLOWED_HOSTS') or not os.getenv('FRONTEND_URL'):
    raise ImproperlyConfigured('Set the staging hostname and frontend URL explicitly.')

# Do not inherit production trusted origins when staging is served same-origin.
# Django accepts requests from its own origin without a trusted-origin entry.
if not os.getenv('CSRF_TRUSTED_ORIGINS', '').strip():
    CSRF_TRUSTED_ORIGINS = []
validate_staging_origins(ALLOWED_HOSTS, FRONTEND_URL, CSRF_TRUSTED_ORIGINS, CORS_ALLOWED_ORIGINS)
MIDDLEWARE.insert(1, 'config.staging_middleware.NoIndexMiddleware')

# Access gate is required before enabling outbound email.
_access_user = os.getenv('PVC_STAGING_ACCESS_USER', '')
_access_password = os.getenv('PVC_STAGING_ACCESS_PASSWORD', '')
if (_access_user or _access_password or os.getenv('RESEND_API_KEY')
        or os.getenv('STRIPE_SECRET_KEY') or os.getenv('PAYPAL_CLIENT_ID')
        or os.getenv('PAYPAL_CLIENT_SECRET') or os.getenv('PAYPAL_WEBHOOK_ID')):
    if not _access_user or ':' in _access_user or len(_access_password) < 24:
        raise ImproperlyConfigured('Set staging access username and a unique password of at least 24 characters.')
    # Keep security/HTTPS and no-index headers outside the access gate.
    MIDDLEWARE.insert(MIDDLEWARE.index('corsheaders.middleware.CorsMiddleware') + 1,
                      'config.staging_middleware.StagingAccessMiddleware')
if os.getenv('RESEND_API_KEY') and not os.getenv('PVC_STAGING_EMAIL_ALLOWLIST', '').strip():
    raise ImproperlyConfigured('Staging email requires a recipient allowlist.')

if os.getenv('STRIPE_SECRET_KEY'):
    if not os.getenv('STRIPE_PUBLISHABLE_KEY', '').startswith('pk_test_'):
        raise ImproperlyConfigured('Staging requires a Stripe test publishable key.')
    if not os.getenv('STRIPE_PRO_MONTHLY_PRICE_ID', '').startswith('price_'):
        raise ImproperlyConfigured('Set the sandbox recurring price ID.')
    if not os.getenv('STRIPE_WEBHOOK_SECRET', '').startswith('whsec_'):
        raise ImproperlyConfigured('Set the sandbox webhook signing secret.')
