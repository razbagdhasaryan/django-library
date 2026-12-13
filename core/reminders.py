import logging
from datetime import timedelta
from smtplib import SMTPException
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import throttle
from .models import Loan, ReminderPreference, SentReminder

logger = logging.getLogger(__name__)
SIGNING_SALT = "folio.reader-reminders"
VERIFY_WINDOW = timedelta(hours=24)


def profile():
    return redirect(reverse("account") + "?tab=profile")


@login_required
@require_POST
def settings_view(request):
    member = request.user
    action = request.POST.get("action")
    if action == "disable":
        ReminderPreference.objects.filter(member=member).update(verified_at=None, nonce=uuid4())
        messages.success(request, _("Email reminders are off."))
        return profile()
    if action != "enable" or not member.email:
        return HttpResponseBadRequest()
    saved = ReminderPreference.objects.filter(
        member=member, email=member.email, verified_at__isnull=False
    )
    if saved.exists():
        return profile()
    slot = throttle.acquire(
        "verify-reminders", throttle.make_key(str(member.pk), member.email.lower()), 3, timedelta(hours=1)
    )
    if not slot.allowed:
        messages.error(request, _("Please wait before requesting another verification email."))
        return profile()
    with transaction.atomic():
        pref, created = ReminderPreference.objects.select_for_update().get_or_create(
            member=member, defaults={"email": member.email}
        )
        if not created and pref.email != member.email:
            pref.email, pref.nonce, pref.verified_at = member.email, uuid4(), None
        pref.language = translation.get_language() or settings.LANGUAGE_CODE
        pref.save()
        token = signing.dumps([member.pk, pref.email, str(pref.nonce)], salt=SIGNING_SALT)
    link = request.build_absolute_uri(reverse("verify_reminders", args=[token]))
    body = (
        _("Open this link within 24 hours and confirm that you want library reminders.") + "\n\n" + link
    )
    try:
        if not send_mail(
            _("Confirm your Folio reminders"), body, settings.DEFAULT_FROM_EMAIL, [member.email]
        ):
            raise SMTPException("No message accepted")
    except (OSError, SMTPException):
        slot.release()
        logger.warning("Verification email could not be delivered for reader %s.", member.pk)
        messages.error(request, _("The email could not be sent. Please try again later."))
    else:
        messages.success(request, _("Check your email to confirm reminders."))
    return profile()


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def verify(request, token):
    pref = None
    try:
        user_id, email, nonce = signing.loads(token, salt=SIGNING_SALT, max_age=VERIFY_WINDOW)
        if user_id == request.user.pk and email == request.user.email:
            pref = ReminderPreference.objects.filter(member_id=user_id, email=email, nonce=nonce)
    except signing.BadSignature:
        pass
    if pref is None or not pref.exists():
        return render(request, "core/verify_reminders.html", {"valid": False}, status=400)
    if request.method == "POST":
        if pref.update(verified_at=timezone.now()):
            messages.success(request, _("Email reminders are on."))
        return profile()
    return render(request, "core/verify_reminders.html", {"valid": True})


def events():
    today = timezone.localdate()
    return {
        "ready": Loan.objects.pending().filter(hold_expires_at__gt=timezone.now()),
        "due": Loan.objects.on_loan().filter(due_date__range=(today, today + timedelta(days=2))),
        "late": Loan.objects.overdue(today),
    }


def queue_reminder(loan, event, pref):
    from .ops_models import EmailDelivery

    with translation.override(pref.language):
        if event == "ready":
            subject = _("Your reservation is ready")
            body = _("Collect %(title)s by %(date)s.") % {
                "title": loan.copy.book.title,
                "date": timezone.localtime(loan.hold_expires_at).strftime("%Y-%m-%d %H:%M"),
            }
        else:
            subject = _("Your library book is overdue") if event == "late" else _("Your return date is approaching")
            body = _("Return date for %(title)s: %(date)s.") % {"title": loan.copy.book.title, "date": loan.due_date}
        body += "\n\n" + settings.PUBLIC_BASE_URL.rstrip("/") + reverse("account")
    delivery, created = EmailDelivery.objects.get_or_create(
        dedupe_key=f"reminder:{loan.pk}:{event}:{loan.due_date}",
        defaults={
            "loan": loan, "member_id": loan.member_id, "event": event, "due_date": loan.due_date,
            "recipient": pref.email, "subject": "Folio · " + subject, "body": body,
        },
    )
    return delivery, created


def enqueue_reminders():
    from .outbox import current_preference

    queued = 0
    for event, eligible in events().items():
        receipts = SentReminder.objects.filter(loan_id=OuterRef("pk"), event=event, due_date=OuterRef("due_date"))
        candidates = eligible.filter(
            member__reminder_preference__verified_at__isnull=False,
            member__reminder_preference__email=F("member__email"), member__is_active=True,
        ).filter(~Exists(receipts)).select_related("copy__book").order_by("pk")
        for loan in candidates.iterator(chunk_size=100):
            pref = current_preference(loan.member_id)
            if pref:
                _delivery, created = queue_reminder(loan, event, pref)
                queued += created
    return queued


def send_pending():
    from .outbox import process_outbox

    enqueue_reminders()
    return process_outbox()
