from io import BytesIO
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import catalogue, circulation, throttle
from .barcode_utils import barcode_payload, render_barcode_png, render_borrow_slip_pdf
from .forms import BorrowForm
from .models import Book, CopyIncident, Loan, SavedBook, WaitEntry


def can_manage(request, loan):
    if loan.member_id:
        return loan.member_id == request.user.pk
    tokens = set(request.session.get("borrow_tokens", []))
    if str(loan.borrow_token) in tokens:
        return True
    if not tokens:
        return False
    current, visited = loan.pk, set()
    for _depth in range(64):
        if current in visited:
            return False
        visited.add(current)
        previous = CopyIncident.objects.filter(replacement_loan_id=current).values(
            "loan_id", "loan__borrow_token", "loan__member_id"
        ).first()
        if not previous or previous["loan__member_id"]:
            return False
        if str(previous["loan__borrow_token"]) in tokens:
            return True
        current = previous["loan_id"]
    return False


def private_loan(request, token):
    loan = get_object_or_404(Loan.objects.select_related("copy__book").prefetch_related("settlements"), borrow_token=token)
    if not (can_manage(request, loan) or (request.user.is_staff and request.user.has_perm("core.view_loan"))):
        raise Http404
    return loan


def detail_context(request, book, form=None, show_form=False):
    available = book.available_copies
    waiting = WaitEntry.objects.filter(book=book)
    member_id = request.user.pk
    profile = getattr(request.user, "reader_profile", None) if member_id else None
    my_entry = waiting.filter(member_id=member_id).first() if member_id else None
    my_loan = (
        Loan.objects.active().filter(member_id=member_id, copy__book=book).first() if member_id else None
    )
    if not member_id:
        my_loan = (
            Loan.objects.active()
            .filter(
                member__isnull=True,
                copy__book=book,
                borrow_token__in=request.session.get("borrow_tokens", []),
            )
            .first()
        )
        if my_loan is None and request.session.get("borrow_tokens"):
            my_loan = next((candidate for candidate in Loan.objects.active().filter(
                member__isnull=True, copy__book=book,
            ) if can_manage(request, candidate)), None)
    queued = waiting.filter(paused=False)
    context = {
        "book": book,
        "related_books": catalogue.related_books(book),
        "available_copies": available,
        "my_loan": my_loan,
        "my_entry": my_entry,
        "position": queued.filter(pk__lte=my_entry.pk).count()
        if my_entry and not my_entry.paused
        else None,
        "can_reserve": available > 0 and not queued.exists(),
        "circulating": book.copies.filter(status__in=["available", "reserved", "borrowed"]).exists(),
        "sign_in_to_borrow": not member_id and not settings.ALLOW_GUEST_BORROWING,
        "reader_profile": profile,
        "profile_complete": bool(member_id and request.user.first_name and request.user.last_name and profile and profile.phone),
        "form": form
        if form is not None
        else BorrowForm(
            auto_id=f"reserve-{book.pk}-%s",
            initial={
                "book_id": book.pk,
                "first_name": getattr(request.user, "first_name", ""),
                "last_name": getattr(request.user, "last_name", ""),
                "phone": profile.phone if profile else "",
            }
        ),
        "show_form": show_form,
    }
    context["form"].auto_id = f"reserve-{book.pk}-%s"
    catalogue.personalize(context, member_id)
    context["saved"] = book.is_saved
    return context


@never_cache
def book_detail(request, pk):
    Loan.objects.filter(copy__book_id=pk).release_expired_holds()
    book = get_object_or_404(Book.objects.select_related("publisher"), pk=pk)
    template = "core/_book_preview.html" if request.GET.get("preview") == "1" else "core/book_detail.html"
    return render(request, template, detail_context(request, book))


def submit_reservation(request, form, book, html=False, queue=False):
    def reject(message, status, wait=0):
        if html:
            form.add_error(None, message)
            response = render(
                request, "core/book_detail.html", detail_context(request, book, form, True), status=status
            )
        else:
            response = JsonResponse(
                {"ok": False, "status": "error", "message": str(message), "errors": form.errors.get_json_data()},
                status=status,
            )
        if wait:
            response["Retry-After"] = str(wait)
        return response

    slot = None
    if not request.user.is_authenticated:
        if not settings.ALLOW_GUEST_BORROWING or queue:
            return reject(_("Please sign in to reserve books."), 401)
        slot = throttle.reserve_guest_borrow(request)
        if not slot.allowed:
            return reject(
                _("Too many reservations requested from your network. Try again later."), 429, slot.wait
            )
    else:
        slot = throttle.acquire(
            "member-reserve", throttle.make_key(str(request.user.pk)),
            getattr(settings, "MEMBER_RESERVATION_RATE_LIMIT", 20),
            timedelta(minutes=getattr(settings, "MEMBER_RESERVATION_RATE_WINDOW_MINUTES", 60)),
        )
        if not slot.allowed:
            return reject(_("Please wait before placing another reservation."), 429, slot.wait)
    success = False
    try:
        if not form.is_valid():
            return reject(next(iter(form.errors.values()))[0], 400)
        data = form.cleaned_data
        book = book or get_object_or_404(Book, pk=data["book_id"])
        Loan.objects.filter(copy__book=book).release_expired_holds()
        args = (book.pk, request.user.pk, data["first_name"], data["last_name"], data["phone"])
        if queue:
            circulation.join_queue(*args)
            message = _("You are on the waiting list. Your place is shown on your shelf.")
            success = True
            if not html:
                return JsonResponse({"ok": True, "status": "success", "queued": True, "message": message, "shelf_url": reverse("account")})
            messages.success(request, message)
            return redirect("book_detail", pk=book.pk)
        loan = circulation.reserve(*args)
        if not loan.member_id:
            tokens = request.session.get("borrow_tokens", [])
            request.session["borrow_tokens"] = (tokens + [str(loan.borrow_token)])[-25:]
        success = True
    except circulation.CirculationError as error:
        return reject(str(error), 409)
    finally:
        if slot and not success:
            slot.release()
    url = reverse("borrow_slip", args=[loan.borrow_token])
    if html:
        return redirect(url)
    return JsonResponse(
        {
            "ok": True,
            "status": "success",
            "message": _("Your copy is reserved. Bring your slip and photo ID when you collect it."),
            "code": loan.transaction_code,
            "slip_url": request.build_absolute_uri(url),
            "hold_hours": settings.HOLD_HOURS,
            "pickup_deadline": date_format(timezone.localtime(loan.hold_expires_at), "j M Y, H:i"),
            "pickup_deadline_iso": loan.hold_expires_at.isoformat(),
            "book_id": book.pk,
            "available_copies": book.available_copies,
        }
    )


@require_POST
def process_borrow(request):
    return submit_reservation(request, BorrowForm(request.POST), None)


@require_POST
def reserve_book(request, pk):
    book = get_object_or_404(Book, pk=pk)
    data = request.POST.copy()
    data["book_id"] = pk
    return submit_reservation(
        request, BorrowForm(data), book, html="application/json" not in request.headers.get("Accept", ""), queue=data.get("mode") == "wait"
    )


@never_cache
def borrow_slip(request, token):
    loan = private_loan(request, token)
    if loan.hold_expired():
        loan.release_hold()
    return render(
        request,
        "core/borrow_slip.html",
        {
            "loan": loan, "code": barcode_payload(loan), "can_manage": can_manage(request, loan),
            "replacement": CopyIncident.objects.filter(loan=loan, replacement_loan__isnull=False).select_related("replacement_loan__copy__book").first(),
            "can_settle": request.user.is_staff and request.user.has_perms(("core.view_loan", "core.add_finesettlement")) and loan.is_closed and loan.outstanding > 0,
            "settlement_key": uuid4(),
        },
    )


@never_cache
def borrow_barcode_png(request, token):
    return HttpResponse(
        render_barcode_png(barcode_payload(private_loan(request, token))), content_type="image/png"
    )


@never_cache
def borrow_slip_pdf(request, token):
    loan = private_loan(request, token)
    if loan.hold_expired():
        loan.release_hold()
    return FileResponse(
        BytesIO(render_borrow_slip_pdf(loan)),
        as_attachment=True,
        filename=f"folio-{barcode_payload(loan)}.pdf",
        content_type="application/pdf",
    )


@require_POST
@transaction.atomic
def loan_action(request, token, action):
    loan = private_loan(request, token)
    circulation.lock_title(loan.copy.book_id)
    loan = Loan.objects.select_for_update(of=("self",)).select_related("copy__book").get(pk=loan.pk)
    if not can_manage(request, loan):
        raise Http404
    if action == "cancel":
        if loan.hold_expired():
            loan.release_hold()
        elif loan.release_hold(reason="cancelled", actor=request.user if request.user.is_authenticated else None):
            messages.success(request, _("Reservation cancelled."))
    elif action == "renew" and loan.member_id:
        try:
            circulation.renew(loan, actor=request.user)
        except circulation.CirculationError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("Loan renewed. Your new due date is shown in My library and on your slip."))
    else:
        raise Http404
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect("borrow_slip", token=token)


@login_required
@require_POST
def leave_queue(request, pk):
    get_object_or_404(Book, pk=pk)
    if circulation.leave_queue(pk, request.user.pk):
        messages.success(request, _("You left the waiting list."))
    return redirect("account")


@require_POST
def save_book(request, pk):
    wants_json = "application/json" in request.headers.get("Accept", "")
    if not request.user.is_authenticated:
        login = redirect_to_login(reverse("book_detail", args=[pk]))
        if wants_json:
            return JsonResponse({"ok": False, "message": _("Sign in to save books."), "login_url": login.url}, status=401)
        return login
    book = get_object_or_404(Book, pk=pk)
    if request.POST.get("state") == "save":
        SavedBook.objects.get_or_create(member=request.user, book=book)
    elif request.POST.get("state") == "remove":
        SavedBook.objects.filter(member=request.user, book=book).delete()
    else:
        if wants_json:
            return JsonResponse({"ok": False, "message": _("Choose whether to save or remove this book.")}, status=400)
        return HttpResponse(status=400)
    if wants_json:
        saved = request.POST.get("state") == "save"
        return JsonResponse({"ok": True, "saved": saved, "book_id": pk, "message": _("Saved to your reading list.") if saved else _("Removed from your reading list.")})
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    if request.POST.get("origin") == "shelf":
        return redirect(reverse("account") + "?tab=saved")
    return redirect("book_detail", pk=pk)
