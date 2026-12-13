from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from . import circulation
from .ledger import LedgerError, money
from .models import BookCopy, CopyIncident, Loan, LoanEvent


class IncidentError(Exception):
    pass


@transaction.atomic
def record_incident(copy_id, *, action, reason, compensation_amount=Decimal("0.00"), actor, idempotency_key):
    reason = reason.strip()
    if action not in dict(CopyIncident.ACTIONS) or not reason:
        raise IncidentError(_("Choose an incident type and explain the resolution."))
    try:
        amount = money(compensation_amount, allow_zero=True)
        key = UUID(str(idempotency_key))
    except (LedgerError, ValueError, TypeError) as error:
        raise IncidentError(str(error)) from error
    book_id = BookCopy.objects.values_list("book_id", flat=True).get(pk=copy_id)
    circulation.lock_title(book_id)
    existing = CopyIncident.objects.filter(idempotency_key=key).first()
    if existing:
        if (existing.copy_id, existing.action, existing.reason, existing.compensation_amount) != (copy_id, action, reason, amount):
            raise IncidentError(_("This operation key was already used. Reload the page."))
        return existing, False
    loan = Loan.objects.select_for_update().active().filter(copy_id=copy_id).first()
    copy = BookCopy.objects.select_for_update().select_related("book").get(pk=copy_id)
    previous_status = copy.status
    if action == "restored":
        if copy.status not in {"lost", "damaged"} or loan:
            raise IncidentError(_("Only a withdrawn copy without an open loan can be restored."))
        if amount:
            raise IncidentError(_("Restoring a copy cannot create a compensation charge."))
    else:
        if amount and (loan is None or not loan.is_on_loan):
            raise IncidentError(_("Compensation can only be charged for a copy already handed to a reader."))
        if copy.status == action and not loan:
            raise IncidentError(_("This copy already has that status."))

    copy.status = "available" if action == "restored" else action
    copy.save(update_fields=["status"])
    replacement = None
    if loan and loan.is_pending:
        replacement_copy = None if loan.hold_expired() else circulation.available_copy(book_id)
        loan.release_hold(reason="replaced" if replacement_copy else "withdrawn", actor=actor)
        if replacement_copy:
            replacement = circulation.create_hold(
                replacement_copy, loan.member_id, loan.borrower_first_name, loan.borrower_last_name,
                loan.borrower_phone, expires_at=loan.hold_expires_at,
            )
    elif loan and loan.is_on_loan:
        loan.return_date = timezone.localdate()
        loan.close_reason = action
        loan.fine_amount = loan.calculate_fine()
        loan.compensation_amount += amount
        loan.save(update_fields=["return_date", "close_reason", "fine_amount", "compensation_amount"])
        LoanEvent.record(loan, LoanEvent.INCIDENT, actor=actor)

    incident = CopyIncident.objects.create(
        copy=copy, loan=loan, replacement_loan=replacement, action=action, previous_status=previous_status,
        reason=reason, compensation_amount=amount, actor=actor, idempotency_key=key,
    )
    circulation.wake_waiting_list(book_id)
    if loan and loan.member_id:
        from .outbox import queue_reader_notice

        def notice_body():
            if replacement:
                body = _("Your reservation for %(title)s has been moved to copy %(copy)s. Your pickup deadline is unchanged.") % {
                    "title": copy.book.title, "copy": replacement.copy.barcode,
                }
            elif loan.picked_up_at:
                body = _("The library has resolved the %(status)s copy of %(title)s. Check your shelf for the recorded charges.") % {
                    "status": _(action), "title": copy.book.title,
                }
            else:
                body = _("The reserved copy of %(title)s was withdrawn and your reservation has been closed. Please contact the desk for another copy.") % {"title": copy.book.title}
            return body + "\n\n" + settings.PUBLIC_BASE_URL.rstrip("/") + reverse("account")

        queue_reader_notice(loan.member_id, lambda: _("An update about your library book"), notice_body, f"copy-incident:{incident.pk}")
    return incident, True
