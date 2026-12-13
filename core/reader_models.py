import uuid
from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from .catalogue_models import Book
from .circulation_models import Loan
from .model_common import PHONE_VALIDATOR

class WaitEntry(models.Model):
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="waiting")
    member = models.ForeignKey(User, on_delete=models.CASCADE, related_name="wait_entries")
    phone = models.CharField(max_length=40, validators=[PHONE_VALIDATOR])
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    joined_at = models.DateTimeField(auto_now_add=True)
    paused = models.BooleanField(default=False)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["book", "member"], name="one_wait_per_title")]
        indexes = [models.Index(fields=["book", "id"], name="wait_book_order")]


class SavedBook(models.Model):
    member = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_books")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="saves")
    saved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-saved_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["member", "book"], name="one_saved_title")]


class ReminderPreference(models.Model):
    member = models.OneToOneField(User, on_delete=models.CASCADE, related_name="reminder_preference")
    email = models.EmailField()
    language = models.CharField(max_length=12, default="en")
    nonce = models.UUIDField(default=uuid.uuid4)
    verified_at = models.DateTimeField(null=True, blank=True)


class SentReminder(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE)
    event = models.CharField(max_length=8)
    due_date = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["loan", "event", "due_date"], name="one_reminder_per_due_date"
            )
        ]


def new_card_number():
    return "FO-" + uuid.uuid4().hex[:12].upper()


class ReaderProfile(models.Model):
    STATUS_CHOICES = [("active", _("Active")), ("suspended", _("Suspended"))]
    member = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reader_profile")
    phone = models.CharField(max_length=40, blank=True, validators=[PHONE_VALIDATOR])
    card_number = models.CharField(max_length=20, default=new_card_number, unique=True, editable=False)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="active", db_index=True)
    membership_expires_on = models.DateField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    staff_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_verified(self):
        return self.verified_at is not None

    @property
    def is_expired(self):
        return bool(self.membership_expires_on and self.membership_expires_on < timezone.localdate())

    def __str__(self):
        return f"{self.card_number} · {self.member.get_full_name() or self.member.username}"
