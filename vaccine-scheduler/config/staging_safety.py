"""Checks for the existing same-origin, isolated staging deployment."""
from urllib.parse import urlsplit
from django.core.exceptions import ImproperlyConfigured

PRODUCTION_HOSTS = {
    'petvaxcalendar.com', 'www.petvaxcalendar.com', 'app.petvaxcalendar.com',
    'api.petvaxcalendar.com', 'pet-vaccine-scheduler.onrender.com',
}


def validate_staging_origins(allowed_hosts, frontend_url, csrf_origins, cors_origins):
    """Prevent production/wildcard host or origin configuration in staging."""
    hosts = {host.lower() for host in allowed_hosts}
    if (not hosts or any(not host or host.startswith('.') or '*' in host
                         or host in PRODUCTION_HOSTS or '/' in host
                         or ':' in host for host in hosts)):
        raise ImproperlyConfigured('Staging ALLOWED_HOSTS must contain exact non-production hostnames.')

    def validate_origin(value, label):
        try:
            url = urlsplit(value)
            valid = (url.scheme == 'https' and url.hostname in hosts
                     and url.port in (None, 443) and not url.username
                     and not url.password and not url.query and not url.fragment
                     and url.path in ('', '/'))
        except ValueError:
            valid = False
        if not valid:
            raise ImproperlyConfigured(f'{label} must be an exact HTTPS staging origin.')

    validate_origin(frontend_url, 'FRONTEND_URL')
    for origin in (*csrf_origins, *cors_origins):
        validate_origin(origin, 'Trusted browser origin')
