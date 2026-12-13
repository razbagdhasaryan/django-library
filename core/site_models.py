import uuid
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def default_hours():
    return [
        {"day": day, "open": "09:00" if index < 5 else "10:00", "close": "20:00" if index < 5 else "17:00", "closed": index == 6}
        for index, day in enumerate(DAYS)
    ]


def validate_hours(value):
    if not isinstance(value, list) or len(value) != 7:
        raise ValidationError(_("Provide one opening-hours entry for each day of the week."))
    for index, entry in enumerate(value):
        if not isinstance(entry, dict) or entry.get("day") != DAYS[index] or not isinstance(entry.get("closed"), bool):
            raise ValidationError(_("Opening hours must run from Monday to Sunday."))
        if entry["closed"]:
            continue
        try:
            opens = datetime.strptime(entry["open"], "%H:%M").time()
            closes = datetime.strptime(entry["close"], "%H:%M").time()
        except (ValueError, KeyError, TypeError) as error:
            raise ValidationError(_("Use 24-hour times such as 09:00 and 18:30.")) from error
        if closes <= opens:
            raise ValidationError(_("Closing time must be after opening time."))


class LibrarySettings(models.Model):
    name = models.CharField(max_length=120, default="Folio")
    tagline = models.CharField(max_length=180, default="A place for your next chapter.")
    city = models.CharField(max_length=100, default="Yerevan")
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.CharField(max_length=240, blank=True)
    map_url = models.URLField(blank=True)
    opening_hours = models.JSONField(default=default_hours, validators=[validate_hours])
    visit_note = models.TextField(blank=True, max_length=1000)
    featured_book = models.ForeignKey("core.Book", null=True, blank=True, on_delete=models.SET_NULL)
    is_configured = models.BooleanField(default=False, help_text=_("Confirm that these contact details and hours are ready for real visitors."))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("library settings")
        verbose_name_plural = _("library settings")
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="library_settings_singleton")]

    @classmethod
    def current(cls):
        return cls.objects.select_related("featured_book").filter(pk=1).first() or cls(pk=1)

    @classmethod
    def get_solo(cls):
        return cls.objects.get_or_create(pk=1)[0]

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        validate_hours(self.opening_hours)
        if self.is_configured:
            errors = {key: _("Required before marking the library ready for visitors.") for key in ("email", "address", "phone") if not getattr(self, key)}
            if errors:
                raise ValidationError(errors)

    @property
    def hours(self):
        today = timezone.localdate().weekday()
        return [
            {"day": entry["day"], "hours": _("Closed") if entry["closed"] else f"{entry['open']} – {entry['close']}", "today": index == today, "closed": entry["closed"]}
            for index, entry in enumerate(self.opening_hours)
        ]

    @property
    def today_hours(self):
        return next(row for row in self.hours if row["today"])

    def __str__(self):
        return self.name


class CatalogueImport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    applied_at = models.DateTimeField(null=True, blank=True)
    rows = models.JSONField(default=list)
    summary = models.JSONField(default=dict)
    source_name = models.CharField(max_length=200)

    class Meta:
        ordering = ["-created_at"]

    @property
    def status(self):
        return "applied" if self.applied_at else "expired" if self.expires_at <= timezone.now() else "ready"

    def __str__(self):
        return f"{self.source_name} · {self.created_at}"
