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
