from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from .forms import AccountDetailsForm
from .membership import member_balances, profile_for
from .models import FineSettlement, Loan, ReminderPreference, SavedBook, WaitEntry


@login_required
@never_cache
def account(request):
    member = request.user
    profile = profile_for(member)
    tab = request.GET.get("tab", "overview")
    if tab not in {"overview", "loans", "history", "saved", "profile", "requests"}:
        tab = "overview"
    if request.method == "POST":
        tab = "profile"
        form = AccountDetailsForm(request.POST, user=member)
        if form.is_valid():
            member.first_name = form.cleaned_data["first_name"]
            member.last_name = form.cleaned_data["last_name"]
            fields = ["first_name", "last_name"]
            if password := form.cleaned_data["new_password"]:
                member.set_password(password)
                fields.append("password")
            with transaction.atomic():
                member.save(update_fields=fields)
                profile.phone = form.cleaned_data["phone"]
                profile.save(update_fields=["phone", "updated_at"])
            if password:
                update_session_auth_hash(request, member)
            messages.success(request, _("Changes saved successfully."))
            return redirect(reverse("account") + "?tab=profile")
    else:
        form = AccountDetailsForm(
            user=member, initial={"first_name": member.first_name, "last_name": member.last_name, "phone": profile.phone}
        )

    Loan.objects.filter(member=member).release_expired_holds()
    today = timezone.localdate()
    loans = Loan.objects.filter(member=member).select_related("copy__book").prefetch_related("settlements")
    open_loans = list(loans.active().order_by("due_date", "pk"))
    for loan in open_loans:
        loan.overdue = loan.is_overdue(today)
        loan.due_soon = loan.is_on_loan and today <= loan.due_date <= today + timedelta(days=3)
        loan.fine_display = loan.calculate_fine(today)
    stats = loans.aggregate(
        total=Count("id", filter=Q(picked_up_at__isnull=False)),
        this_year=Count("id", filter=Q(picked_up_at__year=today.year)),
        recorded=Sum("fine_amount", filter=Q(return_date__isnull=False)),
    )
    stats.update(
        current=sum(loan.is_on_loan for loan in open_loans),
        holds=sum(loan.is_pending for loan in open_loans),
        overdue=sum(loan.overdue for loan in open_loans),
        fines=(stats.pop("recorded") or Decimal(0)) + sum(loan.fine_display for loan in open_loans),
    )
    stats.update(member_balances(member.pk))
    history = loans.filter(return_date__isnull=False).order_by("-return_date", "-pk")
    saved = SavedBook.objects.filter(member=member).select_related("book")
    ahead = (
        WaitEntry.objects.filter(book_id=OuterRef("book_id"), pk__lte=OuterRef("pk"), paused=False)
        .order_by()
        .values("book_id")
        .annotate(position=Count("pk"))
        .values("position")
    )
    queue = (
        WaitEntry.objects.filter(member=member).select_related("book").annotate(position=Subquery(ahead))
    )
    from .discovery_actions import account_discovery_context
    context = {
            "form": form,
            "profile": profile,
            "reader_profile": profile,
            "tab": tab,
            "stats": stats,
            "current_loans": open_loans,
            "queue": queue,
            "saved_preview": list(saved[:4]),
            "saved_count": saved.count(),
            "settlements": FineSettlement.objects.filter(loan__member=member).select_related("loan__copy__book").order_by("-created_at")[:12],
            "recent": history[:3],
            "history": Paginator(history, 12).get_page(request.GET.get("page"))
            if tab == "history"
            else None,
            "reminders_enabled": tab == "profile"
            and ReminderPreference.objects.filter(
                member=member, email=member.email, verified_at__isnull=False
            ).exists(),
            "saved_page": Paginator(saved, 12).get_page(request.GET.get("page"))
            if tab == "saved"
            else None,
        }
    context.update(account_discovery_context(request))
    return render(request, "core/account.html", context)
