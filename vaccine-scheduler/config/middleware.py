"""
Custom security middleware.
"""
import logging
import re

from django.http import Http404

logger = logging.getLogger('security')


class SecurityBlockMiddleware:
    """
    Blocks requests to known-malicious or sensitive file paths.
    Returns 404 (not 403) to avoid confirming file existence.
    Logs all blocked attempts for monitoring.
    """

    BLOCKED_PATH_PATTERN = re.compile(
        r'(?:^/\.env'
        r'|^/\.git'
        r'|^/\.svn'
        r'|^/\.hg'
        r'|^/\.DS_Store'
        r'|/wp-login\.php'
        r'|/wp-admin'
        r'|/wp-content'
        r'|/wp-includes'
        r'|/wp-config\.php'
        r'|/xmlrpc\.php'
        r'|/wlwmanifest\.xml'
        r'|\.php(?:\?|$)'
        r'|\.asp(?:x)?(?:\?|$)'
        r'|\.jsp(?:\?|$)'
        r'|/cgi-bin'
        r'|^/\.htaccess'
        r'|^/\.htpasswd'
        r'|^/web\.config'
        r'|^/\.aws'
        r'|^/\.docker'
        r'|^/\.ssh'
        r'|^/\.bash_history'
        r'|^/\.npmrc'
        r'|^/\.pypirc'
        r'|/Dockerfile'
        r'|/docker-compose)',
        re.IGNORECASE,
    )

    BLOCKED_QUERY_PATTERN = re.compile(r'author=\d+', re.IGNORECASE)

    ALLOWED_PATHS = frozenset({
        '/.well-known/security.txt',
    })

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info

        if path in self.ALLOWED_PATHS:
            return self.get_response(request)

        if self.BLOCKED_PATH_PATTERN.search(path):
            self._log_blocked(request, 'blocked_path')
            raise Http404()

        query = request.META.get('QUERY_STRING', '')
        if query and self.BLOCKED_QUERY_PATTERN.search(query):
            self._log_blocked(request, 'blocked_query')
            raise Http404()

        return self.get_response(request)

    def _log_blocked(self, request, reason):
        # Never retain raw URLs, query parameters or arbitrary user-agent data
        # in probe logs. The reason is a fixed application-defined value.
        ip = self._get_ip(request)
        logger.warning("BLOCKED reason=%s method=%s", reason, request.method)

        try:
            from apps.accounts.audit import AuditLog
            AuditLog.objects.create(
                user=None,
                action='blocked_path',
                ip_address=ip,
                user_agent='',
                details={
                    'reason': reason,
                    'method': request.method,
                },
            )
        except Exception:
            pass

    @staticmethod
    def _get_ip(request):
        xff = request.META.get('HTTP_X_FORWARDED_FOR')
        if xff:
            return xff.split(',')[0].strip()
        return request.META.get('REMOTE_ADDR')


class PermissionsPolicyMiddleware:
    """
    Adds Permissions-Policy header to restrict browser feature access.
    Disables camera, microphone, payment, geolocation, USB, and magnetometer
    to reduce the attack surface of the application.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response['Permissions-Policy'] = (
            'camera=(), microphone=(), '
            'geolocation=(), usb=(), magnetometer=()'
        )
        return response


class BrowserSecurityMiddleware:
    """Headers for dynamic responses and the WhiteNoise-served SPA entrypoint.

    Resource restrictions are report-only until all integrations are verified.
    Do not override a document response's intentional SAMEORIGIN frame policy.
    """
    BASE_CSP = "base-uri 'self'; object-src 'none'; frame-ancestors 'none'"
    RESOURCE_CSP = (
        "default-src 'self'; "
        "script-src 'self' https://www.googletagmanager.com https://*.paypal.com "
        "https://*.paypalobjects.com https://js.stripe.com https://static.cloudflareinsights.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' data: https://fonts.gstatic.com; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https://*.google-analytics.com https://*.analytics.google.com "
        "https://www.googletagmanager.com https://*.paypal.com https://*.paypalobjects.com "
        "https://*.stripe.com https://cloudflareinsights.com; "
        "frame-src 'self' blob: https://*.paypal.com https://*.stripe.com; "
        "worker-src 'self' blob:; "
        "form-action 'self' https://*.paypal.com https://*.stripe.com; "
        + BASE_CSP
    )
    PERMISSIONS = (
        'camera=(), microphone=(), geolocation=(), usb=(), magnetometer=()'
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path_info
        mime = response.get('Content-Type', '').split(';', 1)[0].lower()
        is_html = mime in ('text/html', 'application/xhtml+xml')
        response.setdefault('X-Content-Type-Options', 'nosniff')
        response.setdefault('Permissions-Policy', self.PERMISSIONS)
        response.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        response.setdefault('X-Frame-Options', 'DENY')
        if is_html:
            response.setdefault('Content-Security-Policy', self.BASE_CSP)
            # Limit resource-policy evaluation to SPA pages, not Django admin.
            if not path.startswith(('/admin/', '/api/')):
                response.setdefault('Content-Security-Policy-Report-Only', self.RESOURCE_CSP)
            response['Cache-Control'] = 'private, no-store'
        if path == '/api' or path.startswith('/api/') or response.status_code in (401, 403):
            response['Cache-Control'] = 'private, no-store'
        if path.rstrip('/') in ('/reset-password', '/verify-email') or path.startswith('/api/auth/'):
            response['Referrer-Policy'] = 'no-referrer'
            response['Cache-Control'] = 'private, no-store'
        # Static JS/CSS/images keep their existing WhiteNoise cache policy.
        return response
