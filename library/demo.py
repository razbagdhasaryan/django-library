"""Read-only portfolio mode for a separate synthetic public database."""
from django.conf import settings
from django.http import HttpResponseForbidden


class PublicDemoReadOnlyMiddleware:
    PRIVATE_PREFIXES = ('/admin/', '/desk/', '/account/', '/login/', '/register/', '/logout/',
                        '/password-reset/', '/borrow/', '/process-borrow/', '/api/v1/me/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.PUBLIC_DEMO_READ_ONLY:
            path = request.path_info
            if any(path == prefix.rstrip('/') or path.startswith(prefix) for prefix in self.PRIVATE_PREFIXES):
                return HttpResponseForbidden('This public portfolio demo is read-only. Run the local demo for reader and staff actions.')
            if request.method not in ('GET', 'HEAD', 'OPTIONS') and not (path == '/language/setlang/' and request.method == 'POST'):
                return HttpResponseForbidden('This public portfolio demo does not accept changes.')
        return self.get_response(request)
