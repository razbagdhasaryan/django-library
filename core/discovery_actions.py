import unicodedata
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, Value, When
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode, url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .discovery_user_models import ACCESS_CHOICES, AcquisitionRequest, ExternalSavedBook
from .models import Book
from .search import matching_words, normalized_query


class DiscoveryActionError(Exception):
    def __init__(self, message, *, status=400, retry_after=0):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def canonical_work_id(value):
    from .discovery_provider import DiscoveryValidationError, validate_work_id

    value = str(value).strip().upper()
    try:
        return validate_work_id(value)
    except DiscoveryValidationError:
        raise DiscoveryActionError(_("Choose a valid Open Library work.")) from None


def _snapshot_text(value, limit):
    value = "".join(" " if unicodedata.category(char).startswith("C") else char for char in value)
    return " ".join(value.split())[:limit]


def provider_snapshot(work_id):
    from .discovery_cache import get_book

    result = get_book(work_id)
    book = result.get("book")
    if not book:
        raise DiscoveryActionError(
            _("We could not verify this title right now. Please try again shortly."),
            status=404 if result.get("status") == "not_found" else 503,
            retry_after=max(0, int(result.get("retry_after") or 0)),
        )
    if book.get("work_id") != work_id or not isinstance(book.get("title"), str) or not book["title"].strip():
        raise DiscoveryActionError(_("The catalogue returned an incomplete title. Please try again later."), status=503)
    title = _snapshot_text(book["title"], 255)
    if not title:
        raise DiscoveryActionError(_("The catalogue returned an incomplete title. Please try again later."), status=503)
    authors = book.get("authors") if isinstance(book.get("authors"), list) else []
    authors = [_snapshot_text(name, 120) for name in authors if isinstance(name, str)][:8]
    authors = [name for name in authors if name]
    year = book.get("first_publish_year", book.get("year"))
    cover_id = book.get("cover_id")
    return {
        "work_id": work_id, "source": "openlibrary", "title": title,
        "authors": authors,
        "first_publish_year": year if isinstance(year, int) and not isinstance(year, bool) and 1 <= year <= 9999 else None,
        "cover_id": cover_id if isinstance(cover_id, int) and not isinstance(cover_id, bool) and 0 < cover_id < 2**63 else None,
        "ebook_access": book.get("ebook_access") if book.get("ebook_access") in dict(ACCESS_CHOICES) else "unknown",
    }


def _active_member(member_id, *, lock=False):
    members = get_user_model().objects
    if lock:
        members = members.select_for_update()
    member = members.filter(pk=member_id, is_active=True).first()
    if member is None:
        raise PermissionDenied
    return member


def _save_capacity(member_id):
    limit = getattr(settings, "EXTERNAL_SAVED_LIMIT", 200)
    if limit > 0 and ExternalSavedBook.objects.filter(member_id=member_id).count() >= limit:
        raise DiscoveryActionError(_("Your saved list is full. Remove a title before saving another."), status=409)


def save_external_book(member_id, work_id):
    work_id = canonical_work_id(work_id)
    _active_member(member_id)
    existing = ExternalSavedBook.objects.filter(member_id=member_id, work_id=work_id).first()
    if existing:
        return existing, False
    _save_capacity(member_id)
    snapshot = provider_snapshot(work_id)
    with transaction.atomic():
        _active_member(member_id, lock=True)
        existing = ExternalSavedBook.objects.filter(member_id=member_id, work_id=work_id).first()
        if existing:
            return existing, False
        _save_capacity(member_id)
        return ExternalSavedBook.objects.create(member_id=member_id, **snapshot), True


def remove_external_book(member_id, work_id):
    work_id = canonical_work_id(work_id)
    with transaction.atomic():
        _active_member(member_id, lock=True)
        removed, _details = ExternalSavedBook.objects.filter(member_id=member_id, work_id=work_id).delete()
        return bool(removed)


def _request_capacity(member_id):
    requests = AcquisitionRequest.objects.filter(member_id=member_id)
    daily_limit = getattr(settings, "ACQUISITION_DAILY_LIMIT", 20)
    since = timezone.now() - timedelta(days=1)
    recent = requests.filter(created_at__gt=since)
    if daily_limit > 0 and recent.count() >= daily_limit:
        first = recent.order_by("created_at").first()
        wait = max(1, int((first.created_at + timedelta(days=1) - timezone.now()).total_seconds()) + 1)
        raise DiscoveryActionError(_("You have reached today's title request limit. Please try again later."), status=429, retry_after=wait)
    open_limit = getattr(settings, "ACQUISITION_OPEN_LIMIT", 20)
    if open_limit > 0 and requests.filter(status__in=["pending", "reviewing"]).count() >= open_limit:
        raise DiscoveryActionError(_("Please wait for the library to review your open requests before adding more."), status=409)


def request_external_title(member_id, work_id):
    work_id = canonical_work_id(work_id)
    _active_member(member_id)
    existing = AcquisitionRequest.objects.filter(member_id=member_id, work_id=work_id).first()
    if existing:
        return existing, False
    _request_capacity(member_id)
    snapshot = provider_snapshot(work_id)
    with transaction.atomic():
        _active_member(member_id, lock=True)
        existing = AcquisitionRequest.objects.filter(member_id=member_id, work_id=work_id).first()
        if existing:
            return existing, False
        _request_capacity(member_id)
        return AcquisitionRequest.objects.create(member_id=member_id, **snapshot), True


def update_acquisition(request_id, *, actor, status, staff_note, matched_book_id, revision):
    if not actor.is_active or not actor.is_staff or not actor.has_perms(["core.view_acquisitionrequest", "core.change_acquisitionrequest"]):
        raise PermissionDenied
    if status not in AcquisitionRequest.Status.values:
        raise DiscoveryActionError(_("Choose a valid request status."))
    staff_note = staff_note.strip()
    if len(staff_note) > 2000:
        raise DiscoveryActionError(_("Keep staff notes within 2,000 characters."))
    try:
        revision = int(revision)
        if revision < 1:
            raise ValueError
    except (TypeError, ValueError):
        raise DiscoveryActionError(_("Reload the request before updating it.")) from None
    matched_id = None
    if status == "fulfilled":
        try:
            matched_id = int(matched_book_id)
        except (ValueError, TypeError):
            raise DiscoveryActionError(_("Choose the matching title already in the local catalogue.")) from None
    with transaction.atomic():
        record = get_object_or_404(AcquisitionRequest.objects.select_for_update(), pk=request_id)
        matched = Book.objects.select_for_update().filter(pk=matched_id).first() if matched_id is not None else None
        if status == "fulfilled" and matched is None:
            raise DiscoveryActionError(_("The selected catalogue title no longer exists."))
        desired_book = matched.pk if matched else None
        if (record.status, record.staff_note, record.matched_book_id) == (status, staff_note, desired_book):
            return record, False
        if record.revision != revision:
            raise DiscoveryActionError(_("Another staff member changed this request. Reload it before saving."), status=409)
        if record.status in {"fulfilled", "declined"} and status not in {record.status, "reviewing"}:
            raise DiscoveryActionError(_("Reopen the request for review before making a different decision."), status=409)
        record.status, record.staff_note, record.matched_book = status, staff_note, matched
        record.handled_by, record.handled_at = actor, timezone.now()
        record.revision += 1
        record.save(update_fields=["status", "staff_note", "matched_book", "handled_by", "handled_at", "revision", "updated_at"])
        return record, True


def _next(request, fallback):
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return next_url
    return fallback


def _response(request, location, message, *, data=None, error=None):
    if "application/json" in request.headers.get("Accept", ""):
        payload = {"ok": error is None, "message": str(message), **(data or {})}
        if error:
            payload["errors"] = {"__all__": [str(message)]}
        response = JsonResponse(payload, status=error.status if error else 200)
    else:
        (messages.error if error else messages.success)(request, message)
        response = redirect(location)
    if error and error.retry_after:
        response["Retry-After"] = str(error.retry_after)
    return response


def _reader_login_required(view):
    protected = login_required(view)

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated and "application/json" in request.headers.get("Accept", ""):
            next_url = _next(request, reverse("account") + "?tab=saved")
            return JsonResponse({
                "ok": False, "message": _("Sign in to save or request a title."),
                "login_url": reverse("login") + "?" + urlencode({"next": next_url}),
            }, status=401)
        return protected(request, *args, **kwargs)

    return wrapped


@_reader_login_required
@require_POST
def external_save(request, work_id):
    action = request.POST.get("action", "save")
    if action not in {"save", "remove"}:
        return HttpResponseBadRequest()
    fallback = reverse("account") + "?tab=saved"
    location = _next(request, fallback)
    try:
        if action == "remove":
            changed = remove_external_book(request.user.pk, work_id)
            message = _("Title removed from your saved list.")
        else:
            _saved, changed = save_external_book(request.user.pk, work_id)
            message = _("Title saved to your reading list.")
    except DiscoveryActionError as error:
        return _response(request, location, str(error), error=error)
    return _response(request, location, message, data={"saved": action == "save", "changed": changed})


@_reader_login_required
@require_POST
def request_title(request, work_id):
    location = _next(request, reverse("account") + "?tab=saved")
    try:
        record, created = request_external_title(request.user.pk, work_id)
    except DiscoveryActionError as error:
        return _response(request, location, str(error), error=error)
    message = _("Your title request has been sent to the library.") if created else _("This title is already in your request history.")
    return _response(request, location, message, data={"requested": True, "request_id": record.pk, "status": record.status, "created": created})


def account_discovery_context(request):
    saved = ExternalSavedBook.objects.filter(member=request.user)
    saved_paginator = Paginator(saved, 12)
    requests = AcquisitionRequest.objects.filter(member=request.user).select_related("matched_book")
    page = Paginator(requests, 12).get_page(request.GET.get("request_page"))
    page.object_list = [{
        "id": item.pk, "work_id": item.work_id, "title": item.title, "authors": item.authors,
        "author_display": item.author_display, "status": item.status, "status_label": item.get_status_display(),
        "created_at": item.created_at, "source_url": item.source_url,
        "matched_book": {"id": item.matched_book_id, "title": item.matched_book.title, "url": reverse("book_detail", args=[item.matched_book_id])} if item.matched_book_id else None,
    } for item in page.object_list]
    return {
        "digital_saved_preview": list(saved[:4]),
        "external_saved_page": saved_paginator.get_page(request.GET.get("digital_page")),
        "acquisition_page": page, "external_saved_count": saved_paginator.count,
        "acquisition_open_count": requests.filter(status__in=["pending", "reviewing"]).count(),
    }


@staff_member_required
@permission_required("core.view_acquisitionrequest", raise_exception=True)
@never_cache
def acquisition_requests(request):
    records = AcquisitionRequest.objects.select_related("member", "matched_book", "handled_by")
    counts = {status: 0 for status in AcquisitionRequest.Status.values}
    counts.update(dict(records.values("status").annotate(total=Count("pk")).values_list("status", "total")))
    status = request.GET.get("status", "pending")
    if status in AcquisitionRequest.Status.values:
        records = records.filter(status=status)
    else:
        status = "all"
    query = normalized_query(request.GET.get("q", ""))
    if query:
        records = matching_words(records, query, ("title", "work_id", "member__email", "member__first_name", "member__last_name"))
    page = Paginator(records.order_by("created_at", "pk"), 20).get_page(request.GET.get("page"))
    rows = list(page.object_list)
    words_by_id = {item.pk: " ".join(item.title.split()[:3]) for item in rows}
    candidates = Book.objects.none()
    for words in set(words_by_id.values()):
        if words:
            candidates = candidates | matching_words(Book.objects.all(), words, ("title", "author"))
    titles = [item.title for item in rows]
    candidates = list(candidates.annotate(exact_match=Case(When(title__in=titles, then=Value(0)), default=Value(1))).order_by("exact_match", "title", "pk").values("id", "title", "author")[:200])
    for item in rows:
        terms = words_by_id[item.pk].casefold().split()
        matches = [book for book in candidates if all(term in (book["title"] + " " + book["author"]).casefold() for term in terms)][:8]
        if item.matched_book_id and not any(book["id"] == item.matched_book_id for book in matches):
            matches.insert(0, {"id": item.matched_book_id, "title": item.matched_book.title, "author": item.matched_book.author})
        item.local_matches = matches
    page.object_list = rows
    return render(request, "core/acquisition_requests.html", {
        "page": page, "counts": counts, "status": status, "status_options": AcquisitionRequest.Status.choices,
        "q": query, "tab": "requests", "has_change_permission": request.user.has_perm("core.change_acquisitionrequest"),
    })


@staff_member_required
@permission_required(("core.view_acquisitionrequest", "core.change_acquisitionrequest"), raise_exception=True)
@require_POST
def acquisition_update(request, pk):
    try:
        _record, changed = update_acquisition(pk, actor=request.user, status=request.POST.get("status", ""), staff_note=request.POST.get("staff_note", ""), matched_book_id=request.POST.get("matched_book_id"), revision=request.POST.get("revision"))
    except DiscoveryActionError as error:
        return _response(request, reverse("acquisition_requests"), str(error), error=error)
    return _response(request, reverse("acquisition_requests"), _("Request updated.") if changed else _("The request is already up to date."))
