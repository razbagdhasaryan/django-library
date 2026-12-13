import uuid
from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from .catalogue_models import BookCopy
from .model_common import PHONE_VALIDATOR, _locked

class LoanQuerySet(models.QuerySet):
    def active(self):
        """Open records: holds waiting for pickup *and* books out on loan (both occupy a copy)."""
        return self.filter(return_date__isnull=True)

    def pending(self):
        """Holds: requested online, the copy is set aside, nothing has been handed over yet."""
        return self.active().filter(picked_up_at__isnull=True)

    def on_loan(self):
        """Handed over by a librarian and not yet returned."""
        return self.active().filter(picked_up_at__isnull=False)

    def overdue(self, today=None):
        today = today or timezone.localdate()
        return self.on_loan().filter(due_date__lt=today)

    def expired_holds(self, now=None):
        now = now or timezone.now()
        return self.pending().filter(hold_expires_at__lte=now)

    def release_expired_holds(self, now=None, batch=200):
        """Put the copies of holds nobody collected in time back on the shelf."""
        now = now or timezone.now()
        released = 0
        for loan in self.expired_holds(now).order_by("hold_expires_at", "pk")[:batch]:
            if loan.release_hold():
                released += 1
        return released


class Loan(models.Model):
    """A reservation becomes a loan when staff confirm pickup. A return date closes either state."""

    PENDING, ON_LOAN, RETURNED, UNCLAIMED = "pending", "on_loan", "returned", "unclaimed"
    STATE_LABELS = {
        PENDING: "Awaiting pickup",
        ON_LOAN: "On loan",
        RETURNED: "Returned",
        UNCLAIMED: "Hold lapsed",
    }

    copy = models.ForeignKey(BookCopy, on_delete=models.PROTECT, related_name="loans")
    member = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="loans",
        null=True,
        blank=True,
    )
    borrower_first_name = models.CharField(max_length=150, blank=True)
    borrower_last_name = models.CharField(max_length=150, blank=True)
    borrower_phone = models.CharField(max_length=40, blank=True, validators=[PHONE_VALIDATOR])
    borrow_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    # The day the request was made (for a hold) - see picked_up_at for the day the book changed hands.
    loan_date = models.DateField(auto_now_add=True)
    # Until pickup this is only the latest possible due date; confirm_pickup sets the real one.
    due_date = models.DateField()
    return_date = models.DateField(null=True, blank=True)
    fine_amount = models.DecimalField(max_digits=6, decimal_places=2, default=0.00)
    compensation_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))], editable=False,
    )
    transaction_code = models.CharField(max_length=12, unique=True, null=True, blank=True)
    # Set by a librarian when the book is handed over; empty while it is only a hold.
    picked_up_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # The hold lapses at this moment unless it has been collected.
    hold_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    renewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    close_reason = models.CharField(max_length=12, blank=True, editable=False)

    objects = LoanQuerySet.as_manager()

    class Meta:
        indexes = [
            models.Index(fields=["member", "return_date"], name="loan_member_closed_idx"),
            models.Index(fields=["due_date"], condition=models.Q(return_date__isnull=True, picked_up_at__isnull=False), name="loan_open_due_idx"),
            models.Index(fields=["hold_expires_at"], condition=models.Q(return_date__isnull=True, picked_up_at__isnull=True), name="loan_open_hold_idx"),
        ]
        constraints = [
            # A physical copy can only have one open record (hold or loan) at a time.
            models.UniqueConstraint(
                fields=["copy"],
                condition=models.Q(return_date__isnull=True),
                name="one_active_loan_per_copy",
            ),
            models.CheckConstraint(condition=models.Q(compensation_amount__gte=0), name="loan_compensation_nonnegative"),
        ]

    @staticmethod
    def new_transaction_code():
        for _attempt in range(10):
            code = uuid.uuid4().hex[:8].upper()
            if not Loan.objects.filter(transaction_code=code).exists():
                return code
        raise RuntimeError("Could not generate a unique transaction code.")

    def clean(self):
        """Guard for forms (the admin): holds and loans change state only through ``confirm_pickup`` / ``release_hold`` / ``mark_returned``, so a form may correct descriptive fields but nothing that would leave a copy's status out of step with its loan."""
        super().clean()
        if self._state.adding:
            # Entered by hand = a handover at the desk (the admin creates it as picked up).
            if self.copy_id and self.copy.status != "available":
                raise ValidationError(
                    "Only a copy that is on the shelf can be lent. (A reserved copy is collected with "
                    "'Confirm pickup' on its hold.)"
                )
            if self.due_date and self.due_date < timezone.localdate():
                raise ValidationError("The due date cannot be in the past.")
            if self.fine_amount:
                raise ValidationError(
                    "A new loan has no fine yet; it is calculated when the book is returned."
                )
            return
        stored = (
            _locked(Loan.objects.filter(pk=self.pk))
            .values(
                "copy_id",
                "due_date",
                "fine_amount",
                "transaction_code",
                "picked_up_at",
                "return_date",
                "hold_expires_at",
                "renewed_at",
                "close_reason",
                "member_id",
                "borrower_first_name",
                "borrower_last_name",
                "borrower_phone",
            )
            .first()
        )
        if stored is None:
            return
        identity_fields = ("member_id", "borrower_first_name", "borrower_last_name", "borrower_phone")
        if any(stored[name] != getattr(self, name) for name in identity_fields) and self.has_protected_history:
            raise ValidationError("Borrower identity is locked after a payment, waiver or copy incident has been recorded.")
        if (
            stored["picked_up_at"],
            stored["return_date"],
            stored["hold_expires_at"],
            stored["renewed_at"],
            stored["close_reason"],
        ) != (
            self.picked_up_at,
            self.return_date,
            self.hold_expires_at,
            self.renewed_at,
            self.close_reason,
        ):
            raise ValidationError(
                "This hold or loan was changed by someone else (pickup, return or cancellation) while you had it "
                "open. Reload the page, check its status and make your edit again."
            )
        if stored["copy_id"] != self.copy_id:
            raise ValidationError(
                "The copy of an existing hold or loan cannot be changed: the old copy would stay marked as "
                "taken and the new one would be lent without being marked. Cancel the hold or return the loan "
                "and create a new one."
            )
        if stored["transaction_code"] != self.transaction_code:
            raise ValidationError(
                "The transaction code is printed on slips and barcodes and cannot be changed."
            )
        if self.due_date and self.due_date != stored["due_date"]:
            if self.state != self.ON_LOAN:
                raise ValidationError(
                    "The due date can only be changed while the book is on loan (it is set when the pickup is confirmed)."
                )
            if self.due_date < timezone.localtime(self.picked_up_at).date():
                raise ValidationError("The due date cannot be before the day the book was picked up.")
        if self.fine_amount != stored["fine_amount"]:
            if self.state != self.RETURNED:
                raise ValidationError(
                    "A fine is stored when the loan is returned (holds never have one); it can only be adjusted "
                    "on a returned loan."
                )
            if self.fine_amount < 0:
                raise ValidationError("A fine cannot be negative.")
            if self.fine_amount + self.compensation_amount < self.settled_amount:
                raise ValidationError("A charge cannot be reduced below its recorded payments and waivers.")
            if self.has_protected_history:
                raise ValidationError("The assessed fine is locked after payments, waivers or copy incidents. Use a waiver to resolve the remaining balance.")

    @property
    def state(self):
        if self.picked_up_at is None:
            return self.UNCLAIMED if self.return_date is not None else self.PENDING
        return self.RETURNED if self.return_date is not None else self.ON_LOAN

    @property
    def state_label(self):
        return {
            "cancelled": "Cancelled", "withdrawn": "Copy withdrawn", "replaced": "Copy replaced",
            "lost": "Lost copy resolved", "damaged": "Damage recorded",
        }.get(self.close_reason, self.STATE_LABELS[self.state])

    @property
    def is_pending(self):
        return self.state == self.PENDING

    @property
    def is_on_loan(self):
        return self.state == self.ON_LOAN

    @property
    def is_returned(self):
        return self.state == self.RETURNED

    @property
    def is_closed(self):
        return self.return_date is not None

    def hold_expired(self, now=None):
        now = now or timezone.now()
        return (
            self.state == self.PENDING
            and self.hold_expires_at is not None
            and self.hold_expires_at <= now
        )

    def is_overdue(self, today=None):
        today = today or timezone.localdate()
        return self.state == self.ON_LOAN and self.due_date < today

    def calculate_fine(self, as_of=None):
        """Fine = overdue days x settings.FINE_PER_DAY (0 when on time, and always 0 for a hold)."""
        if self.picked_up_at is None:
            return Decimal("0.00")
        end = self.return_date or as_of or timezone.localdate()
        days_late = (end - self.due_date).days
        if days_late <= 0:
            return Decimal("0.00")
        return (Decimal(days_late) * Decimal(str(settings.FINE_PER_DAY))).quantize(Decimal("0.01"))

    @property
    def total_charge(self):
        fine = self.fine_amount if self.is_closed else self.calculate_fine()
        return fine + self.compensation_amount

    @property
    def has_protected_history(self):
        return bool(self.pk and (self.settlements.exists() or self.incidents.exists() or self.replacement_incidents.exists()))

    @property
    def settled_amount(self):
        cached = getattr(self, "_prefetched_objects_cache", {}).get("settlements")
        if cached is not None:
            return sum((item.amount for item in cached), Decimal("0.00"))
        return self.settlements.aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")

    @property
    def outstanding(self):
        return max(Decimal("0.00"), self.total_charge - self.settled_amount)

    # member and the expiry sweep cannot both act on the same hold)
    _SYNCED = (
        "picked_up_at",
        "return_date",
        "due_date",
        "fine_amount",
        "compensation_amount",
        "hold_expires_at",
        "renewed_at",
        "close_reason",
    )

    def _sync_from(self, other):
        for name in self._SYNCED:
            setattr(self, name, getattr(other, name))

    def _lock(self):
        return Loan.objects.select_for_update(of=("self",)).get(pk=self.pk)

    def confirm_pickup(self, now=None, *, actor=None):
        """A librarian has seen the borrower and hands the reserved copy over; the loan period starts."""
        now = now or timezone.now()
        with transaction.atomic():
            from .circulation import check_borrower, lock_title

            lock_title(self.copy.book_id)
            loan = self._lock()
            self._sync_from(loan)
            if loan.state != self.PENDING:
                return False
            if loan.hold_expires_at is not None and loan.hold_expires_at <= now:
                return False
            check_borrower(loan.member_id, loan.borrower_phone, loan.copy.book_id, exclude=loan.pk)
            copy = BookCopy.objects.select_for_update().get(pk=loan.copy_id)
            if copy.status != "reserved":
                return False
            loan.picked_up_at = now
            loan.due_date = timezone.localtime(now).date() + timedelta(days=settings.LOAN_PERIOD_DAYS)
            loan.save(update_fields=["picked_up_at", "due_date"])
            copy.status = "borrowed"
            copy.save(update_fields=["status"])
            LoanEvent.record(loan, LoanEvent.PICKUP, actor=actor)
        self._sync_from(loan)
        return True

    def release_hold(self, when=None, *, reason="expired", actor=None):
        """Cancel a hold or let it lapse: the copy goes back on the shelf, no fine. False if not a hold."""
        when = when or timezone.localdate()
        with transaction.atomic():
            loan = self._lock()
            if loan.state != self.PENDING:
                self._sync_from(loan)
                return False
            loan.return_date = when
            loan.close_reason = reason
            loan.fine_amount = Decimal("0.00")
            loan.save(update_fields=["return_date", "close_reason", "fine_amount"])
            copy = BookCopy.objects.select_for_update().get(pk=loan.copy_id)
            if copy.status == "reserved":
                copy.status = "available"
                copy.save(update_fields=["status"])
            from .circulation import wake_waiting_list

            action = {
                "cancelled": LoanEvent.CANCELLED, "expired": LoanEvent.EXPIRED,
                "withdrawn": LoanEvent.WITHDRAWN, "replaced": LoanEvent.REPLACED,
            }.get(reason, LoanEvent.CANCELLED)
            LoanEvent.record(loan, action, actor=actor)
            wake_waiting_list(copy.book_id)
        self._sync_from(loan)
        return True

    def mark_returned(self, when=None, *, actor=None):
        """Close a loan, free the copy and store the fine. False if it is not out on loan (a hold, or
        already returned) - holds are closed with ``release_hold`` instead."""
        when = when or timezone.localdate()
        with transaction.atomic():
            loan = self._lock()
            if loan.state != self.ON_LOAN:
                self._sync_from(loan)
                return False
            loan.return_date = when
            loan.fine_amount = loan.calculate_fine(when)
            loan.save(update_fields=["return_date", "fine_amount"])

            copy = BookCopy.objects.select_for_update().get(pk=loan.copy_id)
            if copy.status == "borrowed":
                copy.status = "available"
                copy.save(update_fields=["status"])
            from .circulation import wake_waiting_list

            LoanEvent.record(loan, LoanEvent.RETURNED, actor=actor)
            wake_waiting_list(copy.book_id)
        self._sync_from(loan)
        return True

    def __str__(self):
        who = self.member.username if self.member else (self.borrower_phone or "Guest")
        return f"{who} - {self.copy.book.title}"


class LoanEvent(models.Model):
    RESERVED = "reserved"
    ALLOCATED = "allocated"
    PICKUP = "pickup"
    RETURNED = "returned"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    RENEWED = "renewed"
    WALK_IN = "walk_in"
    WITHDRAWN = "withdrawn"
    REPLACED = "replaced"
    INCIDENT = "incident"
    PAID = "paid"
    WAIVED = "waived"
    ACTIONS = [
        (RESERVED, _("Reservation created")),
        (ALLOCATED, _("Waiting list allocated")),
        (PICKUP, _("Pickup confirmed")),
        (RETURNED, _("Return recorded")),
        (CANCELLED, _("Reservation cancelled")),
        (EXPIRED, _("Reservation expired")),
        (RENEWED, _("Loan renewed")),
        (WALK_IN, _("Walk-in checkout")),
        (WITHDRAWN, _("Reserved copy withdrawn")),
        (REPLACED, _("Replacement reservation created")),
        (INCIDENT, _("Copy incident resolved")),
        (PAID, _("Payment recorded")),
        (WAIVED, _("Charge waived")),
    ]

    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=16, choices=ACTIONS)
    created_at = models.DateTimeField(auto_now_add=True)
    due_date = models.DateField()
    fine_amount = models.DecimalField(max_digits=6, decimal_places=2)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["-created_at", "-id"], name="loan_event_recent_idx")]

    @classmethod
    def record(cls, loan, action, *, actor=None):
        return cls.objects.create(
            loan=loan, action=action, actor=actor, due_date=loan.due_date, fine_amount=loan.fine_amount
        )

    def __str__(self):
        return f"{self.loan_id}: {self.action}"
