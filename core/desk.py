from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import circulation
from .models import BookCopy, Loan, LoanEvent
from .search import matching_words, normalized_query


@staff_member_required
@permission_required("core.view_loan", raise_exception=True)
@never_cache
def desk(request):
    Loan.objects.release_expired_holds()
    today = timezone.localdate()
    pending = Q(return_date__isnull=True, picked_up_at__isnull=True)
    on_loan = Q(return_date__isnull=True, picked_up_at__isnull=False)
    late = on_loan & Q(due_date__lt=today)
    due = on_loan & Q(due_date=today)
    filters = {"pickup": pending, "out": on_loan, "late": late, "due": due}
    tab = request.GET.get("tab", "pickup")
    if tab not in filters:
        tab = "pickup"
    query = request.GET.get("q", "").strip()[:100]
    loans = Loan.objects.select_related("copy__book", "member")
    if query:
        loans = matching_words(loans, query, (
            "transaction_code", "copy__barcode", "copy__book__title", "borrower_first_name",
            "borrower_last_name", "borrower_phone", "member__first_name", "member__last_name",
            "member__email", "member__reader_profile__card_number", "member__reader_profile__phone",
        ))
        loans = loans.order_by(F("return_date").asc(nulls_first=True), "-pk")
    else:
        loans = loans.filter(filters[tab]).order_by(
            "hold_expires_at" if tab == "pickup" else "due_date", "pk"
        )
    counts = Loan.objects.aggregate(**{key: Count("pk", filter=value) for key, value in filters.items()})
    return render(request, "core/desk.html", {
        "counts": counts, "q": query, "tab": tab,
        "page": Paginator(loans, 12).get_page(request.GET.get("page")),
    })


@staff_member_required
@permission_required("core.view_bookcopy", raise_exception=True)
@never_cache
def inventory(request):
    Loan.objects.release_expired_holds()
    query = normalized_query(request.GET.get("q", ""))
    status = request.GET.get("tab", "all")
    choices = dict(BookCopy.STATUS_CHOICES)
    if status not in choices:
        status = "all"
    copies = BookCopy.objects.select_related("book").order_by("book__title", "barcode")
    if query:
        copies = matching_words(copies, query, ("barcode", "book__title", "location"))
    counts = dict(copies.order_by().values("status").annotate(total=Count("pk")).values_list("status", "total"))
    if status != "all":
        copies = copies.filter(status=status)
    return render(request, "core/inventory.html", {
        "q": query, "tab": status,
        "status_options": [("all", _("All copies"), sum(counts.values()))] + [(key, _(label), counts.get(key, 0)) for key, label in choices.items()],
        "page": Paginator(copies, 20).get_page(request.GET.get("page")),
    })


@staff_member_required
@permission_required("core.view_loan", raise_exception=True)
@never_cache
def activity(request):
    query = request.GET.get("q", "").strip()[:100]
    events = LoanEvent.objects.select_related("loan__copy__book", "actor")
    if query:
        events = events.filter(Q(loan__transaction_code__iexact=query) | Q(loan__copy__barcode__iexact=query))
    return render(request, "core/activity.html", {
        "q": query, "tab": "activity", "page": Paginator(events, 25).get_page(request.GET.get("page")),
    })


@staff_member_required
@permission_required(("core.view_loan", "core.change_loan"), raise_exception=True)
@require_POST
def handover(request, pk):
    loan = get_object_or_404(Loan, pk=pk)
    operation = request.POST.get("operation", "")
    try:
        if operation == "pickup" and loan.confirm_pickup(actor=request.user):
            messages.success(request, _("Pickup recorded. The return date is on the reader’s slip."))
        elif operation == "return" and loan.mark_returned(actor=request.user):
            messages.success(request, _("Return recorded. The copy is ready for the next reader."))
        else:
            messages.info(request, _("The record has changed. Check its current status."))
    except circulation.CirculationError as error:
        messages.error(request, str(error))
    query = request.POST.get("q", "").strip()[:100]
    tab = request.POST.get("tab", "pickup")
    return redirect(reverse("desk") + "?" + urlencode({"q": query} if query else {"tab": tab if tab in {"out", "late", "due"} else "pickup"}))
