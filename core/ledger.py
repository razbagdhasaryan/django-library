from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from .models import FineSettlement, Loan, LoanEvent


class LedgerError(Exception):
    pass


def money(value, *, allow_zero=False):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
        if amount < 0 or (amount == 0 and not allow_zero) or amount > Decimal("99999999.99"):
            raise InvalidOperation
    except (InvalidOperation, ValueError, TypeError):
        raise LedgerError(_("Enter a valid amount with at most two decimal places.")) from None
    return amount


def _same_request(entry, loan_id, kind, amount, note, reference):
    return (
        entry.loan_id == loan_id and entry.kind == kind and entry.amount == amount
        and entry.note == note and entry.reference == reference
    )


@transaction.atomic
def settle(loan_id, *, amount, kind, actor, idempotency_key, note="", reference=""):
    amount = money(amount)
    try:
        key = UUID(str(idempotency_key))
    except (ValueError, TypeError):
        raise LedgerError(_("Reload the page before recording a payment.")) from None
    if kind not in dict(FineSettlement.KINDS):
        raise LedgerError(_("Choose payment or waiver."))
    note, reference = note.strip(), reference.strip()
    if kind == "waived" and not note:
        raise LedgerError(_("A waiver needs a reason."))
    loan = Loan.objects.select_for_update().get(pk=loan_id)
    existing = FineSettlement.objects.filter(idempotency_key=key).first()
    if existing:
        if not _same_request(existing, loan_id, kind, amount, note, reference):
            raise LedgerError(_("This receipt key was already used for a different transaction."))
        return existing, False
    if not loan.is_closed:
        raise LedgerError(_("Close the loan before recording a payment or waiver."))
    if amount > loan.outstanding:
        raise LedgerError(_("The amount exceeds the remaining balance. Refresh the loan and try again."))
    try:
        with transaction.atomic():
            entry = FineSettlement.objects.create(
                loan=loan, amount=amount, kind=kind, actor=actor, note=note, reference=reference,
                idempotency_key=key,
            )
    except IntegrityError:
        existing = FineSettlement.objects.filter(idempotency_key=key).first()
        if existing and _same_request(existing, loan_id, kind, amount, note, reference):
            return existing, False
        raise LedgerError(_("This receipt key was already used. Refresh the page.")) from None
    LoanEvent.record(loan, LoanEvent.PAID if kind == "paid" else LoanEvent.WAIVED, actor=actor)
    return entry, True
