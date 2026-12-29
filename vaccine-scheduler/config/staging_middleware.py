class NoIndexMiddleware:
    """Discourage indexing staging pages; not an access-control mechanism."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response


class StagingAccessMiddleware:
    """Staging-only HTTP Basic gate, independent of application accounts."""
    def __init__(self, get_response):
        import os
        self.get_response = get_response
        self.username = os.environ['PVC_STAGING_ACCESS_USER']
        self.password = os.environ['PVC_STAGING_ACCESS_PASSWORD']

    def __call__(self, request):
        import base64
        import binascii
        import secrets
        from django.http import HttpResponse

        # Render health checks carry no credentials. Exempt only this endpoint.
        if request.path == '/api/health/' and request.method in ('GET', 'HEAD'):
            return self.get_response(request)
        # Only the exact Stripe POST endpoint may bypass the browser gate.
        # The view independently validates the raw-body Stripe signature.
        from django.conf import settings
        if (request.path == '/api/subscriptions/stripe/webhook/'
                and request.method == 'POST'
                and settings.STRIPE_WEBHOOK_SECRET
                and request.headers.get('Stripe-Signature')):
            return self.get_response(request)
        if (request.path == '/api/subscriptions/webhook/'
                and request.method == 'POST'
                and settings.PAYPAL_MODE == 'sandbox'
                and settings.PAYPAL_WEBHOOK_ID
                and all(request.headers.get(header) for header in (
                    'Paypal-Auth-Algo', 'Paypal-Cert-Url', 'Paypal-Transmission-Id',
                    'Paypal-Transmission-Sig', 'Paypal-Transmission-Time'))):
            return self.get_response(request)
        try:
            scheme, encoded = request.headers.get('Authorization', '').split(' ', 1)
            if scheme.lower() != 'basic':
                raise ValueError
            supplied = base64.b64decode(encoded, validate=True)
            expected = (self.username + ':' + self.password).encode('utf-8')
            if secrets.compare_digest(supplied, expected):
                return self.get_response(request)
        except (ValueError, binascii.Error):
            pass
        response = HttpResponse('Private staging environment', status=401)
        response['WWW-Authenticate'] = 'Basic realm="PetVaxCalendar staging", charset="UTF-8"'
        response['Cache-Control'] = 'no-store'
        return response
