from django.contrib import admin

from .discovery_models import DiscoveryCacheEntry, DiscoveryProviderState
from .discovery_user_models import AcquisitionRequest, ExternalSavedBook


class InspectionAdmin(admin.ModelAdmin):
    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AcquisitionRequest)
class AcquisitionRequestAdmin(InspectionAdmin):
    list_display = ("title", "member", "status", "matched_book", "created_at", "handled_by")
    list_filter = ("status",)
    search_fields = ("title", "work_id", "member__email")
    list_select_related = ("member", "matched_book", "handled_by")


@admin.register(ExternalSavedBook)
class ExternalSavedBookAdmin(InspectionAdmin):
    list_display = ("title", "member", "ebook_access", "created_at")
    search_fields = ("title", "work_id", "member__email")
    list_select_related = ("member",)


@admin.register(DiscoveryProviderState)
class DiscoveryProviderStateAdmin(InspectionAdmin):
    list_display = ("provider", "last_request_at", "cooldown_until", "last_error")


@admin.register(DiscoveryCacheEntry)
class DiscoveryCacheEntryAdmin(InspectionAdmin):
    list_display = ("key", "kind", "fetched_at", "expires_at", "last_error")
    list_filter = ("kind",)
    search_fields = ("key",)
