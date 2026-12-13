from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


WORK_ID_VALIDATOR = RegexValidator(r"^OL[1-9][0-9]{0,11}W$", _("Choose a valid Open Library work."))
ACCESS_CHOICES = [
    ("public", _("Public reading edition")),
    ("borrowable", _("Borrowing may be available")),
    ("printdisabled", _("Accessible edition")),
    ("no_ebook", _("No reading edition listed")),
    ("unknown", _("Check reading availability")),
]


def validate_authors(value):
    if not isinstance(value, list) or len(value) > 8 or any(not isinstance(name, str) or not name.strip() or len(name) > 120 for name in value):
        raise ValidationError(_("Provide up to eight author names, each no longer than 120 characters."))


class ExternalBookSnapshot(models.Model):
    work_id = models.CharField(max_length=32, validators=[WORK_ID_VALIDATOR])
    source = models.CharField(max_length=20, default="openlibrary", editable=False)
    title = models.CharField(max_length=255)
    authors = models.JSONField(default=list, validators=[validate_authors], blank=True)
    first_publish_year = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(9999)])
    cover_id = models.PositiveBigIntegerField(null=True, blank=True)
    ebook_access = models.CharField(max_length=20, choices=ACCESS_CHOICES, default="unknown")

    class Meta:
        abstract = True

    @property
    def author_display(self):
        return " · ".join(self.authors)

    @property
    def source_url(self):
        return f"https://openlibrary.org/works/{self.work_id}"

    @property
    def cover_url(self):
        return f"https://covers.openlibrary.org/b/id/{self.cover_id}-M.jpg?default=false" if self.cover_id else ""


class ExternalSavedBook(ExternalBookSnapshot):
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="external_saved_books")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["member", "work_id"], name="one_external_save_per_reader"),
            models.CheckConstraint(condition=models.Q(source="openlibrary"), name="saved_external_source_valid"),
            models.CheckConstraint(condition=models.Q(ebook_access__in=[key for key, _label in ACCESS_CHOICES]), name="saved_external_access_valid"),
            models.CheckConstraint(condition=models.Q(first_publish_year__range=(1, 9999)) | models.Q(first_publish_year__isnull=True), name="saved_external_year_valid"),
        ]

    def __str__(self):
        return self.title


class AcquisitionRequest(ExternalBookSnapshot):
    class Status(models.TextChoices):
        PENDING = "pending", _("Requested")
        REVIEWING = "reviewing", _("Under review")
        FULFILLED = "fulfilled", _("Added to the catalogue")
        DECLINED = "declined", _("Not available to acquire")

    member = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="acquisition_requests")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    staff_note = models.TextField(max_length=2000, blank=True)
    matched_book = models.ForeignKey("core.Book", null=True, blank=True, on_delete=models.PROTECT, related_name="acquisition_requests")
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="handled_acquisitions")
    handled_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["member", "work_id"], name="one_title_request_per_reader"),
            models.CheckConstraint(condition=models.Q(source="openlibrary"), name="request_external_source_valid"),
            models.CheckConstraint(condition=models.Q(ebook_access__in=[key for key, _label in ACCESS_CHOICES]), name="request_external_access_valid"),
            models.CheckConstraint(condition=models.Q(status__in=["pending", "reviewing", "fulfilled", "declined"]), name="acquisition_status_valid"),
            models.CheckConstraint(condition=models.Q(status="fulfilled", matched_book__isnull=False) | (~models.Q(status="fulfilled") & models.Q(matched_book__isnull=True)), name="fulfilled_acquisition_has_book"),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="acquisition_revision_positive"),
            models.CheckConstraint(condition=models.Q(first_publish_year__range=(1, 9999)) | models.Q(first_publish_year__isnull=True), name="request_external_year_valid"),
        ]
        indexes = [models.Index(fields=["status", "created_at"], name="acquisition_status_created_idx")]

    def clean(self):
        super().clean()
        if (self.status == self.Status.FULFILLED) != bool(self.matched_book_id):
            raise ValidationError({"matched_book": _("Only a fulfilled request can link to a catalogue title, and that link is required.")})

    def __str__(self):
        return f"{self.title} · {self.get_status_display()}"
