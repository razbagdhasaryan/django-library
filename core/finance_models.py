import uuid
from decimal import Decimal
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from .catalogue_models import BookCopy
from .circulation_models import Loan

class FineSettlement(models.Model):
    KINDS = [("paid", _("Payment")), ("waived", _("Waiver"))]
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="settlements")
    kind = models.CharField(max_length=8, choices=KINDS)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="recorded_settlements")
    note = models.TextField(blank=True)
    reference = models.CharField(max_length=100, blank=True)
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="settlement_amount_positive"),
            models.CheckConstraint(condition=models.Q(kind__in=["paid", "waived"]), name="settlement_kind_valid"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.amount} · {self.loan.transaction_code}"


class CopyIncident(models.Model):
    ACTIONS = [("lost", _("Lost")), ("damaged", _("Damaged")), ("restored", _("Restored to shelf"))]
    copy = models.ForeignKey(BookCopy, on_delete=models.PROTECT, related_name="incidents")
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, null=True, blank=True, related_name="incidents")
    replacement_loan = models.ForeignKey(Loan, on_delete=models.SET_NULL, null=True, blank=True, related_name="replacement_incidents")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="copy_incidents")
    action = models.CharField(max_length=12, choices=ACTIONS)
    previous_status = models.CharField(max_length=20)
    reason = models.TextField()
    compensation_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [models.CheckConstraint(condition=models.Q(compensation_amount__gte=0), name="incident_compensation_nonnegative")]

    def __str__(self):
        return f"{self.copy.barcode} · {self.get_action_display()}"
