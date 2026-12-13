"""Shared database quotas. Acquire a slot in autocommit before the action and release it on failure."""

import hashlib
import hmac
import math
import random
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import ThrottleEvent

LOGIN_USER_SCOPE = "login-user"  # attempts for one username from one address
LOGIN_IP_SCOPE = "login-ip"  # attempts from one address, whatever the username (password spraying)
BORROW_SCOPE = "guest-borrow"
REGISTER_SCOPE = "register"
RESET_IP_SCOPE = "reset-ip"  # password-reset requests from one address
RESET_EMAIL_SCOPE = "reset-email"  # password-reset requests for one mailbox (e-mail bombing)

_PRUNE_CHANCE = 0.02  # prune on roughly 1 in 50 writes


def client_ip(request) -> str:
    """Best-effort client address."""
    trusted = settings.TRUSTED_PROXY_COUNT
    if trusted > 0:
        hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]
        if len(hops) >= trusted:
            return hops[-trusted]
    return request.META.get("REMOTE_ADDR") or "unknown"


def make_key(*parts: str) -> str:
    """Keyed hash, so the table never stores a raw address, e-mail or mistyped password."""
    message = "\x1f".join(parts).encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()[:32]


def human_wait(seconds: int) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    return f"{minutes} minute{'' if minutes == 1 else 's'}"


def blocked_for(scope: str, key: str, limit: int, window: timedelta) -> int:
    """Read-only: seconds until one more action would be allowed, or 0 when under the limit."""
    if limit <= 0:
        return 0
    now = timezone.now()
    newest = list(
        ThrottleEvent.objects.filter(scope=scope, key=key, created_at__gt=now - window)
        .order_by("-created_at")
        .values_list("created_at", flat=True)[:limit]
    )
    if len(newest) < limit:
        return 0
    # The limit-th newest event is the one whose expiry frees a slot.
    return max(1, math.ceil((newest[-1] + window - now).total_seconds()))


class Reservation:
    """A slot taken in a rate limit. Keep it for an action that counts; ``release()`` it otherwise."""

    __slots__ = ("allowed", "wait", "_event_id")

    def __init__(self, allowed: bool, wait: int = 0, event_id=None):
        self.allowed = allowed
        self.wait = wait  # seconds until a slot frees up (only meaningful when refused)
        self._event_id = event_id

    def release(self) -> None:
        if self._event_id is not None:
            ThrottleEvent.objects.filter(pk=self._event_id).delete()
            self._event_id = None

    def __bool__(self):
        return self.allowed


def acquire(scope: str, key: str, limit: int, window: timedelta) -> Reservation:
    """Write the action down first, then check that it fits."""
    if limit <= 0:
        return Reservation(True)
    event = ThrottleEvent.objects.create(scope=scope, key=key)
    if random.random() < _PRUNE_CHANCE:
        prune()
    taken = ThrottleEvent.objects.filter(
        scope=scope, key=key, created_at__gt=timezone.now() - window
    ).count()
    if taken <= limit:
        return Reservation(True, event_id=event.pk)
    event.delete()  # a refused action must not stretch the lock
    return Reservation(False, wait=max(1, blocked_for(scope, key, limit, window)))


def clear(scope: str, key: str) -> None:
    ThrottleEvent.objects.filter(scope=scope, key=key).delete()


def retention() -> timedelta:
    longest = max(
        settings.LOGIN_LOCKOUT_MINUTES,
        settings.BORROW_RATE_WINDOW_MINUTES,
        settings.REGISTER_RATE_WINDOW_MINUTES,
        settings.PASSWORD_RESET_RATE_WINDOW_MINUTES,
        settings.CONTACT_RATE_WINDOW_MINUTES,
        getattr(settings, "MEMBER_RESERVATION_RATE_WINDOW_MINUTES", 60),
        24 * 60,
    )
    return timedelta(minutes=longest)


def prune() -> int:
    """Delete events that can no longer count towards any limit."""
    deleted, _ = ThrottleEvent.objects.filter(created_at__lt=timezone.now() - retention()).delete()
    return deleted


def _login_keys(request, username: str):
    ip = client_ip(request)
    return make_key(ip, username.strip().lower()), make_key(ip)


def login_lockout_seconds(request, username: str) -> int:
    """Read-only: is this client currently locked out? (used to choose the message to show)"""
    window = timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
    user_key, ip_key = _login_keys(request, username)
    return max(
        blocked_for(LOGIN_USER_SCOPE, user_key, settings.LOGIN_MAX_FAILURES, window),
        blocked_for(LOGIN_IP_SCOPE, ip_key, settings.LOGIN_MAX_FAILURES_PER_IP, window),
    )


class LoginAttempt:
    """One password check, reserved *before* the password is looked at.

    The attempt counts as a failure until ``succeeded()`` is called, so parallel guesses cannot
    sneak in ahead of the bookkeeping.
    """

    def __init__(self, allowed, wait, by_user, by_ip, user_key):
        self.allowed, self.wait = allowed, wait
        self._by_user, self._by_ip, self._user_key = by_user, by_ip, user_key

    def succeeded(self) -> None:
        # A correct password is not a failed attempt: the address keeps its other evidence (a valid
        # account cannot be used to wipe a password-spraying run) but this attempt is not counted,
        # and the failures recorded for this very username are forgotten.
        self._by_ip.release()
        clear(LOGIN_USER_SCOPE, self._user_key)


def begin_login_attempt(request, username: str) -> LoginAttempt:
    window = timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
    user_key, ip_key = _login_keys(request, username)
    by_user = acquire(LOGIN_USER_SCOPE, user_key, settings.LOGIN_MAX_FAILURES, window)
    by_ip = acquire(LOGIN_IP_SCOPE, ip_key, settings.LOGIN_MAX_FAILURES_PER_IP, window)
    if not (by_user.allowed and by_ip.allowed):
        by_user.release()  # refused attempts are not recorded at all
        by_ip.release()
        return LoginAttempt(False, max(by_user.wait, by_ip.wait), by_user, by_ip, user_key)
    return LoginAttempt(True, 0, by_user, by_ip, user_key)


def reserve_guest_borrow(request) -> Reservation:
    return acquire(
        BORROW_SCOPE,
        make_key(client_ip(request)),
        settings.BORROW_RATE_LIMIT,
        timedelta(minutes=settings.BORROW_RATE_WINDOW_MINUTES),
    )


def reserve_register(request) -> Reservation:
    return acquire(
        REGISTER_SCOPE,
        make_key(client_ip(request)),
        settings.REGISTER_RATE_LIMIT,
        timedelta(minutes=settings.REGISTER_RATE_WINDOW_MINUTES),
    )


def reserve_password_reset(request) -> Reservation:
    return acquire(
        RESET_IP_SCOPE,
        make_key(client_ip(request)),
        settings.PASSWORD_RESET_RATE_LIMIT,
        timedelta(minutes=settings.PASSWORD_RESET_RATE_WINDOW_MINUTES),
    )


def reserve_password_reset_email(email: str) -> Reservation:
    return acquire(
        RESET_EMAIL_SCOPE,
        make_key(email.strip().lower()),
        settings.PASSWORD_RESET_EMAIL_LIMIT,
        timedelta(minutes=settings.PASSWORD_RESET_RATE_WINDOW_MINUTES),
    )
