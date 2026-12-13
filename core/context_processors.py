from django.conf import settings

from .site_models import LibrarySettings


def library_info(request):
    if not hasattr(request, "_folio_library_info"):
        request._folio_library_info = LibrarySettings.current()
    return request._folio_library_info


def site(request):
    return {
        "site_info": library_info(request),
        "demo_mode": settings.DEMO_MODE,
        "public_demo_read_only": settings.PUBLIC_DEMO_READ_ONLY,
        "hold_hours": settings.HOLD_HOURS,
        "loan_days": settings.LOAN_PERIOD_DAYS,
        "max_loans": settings.MAX_ACTIVE_LOANS,
        "fine_currency": settings.FINE_CURRENCY,
        "discovery_enabled": settings.DISCOVERY_ENABLED,
    }
