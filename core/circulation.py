from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Book, BookCopy, HolderLock, Loan, LoanEvent, WaitEntry
from .membership import MembershipError, check_membership, profile_for
from .throttle import make_key


class CirculationError(Exception):
    pass


def lock_title(book_id):
    return Book.objects.select_for_update().only("id").get(pk=book_id)


def check_borrower(member_id, phone, book_id, exclude=None):
    identity = f"user:{member_id}" if member_id else f"phone:{phone}"
    HolderLock.acquire(make_key("holder", identity))
    if member_id:
        try:
            check_membership(member_id)
        except MembershipError as error:
            raise CirculationError(str(error)) from error
    active = Loan.objects.active().exclude(pk=exclude)
    if member_id:
        active = active.filter(member_id=member_id)
    else:
        active = active.filter(member__isnull=True, borrower_phone=phone)
    active = active.exclude(picked_up_at__isnull=True, hold_expires_at__lte=timezone.now())
    if active.filter(copy__book_id=book_id).exists():
        raise CirculationError(_("You already have an active loan or hold for this book."))
    if settings.MAX_ACTIVE_LOANS and active.count() >= settings.MAX_ACTIVE_LOANS:
        raise CirculationError(
            _("You can have at most %(limit)s books on loan or on hold at once.")
            % {"limit": settings.MAX_ACTIVE_LOANS}
        )


def available_copy(book_id):
    return (
        BookCopy.objects.select_for_update()
        .filter(book_id=book_id, status="available")
        .order_by("pk")
        .first()
    )


def create_hold(copy, member_id, first_name, last_name, phone, *, allocated=False, expires_at=None):
    expires = expires_at or timezone.now() + timedelta(hours=settings.HOLD_HOURS)
    loan = Loan.objects.create(
        copy=copy,
        member_id=member_id,
        borrower_first_name=first_name,
        borrower_last_name=last_name,
        borrower_phone=phone,
        hold_expires_at=expires,
        due_date=timezone.localdate(expires) + timedelta(days=settings.LOAN_PERIOD_DAYS),
        transaction_code=Loan.new_transaction_code(),
    )
    copy.status = "reserved"
    copy.save(update_fields=["status"])
    LoanEvent.record(loan, LoanEvent.ALLOCATED if allocated else LoanEvent.RESERVED, actor=loan.member if member_id and not allocated else None)
    return loan


@transaction.atomic
def reserve(book_id, member_id, first_name, last_name, phone):
    lock_title(book_id)
    check_borrower(member_id, phone, book_id)
    if WaitEntry.objects.filter(book_id=book_id, paused=False).exists():
        raise CirculationError(_("This title has a waiting list. Join it to reserve the next copy."))
    copy = available_copy(book_id)
    if copy is None:
        raise CirculationError(_("No copies are currently available."))
    loan = create_hold(copy, member_id, first_name, last_name, phone)
    if member_id:
        profile = profile_for(member_id)
        if phone and not profile.phone:
            profile.phone = phone
            profile.save(update_fields=["phone", "updated_at"])
        WaitEntry.objects.filter(book_id=book_id, member_id=member_id, paused=True).delete()
    return loan


def prepare_desk_loan(copy, member_id, phone):
    # The admin keeps the locks from form validation until the loan is saved.
    lock_title(copy.book_id)
    check_borrower(member_id, phone, copy.book_id)
    if WaitEntry.objects.filter(book_id=copy.book_id, paused=False).exists():
        raise CirculationError(_("A reader is waiting for this title. Process the waiting list first."))
    copy = BookCopy.objects.select_for_update().get(pk=copy.pk)
    if copy.status != "available":
        raise CirculationError(_("Only a copy that is on the shelf can be lent."))
    return copy


@transaction.atomic
def checkout(copy_id, member_id, first_name, last_name, phone, *, actor=None):
    copy = BookCopy.objects.get(pk=copy_id)
    copy = prepare_desk_loan(copy, member_id, phone)
    now = timezone.now()
    loan = Loan.objects.create(
        copy=copy, member_id=member_id, borrower_first_name=first_name,
        borrower_last_name=last_name, borrower_phone=phone, picked_up_at=now,
        due_date=timezone.localdate(now) + timedelta(days=settings.LOAN_PERIOD_DAYS),
        transaction_code=Loan.new_transaction_code(),
    )
    copy.status = "borrowed"
    copy.save(update_fields=["status"])
    LoanEvent.record(loan, LoanEvent.WALK_IN, actor=actor)
    return loan


@transaction.atomic
def join_queue(book_id, member_id, first_name, last_name, phone):
    lock_title(book_id)
    check_borrower(member_id, phone, book_id)
    WaitEntry.objects.filter(book_id=book_id, member_id=member_id, paused=True).delete()
    queue = WaitEntry.objects.filter(book_id=book_id, paused=False)
    if queue.filter(member_id=member_id).exists():
        return
    if not queue.exists() and BookCopy.objects.filter(book_id=book_id, status="available").exists():
        raise CirculationError(_("A copy is available. Reserve it now."))
    if not BookCopy.objects.filter(
        book_id=book_id, status__in=["reserved", "borrowed", "available"]
    ).exists():
        raise CirculationError(_("There are no circulating copies of this title."))
    if WaitEntry.objects.filter(member_id=member_id).count() >= 10:
        raise CirculationError(_("Your waiting list already contains ten titles."))
    WaitEntry.objects.create(
        book_id=book_id, member_id=member_id, phone=phone, first_name=first_name, last_name=last_name
    )


@transaction.atomic
def leave_queue(book_id, member_id):
    lock_title(book_id)
    deleted, _details = WaitEntry.objects.filter(book_id=book_id, member_id=member_id).delete()
    return bool(deleted)


def allocate_waiting(book_id):
    """Allocate in arrival order. Pause readers who have reached their limit since joining."""
    allocated = 0
    while True:
        with transaction.atomic():
            lock_title(book_id)
            copy = available_copy(book_id)
            if copy is None:
                return allocated
            entry = WaitEntry.objects.filter(book_id=book_id, paused=False).first()
            if entry is None:
                return allocated
            try:
                check_borrower(entry.member_id, entry.phone, book_id)
            except CirculationError:
                if (
                    Loan.objects.active()
                    .filter(member_id=entry.member_id, copy__book_id=book_id)
                    .exists()
                ):
                    entry.delete()
                else:
                    entry.paused = True
                    entry.save(update_fields=["paused"])
                continue
            create_hold(copy, entry.member_id, entry.first_name, entry.last_name, entry.phone, allocated=True)
            entry.delete()
            allocated += 1


@transaction.atomic
def renew(loan, *, actor=None):
    lock_title(loan.copy.book_id)
    loan = Loan.objects.select_for_update().get(pk=loan.pk)
    if loan.member_id:
        try:
            check_membership(loan.member_id)
        except MembershipError as error:
            raise CirculationError(str(error)) from error
    if not loan.is_on_loan or loan.is_overdue() or loan.renewed_at:
        raise CirculationError(_("Only a current loan that has not been renewed can be extended."))
    if WaitEntry.objects.filter(book_id=loan.copy.book_id, paused=False).exists():
        raise CirculationError(_("Another reader is waiting for this title."))
    loan.due_date += timedelta(days=settings.LOAN_PERIOD_DAYS)
    loan.renewed_at = timezone.now()
    loan.save(update_fields=["due_date", "renewed_at"])
    LoanEvent.record(loan, LoanEvent.RENEWED, actor=actor)
    return loan


def wake_waiting_list(book_id):
    if WaitEntry.objects.filter(book_id=book_id, paused=False).exists():
        transaction.on_commit(lambda: allocate_waiting(book_id), robust=True)
