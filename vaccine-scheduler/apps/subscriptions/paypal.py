import logging
from urllib.parse import urlsplit

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

PAYPAL_API_BASE = {
    'sandbox': 'https://api-m.sandbox.paypal.com',
    'live': 'https://api-m.paypal.com',
}


def _get_base_url():
    mode = getattr(settings, 'PAYPAL_MODE', 'sandbox')
    return PAYPAL_API_BASE.get(mode, PAYPAL_API_BASE['sandbox'])


def get_access_token():
    """Get PayPal OAuth2 access token using client credentials."""
    url = f"{_get_base_url()}/v1/oauth2/token"
    response = requests.post(
        url,
        auth=(settings.PAYPAL_CLIENT_ID, settings.PAYPAL_CLIENT_SECRET),
        data={'grant_type': 'client_credentials'},
        headers={'Accept': 'application/json'},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()['access_token']


def _auth_headers():
    token = get_access_token()
    return {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }


# --- Subscriptions (Pro Care Plan) ---

def create_subscription_for_attempt(plan_id, user, return_url, cancel_url, request_key):
    """Create a server-owned subscription with a persistent PayPal request ID."""
    headers = _auth_headers()
    headers['PayPal-Request-Id'] = str(request_key)
    headers['Prefer'] = 'return=representation'
    response = requests.post(
        f"{_get_base_url()}/v1/billing/subscriptions",
        headers=headers,
        json={
            'plan_id': plan_id,
            'quantity': '1',
            'custom_id': str(user.pk),
            'application_context': {
                'brand_name': 'PetVaxCalendar',
                'user_action': 'SUBSCRIBE_NOW',
                'shipping_preference': 'NO_SHIPPING',
                'return_url': return_url,
                'cancel_url': cancel_url,
            },
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def validated_approval_url(value):
    if not isinstance(value, str) or len(value) > 2000:
        return ''
    parts = urlsplit(value)
    allowed = {'www.sandbox.paypal.com', 'sandbox.paypal.com'} if getattr(settings, 'PAYPAL_MODE', 'sandbox') == 'sandbox' else {'www.paypal.com', 'paypal.com'}
    if parts.scheme == 'https' and parts.netloc in allowed and not parts.username and not parts.password:
        return value
    return ''


def approval_url_from_subscription(details):
    return next((url for link in details.get('links', []) if link.get('rel') == 'approve'
                 if (url := validated_approval_url(link.get('href')))), '')


def get_subscription_details(subscription_id):
    """Fetch subscription details from PayPal."""
    url = f"{_get_base_url()}/v1/billing/subscriptions/{subscription_id}"
    response = requests.get(url, headers=_auth_headers(), timeout=30)
    response.raise_for_status()
    return response.json()


def cancel_subscription(subscription_id, reason='Cancelled by user'):
    """Cancel a subscription via PayPal API."""
    url = f"{_get_base_url()}/v1/billing/subscriptions/{subscription_id}/cancel"
    response = requests.post(
        url,
        headers=_auth_headers(),
        json={'reason': reason},
        timeout=30,
    )
    response.raise_for_status()
    return True


# --- Refunds ---

def get_subscription_transactions(subscription_id, start_time, end_time):
    """Get transactions for a subscription within a date range."""
    url = f"{_get_base_url()}/v1/billing/subscriptions/{subscription_id}/transactions"
    params = {
        'start_time': start_time.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'end_time': end_time.strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    response = requests.get(url, headers=_auth_headers(), params=params, timeout=30)
    response.raise_for_status()
    return response.json()


def refund_capture(capture_id, amount=None, currency='USD'):
    """Refund a PayPal captured payment (v2 Payments API). Full refund if amount is None."""
    url = f"{_get_base_url()}/v2/payments/captures/{capture_id}/refund"
    body = {}
    if amount is not None:
        body['amount'] = {'value': str(amount), 'currency_code': currency}
    response = requests.post(url, headers=_auth_headers(), json=body, timeout=30)
    response.raise_for_status()
    return response.json()


def refund_sale(sale_id, amount=None, request_key=None):
    """Refund a PayPal sale (v1 Payments API — used by Subscriptions billing)."""
    url = f"{_get_base_url()}/v1/payments/sale/{sale_id}/refund"
    headers = _auth_headers()
    if request_key:
        headers['PayPal-Request-Id'] = str(request_key)
    body = {'amount': {'total': str(amount), 'currency': 'USD'}} if amount is not None else {}
    response = requests.post(url, headers=headers, json=body, timeout=30)
    response.raise_for_status()
    return response.json()


def retrieve_sale_refund(refund_id):
    response = requests.get(f"{_get_base_url()}/v1/payments/refund/{refund_id}",
                            headers=_auth_headers(), timeout=30)
    response.raise_for_status()
    return response.json()


# --- Webhook Verification ---

def verify_webhook_signature(headers, body, webhook_id=None):
    """Verify PayPal webhook signature authenticity."""
    url = f"{_get_base_url()}/v1/notifications/verify-webhook-signature"
    verify_data = {
        'auth_algo': headers.get('PAYPAL-AUTH-ALGO', ''),
        'cert_url': headers.get('PAYPAL-CERT-URL', ''),
        'transmission_id': headers.get('PAYPAL-TRANSMISSION-ID', ''),
        'transmission_sig': headers.get('PAYPAL-TRANSMISSION-SIG', ''),
        'transmission_time': headers.get('PAYPAL-TRANSMISSION-TIME', ''),
        'webhook_id': webhook_id or settings.PAYPAL_WEBHOOK_ID,
        'webhook_event': body,
    }
    try:
        response = requests.post(
            url,
            headers=_auth_headers(),
            json=verify_data,
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
        return result.get('verification_status') == 'SUCCESS'
    except Exception:
        logger.exception("PayPal webhook signature verification failed")
        return False
