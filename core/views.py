import time
from datetime import timedelta

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import catalogue, throttle
from .catalogue import summary as _catalogue_summary
from .forms import ContactMessageForm
from .context_processors import library_info
from .models import Book, Loan
from .search import local_suggestions, normalized_query, scope_urls, search_url

CATALOGUE_PAGE_SIZE = 24
CONTACT_COOLDOWN_SECONDS = 20


@never_cache
def home(request):
    Loan.objects.release_expired_holds()
    context = catalogue.home_shelves(library_info(request))
    return render(request, "core/home.html", catalogue.personalize(context, request.user.pk))


@require_GET
@never_cache
def explore(request):
    if request.GET.get("suggest") == "1":
        query = normalized_query(request.GET.get("q", ""))
        return JsonResponse({"query": query, "suggestions": local_suggestions(query)})
    if request.GET.get("source") == "world":
        from .discovery_views import explore_world
        return explore_world(request)
    context = catalogue.results(request.GET, CATALOGUE_PAGE_SIZE)
    catalogue.personalize(context, request.user.pk)
    source = context["filters"].source
    context["source"] = source
    context["catalogue_url"] = context["filters"].url(context["page_number"])
    context.update(scope_urls(context["q"], context["language"]))
    context["suggestions_url"] = reverse("explore") + "?suggest=1"
    context["external"] = None
    context["remote_url"] = ""
    if source == "all":
        from .discovery_views import world_context
        external_params = {
            "q": context["q"], "language": context["language"],
            "page": request.GET.get("external_page", "1"),
        }
        fetch_external = request.GET.get("partial") != "1" and request.GET.get("progressive") != "1"
        context["external"] = world_context(request, external_params, fetch=fetch_external)
        if context["q"]:
            context["remote_url"] = search_url(context["q"], source="world", language=context["language"], partial="1")
        context["external"]["catalogue_url"] = context["catalogue_url"]
    if request.GET.get("partial") == "1":
        try:
            first = min(context["first"], max(1, int(request.GET.get("first", context["first"]))))
        except ValueError:
            first = context["first"]
        return JsonResponse(
            {
                "source": source,
                "html": render_to_string("core/_book_cards.html", context, request=request),
                "total": context["total"],
                "first": context["first"],
                "last": context["last"],
                "next": context["next_url"] or None,
                "summary": _catalogue_summary(context["total"], first, context["last"]),
                "pills": context["pills"],
                "remote_url": context["remote_url"],
                "empty_kind": context["empty_kind"],
                "global_search_url": context["global_search_url"],
                "clear_filters_url": context["clear_filters_url"],
                "all_search_url": context["all_search_url"],
                "local_search_url": context["local_search_url"],
                "online_search_url": context["online_search_url"],
            }
        )
    context["catalogue_total"] = Book.objects.count()
    return render(request, "core/explore.html", context)


def about(request):
    Loan.objects.release_expired_holds()
    return render(request, "core/about.html", {"stats": catalogue.library_stats()})


def services(request):
    hours = library_info(request).hours
    return render(request, "core/services.html", {"hours": hours, "fine_per_day": settings.FINE_PER_DAY})


def contact(request):
    if request.method == "POST":
        # Bots fill the hidden field; pretend it worked and store nothing.
        if request.POST.get("website"):
            return redirect(f"{reverse('contact')}?sent=1")

        form = ContactMessageForm(request.POST)
        last = request.session.get("contact_last_sent", 0)
        if time.time() - last < CONTACT_COOLDOWN_SECONDS:
            form.add_error(None, _("Please wait before sending another message."))
            return render(request, "core/contact.html", {"form": form, "sent": False, "throttled": True})
        if form.is_valid():
            slot = throttle.acquire(
                "contact",
                throttle.make_key(throttle.client_ip(request)),
                settings.CONTACT_RATE_LIMIT,
                timedelta(minutes=settings.CONTACT_RATE_WINDOW_MINUTES),
            )
            if not slot.allowed:
                response = render(
                    request, "core/contact.html", {"form": form, "throttled": True}, status=429
                )
                response["Retry-After"] = str(slot.wait)
                return response
            try:
                form.save()
            except Exception:
                slot.release()
                raise
            request.session["contact_last_sent"] = time.time()
            return redirect(f"{reverse('contact')}?sent=1")
        return render(request, "core/contact.html", {"form": form, "sent": False})

    return render(
        request,
        "core/contact.html",
        {
            "form": ContactMessageForm(),
            "sent": request.GET.get("sent") == "1",
        },
    )
