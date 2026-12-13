"""Durable, bounded metadata cache with one shared, paced provider request.

Fresh hits do not update rows. Misses take short database leases, leave the
transaction, make at most one request, then commit normalized metadata. A busy
gate returns immediately; the caller decides when the human can try again.
"""

import copy
import hashlib
import json
import math
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from . import discovery_provider as provider
from .discovery_models import DiscoveryCacheEntry, DiscoveryProviderState


_CACHE_VERSION = 1
_PROVIDER = "openlibrary"


def _setting_int(name, default, minimum, maximum):
    try:
        value = int(getattr(settings, name, default))
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(minimum, min(maximum, value))


def _capacity():
    return _setting_int("DISCOVERY_CACHE_MAX_ENTRIES", 1500, 1, 10_000)


def _ttl():
    return _setting_int("DISCOVERY_CACHE_TTL_SECONDS", 43_200, 21_600, 86_400)


def _stale_age():
    return max(_ttl(), _setting_int("DISCOVERY_STALE_MAX_SECONDS", 604_800, 0, 2_592_000))


def _failure_ttl():
    return _setting_int("DISCOVERY_CACHE_FAILURE_TTL_SECONDS", 60, 5, 3600)


def _interval():
    try:
        value = float(getattr(settings, "DISCOVERY_MIN_INTERVAL_SECONDS", 1))
    except (TypeError, ValueError):
        value = 1
    return max(1.0, min(60.0, value)) if math.isfinite(value) else 1.0


def _key(kind, data):
    raw = json.dumps([_CACHE_VERSION, kind, data], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _work_key(work_id):
    return _key("work", work_id)


def _wait(until, now):
    return max(1, math.ceil((until - now).total_seconds())) if until and until > now else 0


def _fresh(entry, now):
    return bool(entry and entry.fetched_at and entry.expires_at and entry.expires_at > now)


def _usable_stale(entry, now):
    return bool(entry and entry.fetched_at and entry.stale_until and entry.stale_until > now)


@contextmanager
def _short_transaction():
    # SQLite has no NOWAIT row lock. Its busy timeout is temporarily kept short
    # so a cold discovery request cannot queue behind a long unrelated write.
    old_timeout = None
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            old_timeout = cursor.execute("PRAGMA busy_timeout").fetchone()[0]
            cursor.execute("PRAGMA busy_timeout = 250")
    try:
        with transaction.atomic():
            yield
    finally:
        if old_timeout is not None:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(f"PRAGMA busy_timeout = {int(old_timeout)}")
            except DatabaseError:
                pass


def _locked_state(now):
    DiscoveryProviderState.objects.get_or_create(provider=_PROVIDER, defaults={"next_request_at": now, "updated_at": now})
    rows = DiscoveryProviderState.objects
    if connection.features.has_select_for_update_nowait:
        rows = rows.select_for_update(nowait=True)
    else:
        rows = rows.select_for_update()
    return rows.get(pk=_PROVIDER)


def _unleased(now):
    return DiscoveryCacheEntry.objects.filter(Q(refresh_until__isnull=True) | Q(refresh_until__lte=now))


def _prune_locked(now, reserve=0, protected=()):
    rows = _unleased(now).exclude(key__in=protected)
    expired = rows.filter(
        Q(stale_until__lte=now)
        | (Q(fetched_at__isnull=True) & (Q(failure_until__isnull=True) | Q(failure_until__lte=now)))
    )
    deleted, _ = expired.delete()
    excess = DiscoveryCacheEntry.objects.count() + reserve - _capacity()
    if excess > 0:
        victims = list(rows.order_by("updated_at", "key").values_list("key", flat=True)[:excess])
        if victims:
            removed, _ = DiscoveryCacheEntry.objects.filter(key__in=victims).delete()
            deleted += removed
    return deleted, DiscoveryCacheEntry.objects.count() + reserve <= _capacity()


def prune_cache():
    """Remove unusable/oldest metadata and enforce the configured entry cap.

    Safe to call from the existing maintenance worker. A competing request owns
    the short gate first; returning zero is harmless because writes also prune.
    """
    if connection.in_atomic_block:
        return 0
    try:
        with _short_transaction():
            now = timezone.now()
            _locked_state(now)
            deleted, _ = _prune_locked(now)
            return deleted
    except DatabaseError:
        return 0


def _claim(key, kind):
    with _short_transaction():
        now = timezone.now()
        state = _locked_state(now)
        entry = DiscoveryCacheEntry.objects.filter(pk=key).first()
        if _fresh(entry, now):
            return {"entry": entry, "status": "cached"}
        if entry and _wait(entry.failure_until, now):
            return {"entry": entry, "status": "unavailable", "retry_after": _wait(entry.failure_until, now), "error": entry.last_error or "unavailable"}
        if _wait(state.cooldown_until, now):
            return {"entry": entry, "status": "unavailable", "retry_after": _wait(state.cooldown_until, now), "error": state.last_error or "unavailable"}
        if _wait(state.lease_until, now) or (entry and _wait(entry.refresh_until, now)):
            return {"entry": entry, "status": "busy", "retry_after": 1, "error": "refresh_in_progress"}
        if _wait(state.next_request_at, now):
            return {"entry": entry, "status": "busy", "retry_after": _wait(state.next_request_at, now), "error": "paced"}
        _, fits = _prune_locked(now, reserve=0 if entry else 1, protected=(key,))
        if not fits:
            return {"entry": entry, "status": "busy", "retry_after": 1, "error": "cache_busy"}
        token = uuid.uuid4()
        lease_until = now + timedelta(seconds=provider.timeout_seconds() * 2 + 5)
        if entry is None:
            entry = DiscoveryCacheEntry(key=key, kind=kind, created_at=now)
        entry.refresh_token = token
        entry.refresh_until = lease_until
        entry.updated_at = now
        entry.save()
        state.lease = token
        state.lease_until = lease_until
        state.last_request_at = now
        state.next_request_at = now + timedelta(seconds=_interval())
        state.updated_at = now
        state.save()
        return {"entry": entry, "status": "claimed", "token": token}


def _release(state, now):
    state.lease = None
    state.lease_until = None
    state.next_request_at = max(state.next_request_at, now + timedelta(seconds=_interval()))
    state.updated_at = now


def _warm_works_locked(payload, search_key, now):
    # One bulk read/write keeps the gate transaction short even for 24 results.
    books = payload.get("books", [])[:min(provider.PAGE_SIZE, max(0, _capacity() - 1))]
    candidates = {_work_key(book["work_id"]): book for book in books}
    existing = DiscoveryCacheEntry.objects.in_bulk(candidates)
    entries = []
    for key, book in candidates.items():
        old = existing.get(key)
        if old and _wait(old.refresh_until, now):
            continue
        old_book = old.payload.get("book") if old else None
        # Work previews share one snapshot across search filters. A newly found
        # public edition improves it; a later nonpublic selection must not hide
        # a public option still known within this snapshot's freshness window.
        upgrades_reading = book.get("readable") and not (old_book or {}).get("readable")
        if _fresh(old, now) and old_book and not upgrades_reading:
            continue
        entries.append(DiscoveryCacheEntry(
            key=key, kind="work", payload={"book": book}, fetched_at=now,
            expires_at=now + timedelta(seconds=_ttl()), stale_until=now + timedelta(seconds=_stale_age()),
            refresh_until=None, refresh_token=None, failure_until=None, last_error="", updated_at=now,
        ))
    if not entries:
        return
    keys = [entry.key for entry in entries]
    _, fits = _prune_locked(now, reserve=sum(key not in existing for key in keys), protected=(search_key, *keys))
    if fits:
        DiscoveryCacheEntry.objects.bulk_create(entries, update_conflicts=True, unique_fields=["key"], update_fields=[
            "kind", "payload", "fetched_at", "expires_at", "stale_until", "refresh_until",
            "refresh_token", "failure_until", "last_error", "updated_at",
        ])


def _write_success(key, kind, payload, token):
    try:
        with _short_transaction():
            now = timezone.now()
            state = _locked_state(now)
            if state.lease != token:
                return
            updated = DiscoveryCacheEntry.objects.filter(pk=key, refresh_token=token).update(
                payload=payload, fetched_at=now, expires_at=now + timedelta(seconds=_ttl()),
                stale_until=now + timedelta(seconds=_stale_age()), refresh_until=None,
                refresh_token=None, failure_until=None, last_error="", updated_at=now,
            )
            if updated and kind == "search":
                # A search response already includes the selected edition and
                # author names. Reuse it for detail pages instead of 24 lookups.
                _warm_works_locked(payload, key, now)
            _release(state, now)
            state.cooldown_until = None
            state.last_error = ""
            state.save()
            _prune_locked(now, protected=(key,))
    except DatabaseError:
        # The valid response can still be displayed; an expiring lease prevents
        # a cache write failure from turning subsequent calls into a burst.
        return


def _write_failure(key, token, error):
    try:
        with _short_transaction():
            now = timezone.now()
            state = _locked_state(now)
            if state.lease != token:
                return
            retry = max(_failure_ttl(), error.retry_after)
            DiscoveryCacheEntry.objects.filter(pk=key, refresh_token=token).update(
                refresh_until=None, refresh_token=None,
                failure_until=now + timedelta(seconds=retry),
                last_error=error.code, updated_at=now,
            )
            _release(state, now)
            state.cooldown_until = now + timedelta(seconds=retry)
            state.last_error = error.code
            state.save()
    except DatabaseError:
        return


def _result(kind, entry, fallback, status, retry_after=0, error="", payload=None):
    now = timezone.now()
    is_stale = status not in {"fresh", "cached"} and _usable_stale(entry, now)
    # A cached absence is useful while fresh; on an outage it cannot establish
    # that a book still does not exist.
    if is_stale and kind == "work" and not entry.payload.get("book"):
        is_stale = False
    if payload is None:
        payload = entry.payload if status == "cached" or is_stale else fallback
    result = copy.deepcopy(payload)
    if is_stale:
        status = "stale"
    elif kind == "work" and status in {"fresh", "cached"} and not result.get("book"):
        status = "not_found"
    result.update({
        "status": status, "retry_after": max(0, int(retry_after)), "error": error,
        "fetched_at": entry.fetched_at.isoformat() if entry and entry.fetched_at else None,
    })
    return result


def _get(key, kind, fallback, fetch):
    try:
        entry = DiscoveryCacheEntry.objects.filter(pk=key).first()
    except DatabaseError:
        return _result(kind, None, fallback, "unavailable", 5, "cache_unavailable")
    if _fresh(entry, timezone.now()):
        return _result(kind, entry, fallback, "cached")
    if not getattr(settings, "DISCOVERY_ENABLED", True):
        return _result(kind, entry, fallback, "unavailable", 60, "disabled")
    if connection.in_atomic_block:
        return _result(kind, entry, fallback, "busy", 1, "transaction_open")
    try:
        claim = _claim(key, kind)
    except DatabaseError:
        return _result(kind, entry, fallback, "busy", 1, "cache_busy")
    entry = claim.get("entry")
    if claim["status"] != "claimed":
        return _result(kind, entry, fallback, claim["status"], claim.get("retry_after", 0), claim.get("error", ""))
    try:
        payload = fetch()
    except provider.DiscoveryProviderError as exc:
        _write_failure(key, claim["token"], exc)
        return _result(kind, entry, fallback, "unavailable", max(_failure_ttl(), exc.retry_after), exc.code)
    _write_success(key, kind, payload, claim["token"])
    result = _result(kind, None, fallback, "fresh", payload=payload)
    result["fetched_at"] = timezone.now().isoformat()
    return result


def search(query, page=1, language="", readable_only=False):
    criteria = provider.normalize_search(query, page, language, readable_only)
    # Case-equivalent literal searches share metadata; keep presentation query
    # text from the current request rather than leaking a previous query string.
    data = {name: criteria[name] for name in ("page", "language", "readable_only")}
    data["expression"] = criteria["expression"].casefold()
    fallback = {
        "books": [], "total": 0, "page": criteria["page"], "page_size": provider.PAGE_SIZE,
        "has_next": False, "max_page": provider.MAX_PAGE, "truncated": False,
        "query": criteria["query"], "language": criteria["language"],
        "readable_only": criteria["readable_only"],
    }
    result = _get(_key("search", data), "search", fallback, lambda: provider.search_books(
        criteria["query"], criteria["page"], criteria["language"], criteria["readable_only"],
    ))
    result["query"] = criteria["query"]
    return result


def get_book(work_id):
    work_id = provider.validate_work_id(work_id)
    return _get(_work_key(work_id), "work", {"book": None}, lambda: {"book": provider.fetch_book(work_id)})


get_work = get_book
