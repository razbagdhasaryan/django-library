from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from .site_models import DAYS, CatalogueImport, LibrarySettings, default_hours


class LibrarySettingsForm(forms.ModelForm):
    for day in DAYS:
        key = day.lower()
        locals()[f"{key}_closed"] = forms.BooleanField(label=_(day) + " · " + _("Closed"), required=False)
        for action in ("open", "close"):
            locals()[f"{key}_{action}"] = forms.TimeField(
                label=_(day) + " · " + (_("Opens") if action == "open" else _("Closes")),
                required=False,
                widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            )
    del day, key, action

    class Meta:
        model = LibrarySettings
        exclude = ("opening_hours",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        hours = self.instance.opening_hours or default_hours()
        for index, day in enumerate(DAYS):
            entry = hours[index]
            key = day.lower()
            self.fields[f"{key}_closed"].initial = entry["closed"]
            for action in ("open", "close"):
                self.fields[f"{key}_{action}"].initial = entry.get(action)

    def clean(self):
        data = super().clean()
        hours = []
        for day in DAYS:
            key = day.lower()
            closed = data.get(f"{key}_closed", False)
            opens, closes = data.get(f"{key}_open"), data.get(f"{key}_close")
            if not closed and (not opens or not closes or closes <= opens):
                self.add_error(f"{key}_close", _("Choose a closing time after the opening time, or mark the day closed."))
            hours.append({"day": day, "open": opens.strftime("%H:%M") if opens else "09:00", "close": closes.strftime("%H:%M") if closes else "18:00", "closed": closed})
        self.instance.opening_hours = hours
        return data


@admin.register(LibrarySettings)
class LibrarySettingsAdmin(admin.ModelAdmin):
    form = LibrarySettingsForm
    list_display = ("name", "city", "email", "is_configured", "updated_at")
    readonly_fields = ("updated_at",)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not LibrarySettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CatalogueImport)
class CatalogueImportAdmin(admin.ModelAdmin):
    list_display = ("source_name", "created_by", "created_at", "applied_at", "status")
    readonly_fields = ("id", "source_name", "created_by", "created_at", "expires_at", "applied_at", "rows", "summary")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("core.view_catalogueimport")
