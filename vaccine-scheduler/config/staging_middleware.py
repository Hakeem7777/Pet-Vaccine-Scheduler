class NoIndexMiddleware:
    """Discourage indexing staging pages; not an access-control mechanism."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response
