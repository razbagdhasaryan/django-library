import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class EmailDelivery(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("Queued")
        PROCESSING = "processing", _("Sending")
        SENT = "sent", _("Sent")
        FAILED = "failed", _("Delivery failed")
        UNCERTAIN = "uncertain", _("Delivery uncertain")
        CANCELLED = "cancelled", _("Cancelled")

    member = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    loan = models.ForeignKey("core.Loan", null=True, blank=True, on_delete=models.SET_NULL)
    event = models.CharField(max_length=16, default="notice")
    due_date = models.DateField(null=True, blank=True)
    recipient = models.EmailField()
    subject = models.CharField(max_length=255)
    body = models.TextField()
    dedupe_key = models.CharField(max_length=200, unique=True)
    message_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    claimed_until = models.DateTimeField(null=True, blank=True)
    lease = models.UUIDField(null=True, blank=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="mail_due_idx"),
            models.Index(fields=["status", "claimed_until"], name="mail_lease_idx"),
        ]

    @property
    def message_id(self):
        return f"<folio.{self.message_token}@{settings.EMAIL_MESSAGE_ID_DOMAIN}>"

    @property
    def can_retry(self):
        return self.status in {self.Status.FAILED, self.Status.UNCERTAIN}

    def __str__(self):
        return f"{self.pk}: {self.subject} ({self.status})"


class JobRun(models.Model):
    name = models.CharField(max_length=60, db_index=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    success = models.BooleanField(null=True)
    detail = models.CharField(max_length=500, blank=True)
    counts = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [models.Index(fields=["name", "success", "-finished_at"], name="job_success_idx")]

    @property
    def duration_seconds(self):
        if self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 2)
        return None

    def __str__(self):
        return f"{self.name} at {self.started_at:%Y-%m-%d %H:%M}"
