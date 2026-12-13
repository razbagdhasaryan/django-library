from decimal import Decimal
from uuid import uuid4

from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import circulation, incidents, ledger, membership
from .forms import CopyIncidentForm, ReaderProfileForm, SettlementForm, WalkInCheckoutForm
from .models import BookCopy, CopyIncident, FineSettlement, Loan, ReaderProfile
from .search import matching_words, normalized_query


def _reader_rows():
    charges = (
        Loan.objects.filter(member_id=OuterRef("pk"), return_date__isnull=False)
        .order_by().values("member_id").annotate(total=Sum("fine_amount") + Sum("compensation_amount")).values("total")
    )
    settled = (
        FineSettlement.objects.filter(loan__member_id=OuterRef("pk"))
        .order_by().values("loan__member_id").annotate(total=Sum("amount")).values("total")
    )
    field = DecimalField(max_digits=12, decimal_places=2)
    zero = Value(Decimal("0.00"), output_field=field)
    return User.objects.select_related("reader_profile").annotate(
        active_count=Count("loans", filter=Q(loans__return_date__isnull=True)),
        outstanding=Greatest(Coalesce(Subquery(charges, output_field=field), zero) - Coalesce(Subquery(settled, output_field=field), zero), zero),
    )


@staff_member_required
@permission_required(("core.view_readerprofile", "core.view_loan"), raise_exception=True)
@never_cache
def readers(request):
    q = normalized_query(request.GET.get("q", ""))
    status = request.GET.get("status", "all")
    rows = _reader_rows().order_by("last_name", "first_name", "pk")
    if q:
        rows = matching_words(rows, q, ("first_name", "last_name", "email", "reader_profile__phone", "reader_profile__card_number"))
    if status in {"active", "suspended"}:
        rows = rows.filter(Q(reader_profile__status=status) | (Q(reader_profile__isnull=True) if status == "active" else Q(pk__in=[])))
    elif status == "unverified":
        rows = rows.filter(reader_profile__verified_at__isnull=True)
    else:
        status = "all"
    page = Paginator(rows, 15).get_page(request.GET.get("page"))
    members = list(page.object_list)
    for member in members:
        if not hasattr(member, "reader_profile"):
            member.reader_profile = membership.profile_for(member)
    page.object_list = members
    counts = {
        "all": User.objects.count(), "active": User.objects.exclude(reader_profile__status="suspended").count(),
        "suspended": ReaderProfile.objects.filter(status="suspended").count(),
        "unverified": User.objects.filter(reader_profile__verified_at__isnull=True).count(),
    }
    return render(request, "core/readers.html", {"page": page, "q": q, "status": status, "counts": counts, "tab": "readers"})


def _detail_context(member, form=None):
    profile = membership.profile_for(member)
    loans = Loan.objects.filter(member=member).select_related("copy__book").prefetch_related("settlements")
    current = list(loans.active().order_by("due_date", "pk"))
    history = loans.filter(return_date__isnull=False).order_by("-return_date", "-pk")
    return {
        "member": member, "profile": profile, "form": form or ReaderProfileForm(instance=profile),
        "current_loans": current, "history_queryset": history,
        "settlements": FineSettlement.objects.filter(loan__member=member).select_related("loan__copy__book", "actor")[:30],
        "incidents": CopyIncident.objects.filter(loan__member=member).select_related("copy__book", "actor", "replacement_loan")[:20],
        "balances": membership.member_balances(member.pk), "settlement_form": SettlementForm(), "tab": "readers",
    }


def _render_detail(request, member, form=None, status=200):
    context = _detail_context(member, form)
    history = Paginator(context.pop("history_queryset"), 12).get_page(request.GET.get("page"))
    rows = list(history.object_list)
    for loan in rows:
        loan.settlement_key = uuid4()
    history.object_list = rows
    context["history"] = history
    return render(request, "core/reader_detail.html", context, status=status)


@staff_member_required
@permission_required(("core.view_readerprofile", "core.view_loan"), raise_exception=True)
@never_cache
def reader_detail(request, pk):
    member = get_object_or_404(User, pk=pk)
    Loan.objects.filter(member=member).release_expired_holds()
    return _render_detail(request, member)


@staff_member_required
@permission_required(("core.view_readerprofile", "core.change_readerprofile", "core.view_loan"), raise_exception=True)
@require_POST
def reader_update(request, pk):
    member = get_object_or_404(User, pk=pk)
    form = ReaderProfileForm(request.POST, instance=membership.profile_for(member))
    if not form.is_valid():
        return _render_detail(request, member, form, status=400)
    profile = membership.update_profile(member.pk, form.cleaned_data)
    LogEntry.objects.log_actions(
        user_id=request.user.pk, queryset=ReaderProfile.objects.filter(pk=profile.pk),
        action_flag=CHANGE, change_message=[{"changed": {"fields": list(form.changed_data)}}],
    )
    messages.success(request, _("Reader membership updated."))
    return redirect("reader_detail", pk=pk)


@staff_member_required
@permission_required(("core.add_loan", "core.view_loan"), raise_exception=True)
@never_cache
def walkin_checkout(request):
    form = WalkInCheckoutForm(request.POST if request.method == "POST" else None, initial={
        "copy_code": request.GET.get("copy", ""), "reader": request.GET.get("reader", ""),
    })
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        copy = BookCopy.objects.filter(barcode__iexact=data["copy_code"]).first()
        member = None
        if copy is None:
            form.add_error("copy_code", _("No copy has this barcode."))
        if data["reader"]:
            matches = User.objects.filter(Q(email__iexact=data["reader"]) | Q(reader_profile__card_number__iexact=data["reader"]))
            if matches.count() != 1:
                form.add_error("reader", _("Enter one reader's exact card number or email address."))
            else:
                member = matches.first()
                profile = membership.profile_for(member)
                data["first_name"], data["last_name"] = member.first_name, member.last_name
                data["phone"] = data["phone"] or profile.phone
        if not form.errors:
            Loan.objects.filter(copy=copy).release_expired_holds()
            try:
                loan = circulation.checkout(
                    copy.pk, member.pk if member else None, data["first_name"], data["last_name"], data["phone"], actor=request.user,
                )
            except circulation.CirculationError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, _("Checkout recorded. Give the reader their return slip."))
                return redirect("borrow_slip", token=loan.borrow_token)
    return render(request, "core/checkout.html", {"form": form, "tab": "checkout"})


@staff_member_required
@permission_required(("core.add_finesettlement", "core.view_loan"), raise_exception=True)
@require_POST
def settle_loan(request, pk):
    loan = get_object_or_404(Loan, pk=pk)
    form = SettlementForm(request.POST)
    if form.is_valid():
        try:
            entry, created = ledger.settle(loan.pk, actor=request.user, **form.cleaned_data)
        except ledger.LedgerError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("Settlement recorded.") if created else _("This settlement was already recorded."))
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    if loan.member_id and request.user.has_perm("core.view_readerprofile"):
        return redirect("reader_detail", pk=loan.member_id)
    return redirect("borrow_slip", token=loan.borrow_token)


@staff_member_required
@permission_required(("core.change_bookcopy", "core.change_loan", "core.view_loan"), raise_exception=True)
@never_cache
def copy_incident(request, pk):
    copy = get_object_or_404(BookCopy.objects.select_related("book"), pk=pk)
    form = CopyIncidentForm(request.POST if request.method == "POST" else None, initial={
        "idempotency_key": uuid4(), "action": "restored" if copy.status in {"lost", "damaged"} else "damaged",
    })
    if request.method == "POST" and form.is_valid():
        try:
            incident, created = incidents.record_incident(copy.pk, actor=request.user, **form.cleaned_data)
        except incidents.IncidentError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, _("Copy incident recorded.") if created else _("This incident was already recorded."))
            if incident.replacement_loan_id:
                messages.info(request, _("An available copy was reserved for the affected reader. Their pickup deadline is unchanged."))
            return redirect("inventory")
    return render(request, "core/incident.html", {
        "copy": copy, "form": form, "loan": Loan.objects.active().filter(copy=copy).select_related("member").first(),
        "incidents": copy.incidents.select_related("actor", "replacement_loan")[:20], "tab": "inventory",
    })
