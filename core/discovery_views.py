from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import catalogue, discovery_cache, discovery_provider
from .discovery_user_models import AcquisitionRequest, ExternalSavedBook
from .search import isbn_query, language_code, matching_words, scope_urls


def _url(query, language="", readable=False, page=1):
    params = {"source": "world"}
    if query:
        params["q"] = query
    if language:
        params["language"] = language
    if readable:
        params["readable"] = "1"
    if page > 1:
        params["page"] = page
    return reverse("explore") + "?" + urlencode(params)


def _personalize(books, member_id):
    books = [dict(book) for book in books]
    keys = [book["work_id"] for book in books]
    saved = set(ExternalSavedBook.objects.filter(member_id=member_id, work_id__in=keys).values_list("work_id", flat=True)) if member_id and keys else set()
    requested = dict(AcquisitionRequest.objects.filter(member_id=member_id, work_id__in=keys).values_list("work_id", "status")) if member_id and keys else {}
    for book in books:
        book["detail_url"] = reverse("discovery_book", args=[book["work_id"]])
        book["preview_url"] = book["detail_url"] + "?preview=1"
        book["author_display"] = " · ".join(book.get("authors", []))
        book["saved"] = book["work_id"] in saved
        book["requested_status"] = requested.get(book["work_id"], "")
    return books


def _provider_message(status, error=""):
    if error == "disabled" and status not in {"fresh", "cached", "stale"}:
        status = "disabled"
    return {
        "busy": _("The world catalogue is busy. Please try again in a moment."),
        "unavailable": _("The world catalogue is temporarily unavailable. Your library's books are still available."),
        "disabled": _("World catalogue access is currently turned off. You can still explore our shelves."),
        "stale": _("Showing saved catalogue information while the source is unavailable. Check current access on Open Library."),
    }.get(status, "")


def world_context(request, params=None, *, fetch=True):
    params = request.GET if params is None else params
    query = params.get("q", "").strip()
    language = params.get("language", "")
    language = language_code(language) or language
    readable = params.get("readable") == "1"
    page = params.get("page", "1")
    validation_error = ""
    try:
        if query:
            normalized = discovery_provider.normalize_search(query, page, language, readable)
            query, language, page = normalized["query"], normalized["language"], normalized["page"]
            result = discovery_cache.search(isbn_query(query) or query, page=page, language=language, readable_only=readable) if fetch else {
                "books": [], "total": 0, "status": "pending", "has_next": False, "retry_after": 0,
            }
        else:
            page = 1
            language = language if language in dict(discovery_provider.LANGUAGE_OPTIONS) else ""
            result = {"books": [], "total": 0, "status": "idle", "has_next": False, "retry_after": 0}
    except discovery_provider.DiscoveryValidationError:
        query, language, page = query[:120], "", 1
        validation_error = _("Use 2–120 characters, a supported language and a page between 1 and 200.")
        result = {"books": [], "total": 0, "status": "invalid", "has_next": False, "retry_after": 0}
    books = _personalize(result.get("books", []), request.user.pk)
    total = result.get("total", 0)
    if result["status"] == "idle":
        summary = _("Search by title, author or ISBN")
    elif result["status"] == "pending":
        summary = _("Searching beyond your library…")
    else:
        summary = ngettext("%(total)s title found", "%(total)s titles found", total) % {"total": total}
    context = {
        "source": "world", "q": query, "books": books, "total": total,
        "catalogue_url": _url(query, language, readable, page),
        "retry_url": _url(query, language, readable, page),
        "source_switch_q": query if params.get("q", "").strip() else "",
        "page_number": page, "page_size": discovery_provider.PAGE_SIZE,
        "next_url": _url(query, language, readable, page + 1) if result.get("has_next") else "",
        "prev_url": _url(query, language, readable, page - 1) if page > 1 else "",
        "summary": summary, "languages": discovery_provider.LANGUAGE_OPTIONS,
        "language": language, "readable_only": readable,
        "provider_status": result["status"], "provider_error": validation_error or _provider_message(result["status"], result.get("error", "")),
        "retry_after": result.get("retry_after", 0), "has_results": bool(books),
        "page_limited": page == discovery_provider.MAX_PAGE and total > page * discovery_provider.PAGE_SIZE,
        "response_status": 400 if validation_error else 200,
        "clear_filters_url": _url(query, readable=readable),
        "suggestions_url": reverse("explore") + "?suggest=1",
    }
    context.update(scope_urls(query, language))
    return context


@require_GET
@never_cache
def explore_world(request):
    context = world_context(request)
    books, page, total = context["books"], context["page_number"], context["total"]
    if request.GET.get("partial") == "1":
        response = JsonResponse({
            "source": "world",
            "html": render_to_string("core/_discovery_cards.html", context, request=request),
            "total": total, "first": (page - 1) * discovery_provider.PAGE_SIZE + 1 if books else 0,
            "last": (page - 1) * discovery_provider.PAGE_SIZE + len(books),
            "next": context["next_url"] or None, "prev": context["prev_url"] or None,
            "summary": context["summary"], "pills": [], "provider_status": context["provider_status"],
            "message": context["provider_error"], "retry_after": context["retry_after"],
        }, status=context["response_status"])
    else:
        response = render(request, "core/discover.html", context, status=context["response_status"])
    if context["retry_after"]:
        response["Retry-After"] = str(context["retry_after"])
    return response


@require_GET
@never_cache
def discovery_book(request, work_id):
    try:
        discovery_provider.validate_work_id(work_id)
        result = discovery_cache.get_book(work_id)
    except discovery_provider.DiscoveryValidationError:
        raise Http404 from None
    if result["status"] == "not_found":
        raise Http404
    book = result.get("book")
    if book:
        book = _personalize([book], request.user.pk)[0]
        related = matching_words(catalogue.with_stock(), book["title"], ("title",)).order_by("title", "pk")[:4]
    else:
        related = []
    acquisition = None
    if request.user.is_authenticated and book:
        record = AcquisitionRequest.objects.filter(member=request.user, work_id=work_id).select_related("matched_book").first()
        if record:
            acquisition = {"id": record.pk, "status": record.status, "status_label": record.get_status_display(), "matched_book": record.matched_book}
    context = {
        "book": book, "source": "world", "saved": bool(book and book.get("saved")),
        "acquisition": acquisition, "related_books": related,
        "provider_status": result["status"], "provider_error": _provider_message(result["status"], result.get("error", "")),
        "retry_after": result.get("retry_after", 0), "work_id": work_id,
        "retry_url": reverse("discovery_book", args=[work_id]),
    }
    catalogue.personalize(context, request.user.pk)
    template = "core/_discovery_preview.html" if request.GET.get("preview") == "1" else "core/discovery_book.html"
    response = render(request, template, context, status=200 if book else 503)
    if context["retry_after"]:
        response["Retry-After"] = str(context["retry_after"])
    return response
