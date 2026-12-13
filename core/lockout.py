"""Apply the same sign-in limits to readers and staff."""

from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied

from . import throttle


class LockoutBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        # No request (e.g. a management command or the test client's login()) means no client
        # address to rate-limit, so only real HTTP sign-ins are throttled.
        if request is None:
            return super().authenticate(request, username=username, password=password, **kwargs)

        attempt = throttle.begin_login_attempt(request, username or kwargs.get("username") or "")
        if not attempt.allowed:
            raise PermissionDenied  # Django treats this as a failed sign-in and stops trying backends
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is not None:
            attempt.succeeded()
        return user
