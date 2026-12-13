from urllib.parse import quote, urlencode
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

class ContactMessage(models.Model):
    STATUS_CHOICES = [("open", _("Open")), ("in_progress", _("In progress")), ("resolved", _("Resolved"))]
    TOPIC_CHOICES = [
        ("General Enquiry", _("General Enquiry")),
        ("Book Borrowing", _("Book Borrowing")),
        ("Research Assistance", _("Research Assistance")),
        ("Digital Library Access", _("Digital Library Access")),
        ("Rare Manuscripts", _("Rare Manuscripts")),
        ("Educational Programmes", _("Educational Programmes")),
        ("Other", _("Other")),
    ]

    first_name = models.CharField(max_length=120)
    last_name = models.CharField(max_length=120)
    email = models.EmailField()
    subject = models.CharField(max_length=60, choices=TOPIC_CHOICES)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="open", db_index=True)
    staff_note = models.TextField(blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="handled_messages")
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.subject} — {self.email}"

    @property
    def reply_url(self):
        if not self.email or any(ord(char) < 32 for char in self.email):
            return ""
        subject = "Re: " + " ".join(self.subject.splitlines())
        return "mailto:" + quote(self.email, safe="@.") + "?" + urlencode({"subject": subject}, quote_via=quote)


class ThrottleEvent(models.Model):
    """One short-lived row per rate-limited action (failed sign-in, guest loan, sign-up)."""

    scope = models.CharField(max_length=32)
    key = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["scope", "key", "created_at"])]

    def __str__(self):
        return f"{self.scope} {self.key[:8]} @ {self.created_at:%Y-%m-%d %H:%M:%S}"


class HolderLock(models.Model):
    """One row per borrower (member or phone number), used only as a lock."""

    key = models.CharField(max_length=64, unique=True)

    @classmethod
    def acquire(cls, key):
        """Wait for this borrower's other in-flight requests; call inside ``transaction.atomic()``."""
        cls.objects.get_or_create(key=key)
        cls.objects.select_for_update().get(key=key)

    def __str__(self):
        return self.key[:8]
